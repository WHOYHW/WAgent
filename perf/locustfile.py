"""locust 负载场景（文档 20 §3.5 D3 落地，O3 专用）。

两场景压真实后端全链路（SSE/编排/工具/审计/DB），LLM 走本地桩：

- :class:`QueryTurnUser`：POST /agent/chat「我明天有什么课」——完整轮
  （tool_call → 工具失败回填 → 转述流 → done），edu 未配置即降级路径；
- :class:`StreamUser`：「你好」纯文本流——无工具相位，专测首字延迟
  分布与 SSE 长连接收流。

首字延迟（请求开始 → 首个 ``event: token`` 帧）经 ``events.request.fire``
作为独立统计项上报，locust CSV/HTML 报告直接产出 P50/P95/P99。

运行示例（backend/requirements-dev.txt 已装 locust）::

    locust -f perf/locustfile.py --host http://127.0.0.1:8000 \
        --headless -u 50 -r 10 -t 3m --csv perf/results/load --html perf/results/load.html

JWT 复用 ``app.security.encode_token``（单一事实源，令牌形状永不漂移）。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# JWT 单一事实源：backend 在本文件 ../backend，注入 sys.path 后 import
_BACKEND = str(Path(__file__).resolve().parent.parent / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from locust import HttpUser, between, events, task  # noqa: E402  ← sys.path 注入先于导入

from app.security import encode_token  # noqa: E402

# 令牌在进程级签发一次（60 分钟有效期，覆盖一次压测窗口绰绰有余）
TOKEN = encode_token("20230001")
AUTH_HEADERS = {"Authorization": f"Bearer {TOKEN}"}


def _consume_sse(response, metric_prefix: str) -> bool:
    """消费 SSE 流到终态帧，上报首字延迟与整轮时长两项自定义统计。

    locust 对 ``stream=True`` 请求只测到响应头（毫秒级），整轮时长必须
    由消费方自行上报——两个统计项都进 locust 分位数表：

    - ``<metric_prefix> first-token``：请求开始 → 首个 ``event: token``；
    - ``<metric_prefix> total``：请求开始 → 终态帧（done/error）消费完。

    done → True；error 帧 / 流中断无终态 → False（由调用方标失败）。
    """
    started = time.perf_counter()
    first_token_reported = False
    event = ""
    done = False
    for raw in response.iter_lines():
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        line = line.strip()
        if not line:
            event = ""  # 空行 = 帧边界，复位当前帧事件名
            continue
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
            continue
        if not line.startswith("data:"):
            continue
        if event == "token":
            if not first_token_reported:
                first_token_reported = True
                events.request.fire(
                    request_type="SSE",
                    name=f"{metric_prefix} first-token",
                    response_time=(time.perf_counter() - started) * 1000,
                    response_length=0,
                    exception=None,
                )
        elif event in ("done", "error"):
            done = event == "done"
            break
    events.request.fire(
        request_type="SSE",
        name=f"{metric_prefix} total",
        response_time=(time.perf_counter() - started) * 1000,
        response_length=0,
        exception=None,
    )
    return done


class QueryTurnUser(HttpUser):
    """场景①：查询轮（完整编排：tool_call → 回填 → 转述流 → done）。"""

    weight = 5
    wait_time = between(0.5, 2.0)

    @task
    def query_turn(self):
        with self.client.post(
            "/agent/chat",
            json={"content": "我明天有什么课"},
            headers=AUTH_HEADERS,
            stream=True,
            catch_response=True,
            name="chat query-turn",
        ) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return
            done = _consume_sse(response, "chat query-turn")
            if done:
                response.success()
            else:
                response.failure("stream ended without done frame")


class StreamUser(HttpUser):
    """场景②：SSE 长连接保持（纯文本流，专测首字延迟分布）。"""

    weight = 5
    wait_time = between(0.5, 2.0)

    @task
    def stream_turn(self):
        with self.client.post(
            "/agent/chat",
            json={"content": "你好"},
            headers=AUTH_HEADERS,
            stream=True,
            catch_response=True,
            name="chat stream",
        ) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return
            done = _consume_sse(response, "chat stream")
            if done:
                response.success()
            else:
                response.failure("stream ended without done frame")
