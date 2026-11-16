"""MCP 并发负载脚本（文档 20 §3.5 O3 专用，独立于 locust）。

locust 对 MCP Streamable HTTP 客户端（有状态会话 + initialize 握手）支持
别扭——并发语义用裸 asyncio 任务表达更直接：每个 worker 独立开 MCP 会话
（stdio 握手 → initialize → call_tool × rounds），统计每调用延迟分位数。

前置：后端以 ``MCP_ENABLED=true`` 启动（/mcp 挂载）；JWT 与后端同 secret
（复用 ``app.security.encode_token``，Bearer 经 headers 注入传输层）。

运行::

    python perf/mcp_load.py --concurrency 5 --rounds 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

# JWT 单一事实源：backend 在本文件 ../backend（与 locustfile 同款注入）
_BACKEND = str(Path(__file__).resolve().parent.parent / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from mcp import ClientSession  # noqa: E402  ← sys.path 注入先于导入
from mcp.client.streamable_http import streamablehttp_client  # noqa: E402

from app.security import encode_token  # noqa: E402

AUTH_HEADERS = {"Authorization": f"Bearer {encode_token('20230001')}"}


def _percentile(sorted_xs: list[float], q: float) -> float:
    """最近秩分位数（n 小时比插值更直观；sorted_xs 非空）。"""
    idx = max(0, min(len(sorted_xs) - 1, round(q / 100 * len(sorted_xs)) - 1))
    return sorted_xs[idx]


async def _worker(url: str, rounds: int, question: str, latencies: list[float]) -> int:
    """单 worker：独立 MCP 会话 × rounds 次 chat，失败计数返回。"""
    failures = 0
    async with (
        streamablehttp_client(url, headers=AUTH_HEADERS) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        for _ in range(rounds):
            started = time.perf_counter()
            try:
                result = await session.call_tool(
                    "campus_agent_chat",
                    {"question": question, "session_id": None},
                )
                _ = (time.perf_counter() - started, result.isError)
                if result.isError:
                    failures += 1
                    continue
                latencies.append(time.perf_counter() - started)
            except Exception as exc:
                # 负载脚本要的是失败计数，不是中断整个 worker
                print(f"  worker error: {exc.__class__.__name__}: {exc}")
                failures += 1
    return failures


async def run(url: str, concurrency: int, rounds: int, question: str) -> dict:
    latencies: list[float] = []
    started = time.perf_counter()
    results = await asyncio.gather(
        *(_worker(url, rounds, question, latencies) for _ in range(concurrency))
    )
    wall = time.perf_counter() - started
    failures = sum(results)

    xs = sorted(latencies)
    summary = {
        "base_url": url,
        "concurrency": concurrency,
        "rounds": rounds,
        "ok_calls": len(xs),
        "failures": failures,
        "wall_seconds": round(wall, 1),
        "rps": round(len(xs) / wall, 1) if wall > 0 else 0.0,
        "latency_ms": {
            "p50": round(_percentile(xs, 50) * 1000, 1) if xs else None,
            "p95": round(_percentile(xs, 95) * 1000, 1) if xs else None,
            "p99": round(_percentile(xs, 99) * 1000, 1) if xs else None,
            "mean": round(statistics.mean(xs) * 1000, 1) if xs else None,
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="WAgent MCP 并发负载")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--question", default="你好")
    args = parser.parse_args()

    url = args.base_url.rstrip("/") + "/mcp/"
    asyncio.run(run(url, args.concurrency, args.rounds, args.question))


if __name__ == "__main__":
    main()
