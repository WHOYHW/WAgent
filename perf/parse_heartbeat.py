"""提醒引擎心跳抖动解析（文档 20 §3.5 O3 专用）。

项目特有指标：D1 裁决是进程内 asyncio 心跳（09），压测负载下心跳间隔
漂移多少是「后台任务不被饿死」的直接证据。

后端 structlog 日志默认无时间戳（零后端 diff 原则，O3 不动日志配置）——
观测法是 stdout 管道打戳落文件::

    python -m uvicorn app.main:app --port 8000 2>&1 | ForEach-Object {
        "{0:o} {1}" -f (Get-Date), $_
    } | Tee-Object backend_load.log

本解析器提取相邻 ``reminder_scan`` 事件行的时间戳，计算间隔分布与
漂移（间隔 − 配置间隔）/ 配置间隔，对照验收阈值（默认 ±20%，jitter
±10% 内含）给出 PASS/FAIL。

运行::

    python perf/parse_heartbeat.py backend_load.log --interval 2
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

# 独立事件名 reminder_scan（不含 reminder_scan_manual/_failed/_done）
_SCAN_EVENT = re.compile(r"reminder_scan(?![_\w])")
_ISO_TS = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)


def extract_scan_timestamps(lines: list[str]) -> list[datetime]:
    """日志行 → 含 reminder_scan 事件的行时间戳（保序，纯函数，测试面）。"""
    stamps: list[datetime] = []
    for line in lines:
        if not _SCAN_EVENT.search(line):
            continue
        m = _ISO_TS.search(line)
        if m:
            stamps.append(datetime.fromisoformat(m.group(1).replace("Z", "+00:00")))
    return stamps


def intervals_seconds(stamps: list[datetime]) -> list[float]:
    """相邻时间戳间隔（秒）；<2 个样本为空表。"""
    return [
        (b - a).total_seconds()
        for a, b in zip(stamps, stamps[1:], strict=False)
    ]


def _percentile(sorted_xs: list[float], q: float) -> float:
    idx = max(0, min(len(sorted_xs) - 1, round(q / 100 * len(sorted_xs)) - 1))
    return sorted_xs[idx]


def report(xs: list[float], interval: float, threshold: float) -> dict:
    """间隔样本 → 漂移报告（纯函数，测试面）。"""
    if not xs:
        return {"samples": 0, "verdict": "FAIL（无心跳样本）"}
    drifts = [(x - interval) / interval for x in xs]
    max_abs = max(abs(d) for d in drifts)
    return {
        "samples": len(xs),
        "interval_seconds": interval,
        "mean_seconds": round(statistics.mean(xs), 3),
        "p50_seconds": round(_percentile(sorted(xs), 50), 3),
        "p99_seconds": round(_percentile(sorted(xs), 99), 3),
        "max_seconds": round(max(xs), 3),
        "max_abs_drift": round(max_abs, 4),
        "threshold": threshold,
        "verdict": "PASS" if max_abs < threshold else "FAIL",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="心跳抖动解析")
    parser.add_argument("logfile", help="打戳后的后端日志文件")
    parser.add_argument("--interval", type=float, required=True,
                        help="REMINDER_SCAN_INTERVAL_SECONDS 配置值")
    parser.add_argument("--threshold", type=float, default=0.2,
                        help="漂移阈值（默认 0.2 = ±20%%）")
    args = parser.parse_args()

    lines = Path(args.logfile).read_text(encoding="utf-8", errors="replace").splitlines()
    stamps = extract_scan_timestamps(lines)
    xs = intervals_seconds(stamps)
    result = report(xs, args.interval, args.threshold)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["verdict"] == "PASS" else 1)


if __name__ == "__main__":
    main()
