"""知识库分块表 kb_chunk（文档 18 §三 v1.2，K1）。

O4 BM25 化（文档 20 §3.6 D6）：FTS5 虚表与同步触发器已从本迁移退役——
全文检索改为应用层 BM25 纯函数（retriever 统一语料键懒加载），检索内核
DB 方言无关。历史说明：本迁移 v1.3 之前曾携带方言守卫（SQLite 建 FTS5
external content 虚表 + 三触发器），由 0006_drop_kb_fts 清理退役。

改历史迁移的正当性（D6 论证）：项目零生产库消费者，alembic_version 只存在
于本地 dev 库与 CI 临时库；已应用过的库不会重跑本迁移。

- kb_chunk：唯一约束 (doc_id, section_idx)，BLOB 向量列（D2），provenance 按块冗余。

Revision ID: 0005_add_kb_chunk
Revises: 0004_audit_log_attribution
Create Date: 2026-11-05
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_add_kb_chunk"
down_revision = "0004_audit_log_attribution"
branch_labels = None
depends_on = None

# 与 app/orm/base.py 的 TimestampTZ 保持一致。
TS_T = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "kb_chunk",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        sa.Column("doc_id", sa.String(16), nullable=False),
        sa.Column("section_idx", sa.Integer(), nullable=False),
        sa.Column("anchor", sa.String(256), nullable=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=True),
        sa.Column("embedding_model", sa.String(64), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("source_url", sa.String(512), nullable=False),
        sa.Column("column", sa.String(128), nullable=False),
        sa.Column("corpus_version", sa.String(32), nullable=False),
        sa.Column("fetched_at", TS_T, nullable=False),
        sa.Column("synced_at", TS_T, nullable=False),
        sa.UniqueConstraint("doc_id", "section_idx", name="uq_kb_chunk_doc_section"),
    )
    op.create_index("idx_kb_chunk_doc", "kb_chunk", ["doc_id"])


def downgrade() -> None:
    op.drop_index("idx_kb_chunk_doc", table_name="kb_chunk")
    op.drop_table("kb_chunk")
