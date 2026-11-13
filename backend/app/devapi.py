"""dev-only 联调辅助端点（Web 测试端配套，frontend/ 登录与提醒回流列表）。

两个端点全部请求时读 ``settings.is_dev`` 门控：非 dev 环境一律 404，
与 MCP stdio 演示入口的 ``MCP_DEMO_STUDENT_ID``（19 §二，dev-only 显式声明）
同款先例——不构成生产攻击面，默认部署零行为变化（端点存在性也不泄露）。

补的是 Web 测试端的两个缺口：
- 仓库内没有任何令牌签发 HTTP 端点（``encode_token`` 仅测试/脚本调用），
  Web 登录需要 dev 态「学号 → JWT」入口（真实统一身份认证属阶段二）；
- ``reminder_dispatch`` 没有查询端点（dispatch_id 只存在于推送载荷），
  R5 效果回流闭环（15 §2.1）在 UI 上无从触发。
"""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_db
from .logging_util import get_logger
from .orm import ReminderDispatch
from .security import encode_token, get_current_student, mask_student_id

logger = get_logger("devapi")

router = APIRouter(prefix="/dev", tags=["dev-only"])


def ensure_dev() -> None:
    """非 dev 环境 404：端点存在性本身不泄露（挂载语义同 /mcp 门控，19 §二 D4）。"""
    if not settings.is_dev:
        raise HTTPException(status_code=404, detail="Not Found")


# ---- 令牌签发（Web 登录入口，仅 dev 态可用）----


class DevTokenRequest(BaseModel):
    student_id: str = Field(min_length=1, max_length=20, description="联调学号（仅 dev 态生效）")


class DevTokenResponse(BaseModel):
    token: str
    student_id: str  # 脱敏回显（R3.4，与工单/审计同款口径）
    expires_minutes: int


@router.post("/token", response_model=DevTokenResponse)
async def dev_token(body: DevTokenRequest) -> DevTokenResponse:
    """学号换会话令牌。复用 security.encode_token 唯一签发逻辑，不另起第二份。"""
    ensure_dev()
    token = encode_token(body.student_id)
    logger.info(
        "dev_token_issued",
        student=mask_student_id(body.student_id),
        expires_minutes=settings.jwt_expire_minutes,
    )
    return DevTokenResponse(
        token=token,
        student_id=mask_student_id(body.student_id),
        expires_minutes=settings.jwt_expire_minutes,
    )


# ---- 下发记录列表（R5 回流闭环的 UI 触发面）----


class DevDispatchItem(BaseModel):
    """单条下发记录（学号脱敏；列名与 orm.ReminderDispatch 同源）。"""

    id: int
    student_id: str  # 脱敏回显
    subscription_id: int
    channel: str
    status: str  # sent / claimed / failed / degraded / skipped_quiet / skipped_quota
    dedup_date: date
    pushed_at: datetime | None
    opened_at: datetime | None
    action_taken: str | None  # viewed / renewed / returned
    is_degraded: bool


@router.get("/dispatches")
async def dev_dispatches(
    _: None = Depends(ensure_dev),  # 声明在前：门控 404 先于鉴权 401，prod 不泄露端点存在
    _student_id: str = Depends(get_current_student),  # 仅锁入口（12 §D2 先例：scan/stats 同款）
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    """最近下发记录倒序列表（全局调试视图，不按学生过滤——镜像 stats 语义）。"""
    rows = (
        (
            await db.execute(
                select(ReminderDispatch).order_by(ReminderDispatch.id.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            DevDispatchItem(
                id=r.id,
                student_id=mask_student_id(r.student_id),
                subscription_id=r.subscription_id,
                channel=r.channel,
                status=r.status,
                dedup_date=r.dedup_date,
                pushed_at=r.pushed_at,
                opened_at=r.opened_at,
                action_taken=r.action_taken,
                is_degraded=r.is_degraded,
            ).model_dump()
            for r in rows
        ]
    }
