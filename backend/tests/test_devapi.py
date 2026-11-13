"""devapi 联调辅助端点测试：非 dev 门控 404 / 签发令牌可用 / dispatch 列表。

复用 R5.4 基建（ASGITransport 不跑 lifespan + get_db 依赖覆盖注入内存库）。
门控用 ``monkeypatch.setattr(settings, "env", "prod")``：devapi 在请求时读
``settings.is_dev``，无需 reload 模块（区别于 AC-10 CORS 测试的 import 时挂载）。
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.db import get_db, make_engine
from app.main import app
from app.orm import Base, ReminderDispatch
from app.security import encode_token

NOW = datetime(2026, 11, 13, 8, 0, 0, tzinfo=UTC)
OWNER = "20230001"
AUTH = {"Authorization": f"Bearer {encode_token(OWNER)}"}


# ---- 夹具与种子辅助（同 test_api_reminder_feedback 结构）----


@pytest_asyncio.fixture
async def session_factory():
    engine = make_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def client(session_factory):
    async def override_get_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as c:
        yield c
    app.dependency_overrides.clear()


async def seed_dispatch(factory, *, dispatch_id: int, student_id: str = OWNER) -> None:
    async with factory() as db:
        db.add(
            ReminderDispatch(
                id=dispatch_id,
                subscription_id=1,
                student_id=student_id,
                dedup_key=f"k{dispatch_id}",
                dedup_date=date(2026, 11, 13),
                channel="wecom",
                status="sent",
                pushed_at=NOW,
            )
        )
        await db.commit()


# ---------------------------------------------------------------------------
# 组一 非 dev 门控：两端点一律 404（存在性不泄露，带合法令牌也 404）
# ---------------------------------------------------------------------------


async def test_group1_token_404_when_not_dev(client, monkeypatch):
    monkeypatch.setattr(settings, "env", "prod")

    resp = await client.post("/dev/token", json={"student_id": OWNER})

    assert resp.status_code == 404


async def test_group1_dispatches_404_when_not_dev_even_with_token(client, monkeypatch):
    """门控声明在鉴权之前：prod 下带合法令牌也 404 而非 401（不泄露端点存在）。"""
    monkeypatch.setattr(settings, "env", "prod")

    resp = await client.get("/dev/dispatches", headers=AUTH)

    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 组二 签发：dev 态学号换令牌，令牌可通过既有 API 鉴权
# ---------------------------------------------------------------------------


async def test_group2_token_issued_and_passes_api_auth(client):
    """POST /dev/token → 200 且脱敏回显；返回令牌能通过 /agent/reminders/stats。"""
    resp = await client.post("/dev/token", json={"student_id": OWNER})

    assert resp.status_code == 200
    body = resp.json()
    assert body["student_id"] == "2023**01"  # mask：前4 + ** + 后2
    assert body["expires_minutes"] == settings.jwt_expire_minutes

    stats = await client.get(
        "/agent/reminders/stats", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert stats.status_code == 200
    assert stats.json()["sent"] == 0  # 空表：鉴权通过与数据同证


async def test_group2_token_empty_student_422(client):
    resp = await client.post("/dev/token", json={"student_id": ""})

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# 组三 dispatch 列表：倒序 / 脱敏 / limit / 鉴权锁入口
# ---------------------------------------------------------------------------


async def test_group3_dispatches_requires_token_401(client):
    resp = await client.get("/dev/dispatches")

    assert resp.status_code == 401


async def test_group3_dispatches_desc_masked_and_limit(client, session_factory):
    """3 行种子（含他人行）：倒序取前 2，学号脱敏。"""
    await seed_dispatch(session_factory, dispatch_id=1)
    await seed_dispatch(session_factory, dispatch_id=2)
    await seed_dispatch(session_factory, dispatch_id=3, student_id="20230002")

    resp = await client.get("/dev/dispatches", headers=AUTH, params={"limit": 2})

    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [i["id"] for i in items] == [3, 2]  # 倒序 + limit
    assert items[0]["student_id"] == "2023**02"  # 脱敏（全局视图含他人行，镜像 stats 语义）
    assert items[0]["status"] == "sent" and items[0]["pushed_at"] is not None


async def test_group3_dispatches_empty_table(client, session_factory):
    resp = await client.get("/dev/dispatches", headers=AUTH)

    assert resp.status_code == 200
    assert resp.json()["items"] == []
