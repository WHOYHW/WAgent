"""/metrics 装配与 HTTP 计时中间件（文档 20 D1 / O1）。

- :func:`install_metrics`：门控开启（``metrics_enabled=True``）时的唯一装配
  入口——``metrics.enable()`` + ``MetricsMiddleware`` + ``GET /metrics`` 端点。
  门控关时 main.py 根本不调用本函数，/metrics 保持 404（默认零行为变化）。
- :class:`MetricsMiddleware`：纯 ASGI 中间件，HTTP 计时（计数 + 延迟直方图）；
  跳过 /metrics 自身（抓取流量不进指标，防自指噪音）。
- 路由标签低基数化：Starlette 不回填 ``scope["route"]``，本项目全部业务路由
  为静态路径，按「含数字段 → ``<param>``」归一（/mcp 会话子路径、404 噪音
  均收敛到模板形式，AC-20b 的受控词表要求）。
"""

from __future__ import annotations

from time import perf_counter

from fastapi import FastAPI, Response

from . import metrics


def normalize_route(path: str) -> str:
    """路径归一化为低基数路由模板（纯函数）。

    静态业务路由原样保留；含数字的段（学生号、会话 id、MCP 会话路径）与
    异常长段统一折叠为 ``<param>``，避免 404 噪音与动态段撑爆标签基数。
    """
    segments = path.split("/")
    normalized = [
        "<param>"
        if seg and (any(ch.isdigit() for ch in seg) or len(seg) > 64)
        else seg
        for seg in segments
    ]
    return "/".join(normalized)


class MetricsMiddleware:
    """HTTP 计时中间件（纯 ASGI，镜像 mcp.identity 的主 app 级形态）。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return

        start = perf_counter()
        method = scope.get("method", "").upper()
        route = normalize_route(scope.get("path", ""))

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                metrics.inc_http_request(method, route, message["status"])
                metrics.observe_http_latency(route, perf_counter() - start)
            await send(message)

        await self.app(scope, receive, send_wrapper)


def install_metrics(app: FastAPI) -> None:
    """门控开启时的装配入口（main.py 消费；测试对空 app 直接装配验证）。

    enable() 懒导入 prometheus_client（未装包 fail fast），端点直出
    ``generate_latest`` 文本格式，Prometheus 拉模式抓取。
    """
    metrics.enable()

    async def metrics_endpoint() -> Response:
        return Response(
            content=metrics.render(),
            media_type=metrics.content_type(),
            headers={"Cache-Control": "no-cache"},
        )

    app.get("/metrics")(metrics_endpoint)
    app.add_middleware(MetricsMiddleware)
