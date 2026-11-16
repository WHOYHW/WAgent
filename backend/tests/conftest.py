"""测试公共夹具：测试库（双方言开关）+ 会话 + 桩适配器。

运行（backend 目录下）：
    pytest                 # 默认 SQLite 内存库
    TEST_DB=pg pytest      # PG 档（文档 20 §3.6.4 双方言矩阵）：
                           # postgresql+asyncpg://wagent:wagent@localhost:5432/wagent_test
                           # 可用 TEST_PG_URL 覆盖（CI services 用不同凭证）
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 钉默认部署形态（必须先于任何 app 模块导入）：门控测试（test_mcp_server 的
# test_gate_default_no_mount / stdio subprocess）不依赖「.env 没设 MCP_ENABLED」
# 这一环境事实——联调时 .env 开了 MCP_ENABLED 也不能让门控测试翻转。
import os  # noqa: E402

os.environ["MCP_ENABLED"] = "false"

from app.cache import TTLCache  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import make_engine  # noqa: E402
from app.orm import Base  # noqa: E402
from app.schemas.meta import AdapterResponse, DegradeStatus, ToolSource  # noqa: E402
from app.schemas.timetable import TimetableItem  # noqa: E402
from app.tools.base import Services  # noqa: E402


class StubEduAdapter:
    """教务桩：返回固定课表，可注入失败。"""

    source = ToolSource.EDU_SYSTEM

    def __init__(self) -> None:
        self.fail: Exception | None = None
        self.calls = 0

    async def fetch_timetable(self, student_id, start_date, end_date, course_name=None):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        item = TimetableItem(
            course_name="高等数学", course_code="MA101", teacher="张老师",
            location="一教-101", weekday=1, period_start=1, period_end=2,
            weeks="1-16 周",
        )
        return AdapterResponse(
            data=[item],
            degrade_status=DegradeStatus.LIVE_OK,
            synced_at=datetime.now(UTC),
            source=self.source,
        )

    async def fetch_grades(self, student_id, term=None, course_name=None):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return AdapterResponse(
            data=[], degrade_status=DegradeStatus.LIVE_OK,
            synced_at=datetime.now(UTC), source=self.source,
        )

    async def aclose(self) -> None:
        return None


class StubLibAdapter:
    """图书馆桩：可配置续借结果与调用计数（AC2.2 / AC4.5 断言用）。"""

    source = ToolSource.LIBRARY_ILS

    def __init__(self) -> None:
        self.renew_calls = 0
        self.renew_ok = True
        self.renew_args: tuple | None = None  # (student_id, barcodes, idempotency_key)

    async def fetch_loans(self, student_id, include_history=False):
        return AdapterResponse(
            data=[], degrade_status=DegradeStatus.LIVE_OK,
            synced_at=datetime.now(UTC), source=self.source,
        )

    async def renew(self, student_id, barcodes, idempotency_key):
        self.renew_calls += 1
        self.renew_args = (student_id, list(barcodes), idempotency_key)
        from app.schemas.library import LibraryRenewItem

        if self.renew_ok:
            items = [LibraryRenewItem(barcode=b, ok=True, new_due_date=date(2026, 10, 1))
                     for b in barcodes]
            return AdapterResponse(
                data=items, degrade_status=DegradeStatus.LIVE_OK,
                synced_at=datetime.now(UTC), source=self.source,
            ), None
        return AdapterResponse(
            data=None, degrade_status=DegradeStatus.WRITE_FAILED,
            synced_at=datetime.now(UTC), source=self.source,
        ), "图书馆系统不可用"

    async def aclose(self) -> None:
        return None


def make_services(db=None, *, edu=None, lib=None) -> Services:
    """构造隔离的 Services（每测试独立缓存/幂等/频控）。"""
    return Services(
        cache=TTLCache(),
        settings=Settings(),
        edu=edu or StubEduAdapter(),
        lib=lib or StubLibAdapter(),
        db=db,
        idempotency={},
        renew_session_count={},
    )


def resolve_test_db_url() -> str:
    """双方言测试开关（O4，文档 20 §3.6.4）：同一断言集跑 SQLite 与 PG 两档。

    默认内存 SQLite；``TEST_DB=pg`` 切 PG（库须预先存在，函数级
    drop_all/create_all 隔离）。CI test-pg job 经 services postgres:16 注入。
    """
    if os.environ.get("TEST_DB") == "pg":
        return os.environ.get(
            "TEST_PG_URL",
            "postgresql+asyncpg://wagent:wagent@localhost:5432/wagent_test",
        )
    return "sqlite+aiosqlite:///:memory:"


@pytest_asyncio.fixture
async def db():
    """函数级测试库（双方言）：建表 → 提供会话 → 释放；PG 档先清残留表。"""
    url = resolve_test_db_url()
    engine = make_engine(url)
    async with engine.begin() as conn:
        if not url.startswith("sqlite"):
            await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
