"""22 会话恢复端点测试（实施设计 22 AC-22a/AC-22c/AC-22e 的后端半边）。

基建整体镜像 test_api_reminder_feedback.py：内存 engine + get_db 依赖覆盖 +
ASGITransport（不跑 lifespan）+ AUTH/OTHER_AUTH 双令牌 + 直接种 ORM 行。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import get_db, make_engine
from app.main import app
from app.orm import Base, ConversationSession, Message
from app.security import encode_token

OWNER = "20230001"
OTHER = "20230002"
AUTH = {"Authorization": f"Bearer {encode_token(OWNER)}"}
OTHER_AUTH = {"Authorization": f"Bearer {encode_token(OTHER)}"}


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


async def seed_session(
    factory,
    *,
    session_id: str,
    student_id: str = OWNER,
    status: str = "active",
    expires_at: datetime | None = None,
    updated_at: datetime | None = None,
    summary_message_id: int | None = None,
    messages: list[tuple[str, str]] = (),
) -> None:
    """种会话 + 消息行。expires_at 缺省 = 未来 30 分钟（不依赖时钟冻结）。"""
    now = datetime.now(UTC)
    async with factory() as db:
        db.add(
            ConversationSession(
                session_id=session_id,
                student_id=student_id,
                channel="wecom",
                status=status,
                created_at=now,
                updated_at=updated_at or now,
                expires_at=expires_at or now + timedelta(minutes=30),
                summary_message_id=summary_message_id,
            )
        )
        for seq, (role, content) in enumerate(messages, start=1):
            db.add(
                Message(
                    session_id=session_id,
                    seq=seq,
                    role=role,
                    content=content,
                    created_at=now,
                )
            )
        await db.commit()


# ---- 组一 鉴权与反枚举（AC-22a）----


async def test_no_token_401_on_both_endpoints(client):
    assert (await client.get("/agent/sessions")).status_code == 401
    assert (
        await client.get("/agent/sessions/sess_x/messages")
    ).status_code == 401


async def test_other_student_and_missing_both_404_same_detail(client, session_factory):
    """反枚举：他人会话与不存在会话同 404 同文案，不泄露存在性。"""
    await seed_session(session_factory, session_id="sess_own")

    r_other = await client.get("/agent/sessions/sess_own/messages", headers=OTHER_AUTH)
    r_missing = await client.get(
        "/agent/sessions/sess_none/messages", headers=AUTH
    )

    assert r_other.status_code == 404 and r_missing.status_code == 404
    assert r_other.json()["detail"] == "会话不存在"
    assert r_missing.json()["detail"] == "会话不存在"


# ---- 组二 列表：本人作用域 / 倒序 / limit ----


async def test_list_scoped_to_owner_ordered_desc(client, session_factory):
    now = datetime.now(UTC)
    await seed_session(
        session_factory, session_id="sess_old", updated_at=now - timedelta(hours=2)
    )
    await seed_session(session_factory, session_id="sess_new", updated_at=now)
    await seed_session(
        session_factory,
        session_id="sess_other",
        student_id=OTHER,
        updated_at=now - timedelta(hours=1),
    )

    body = (await client.get("/agent/sessions", headers=AUTH)).json()

    ids = [i["session_id"] for i in body["items"]]
    assert ids == ["sess_new", "sess_old"]  # 他人会话不出现；updated_at 倒序


async def test_list_limit_enforced(client, session_factory):
    now = datetime.now(UTC)
    for i in range(3):
        await seed_session(
            session_factory,
            session_id=f"sess_{i}",
            updated_at=now - timedelta(minutes=i),
        )

    body = (
        await client.get("/agent/sessions", headers=AUTH, params={"limit": "2"})
    ).json()

    assert [i["session_id"] for i in body["items"]] == ["sess_0", "sess_1"]


async def test_list_limit_bounds_422(client):
    for bad in ("0", "101"):
        resp = await client.get(
            "/agent/sessions", headers=AUTH, params={"limit": bad}
        )
        assert resp.status_code == 422


# ---- 组三 恢复：保序 / 过滤 / 过期放行 / compressed ----


async def test_restore_preserves_order_and_filters_tool(client, session_factory):
    await seed_session(
        session_factory,
        session_id="sess_mix",
        messages=[
            ("user", "第一问"),
            ("assistant", "我来查一下"),
            ("tool", '{"rows": []}'),  # D5：tool 行不回放
            ("assistant", "结果如下"),
        ],
    )

    body = (
        await client.get("/agent/sessions/sess_mix/messages", headers=AUTH)
    ).json()

    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "assistant"]
    assert [m["seq"] for m in body["messages"]] == [1, 2, 4]  # seq 保序不重排


async def test_restore_expired_session_200_with_display_status(
    client, session_factory
):
    """22 D6：expired 只读恢复放行（≥180 天留存）；TTL 已过未惰性翻转
    → status 按显示口径返回 expired，前端据此置 null 走静默新建。"""
    await seed_session(
        session_factory,
        session_id="sess_past",
        expires_at=datetime.now(UTC) - timedelta(seconds=10),
        messages=[("user", "旧问题"), ("assistant", "旧回答")],
    )

    resp = await client.get("/agent/sessions/sess_past/messages", headers=AUTH)

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "expired"
    assert [m["content"] for m in body["messages"]] == ["旧问题", "旧回答"]


async def test_restore_compressed_flag_from_summary_pointer(client, session_factory):
    """22 D5：压缩以会话级 compressed 布尔表达（summary_message_id 是否为空）。"""
    await seed_session(session_factory, session_id="sess_plain")
    await seed_session(
        session_factory, session_id="sess_sum", summary_message_id=99
    )

    plain = (
        await client.get("/agent/sessions/sess_plain/messages", headers=AUTH)
    ).json()
    flagged = (
        await client.get("/agent/sessions/sess_sum/messages", headers=AUTH)
    ).json()

    assert plain["compressed"] is False
    assert flagged["compressed"] is True
