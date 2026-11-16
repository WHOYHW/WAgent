"""FTS5 全套 SQLite 专有物清理（文档 20 §3.6 D6，O4 BM25 化）。

D6 裁决：kb 全文检索改应用层 BM25 纯函数（retriever 统一语料键懒加载），
FTS5 虚表 kb_chunk_fts + external-content 三触发器（0005 曾建，SQLite 专有）
全部退役——检索内核 SQLite/PG 一条代码路径，消灭双路径漂移。

- upgrade：SQLite drop 触发器 ×3 + 虚表（IF EXISTS 双防御：0005 新版已不建
  FTS 的库此处 no-op）；PG 本来就无 FTS，双向 no-op；
- downgrade：内联重建虚表 + 三触发器（回滚到 FTS 时代代码仍可用）——单源
  DDL 裁决⑦的前提「测试夹具与迁移共用」随 FTS 退役消失，故此处内联。

Revision ID: 0006_drop_kb_fts
Revises: 0005_add_kb_chunk
Create Date: 2026-11-13
"""
from __future__ import annotations

from alembic import op

revision = "0006_drop_kb_fts"
down_revision = "0005_add_kb_chunk"
branch_labels = None
depends_on = None

# FTS5 时代 DDL 内联存档（v1.3 app/kb/fts.py 同款；downgrade 回滚专用）
_FTS_TABLE_DDL = (
    "CREATE VIRTUAL TABLE kb_chunk_fts USING fts5("
    "title, content, content='kb_chunk', content_rowid='id', tokenize='trigram')"
)

_FTS_TRIGGER_DDLS: tuple[tuple[str, str], ...] = (
    ("kb_chunk_fts_ai", """
        CREATE TRIGGER kb_chunk_fts_ai AFTER INSERT ON kb_chunk BEGIN
            INSERT INTO kb_chunk_fts(rowid, title, content)
            VALUES (new.id, new.title, new.content);
        END
    """),
    ("kb_chunk_fts_ad", """
        CREATE TRIGGER kb_chunk_fts_ad AFTER DELETE ON kb_chunk BEGIN
            INSERT INTO kb_chunk_fts(kb_chunk_fts, rowid, title, content)
            VALUES ('delete', old.id, old.title, old.content);
        END
    """),
    ("kb_chunk_fts_au", """
        CREATE TRIGGER kb_chunk_fts_au AFTER UPDATE ON kb_chunk BEGIN
            INSERT INTO kb_chunk_fts(kb_chunk_fts, rowid, title, content)
            VALUES ('delete', old.id, old.title, old.content);
            INSERT INTO kb_chunk_fts(rowid, title, content)
            VALUES (new.id, new.title, new.content);
        END
    """),
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return  # PG 无 FTS5（0005 v1.3+ 亦不建），no-op
    for name, _ in _FTS_TRIGGER_DDLS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.execute("DROP TABLE IF EXISTS kb_chunk_fts")


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    op.execute(_FTS_TABLE_DDL)
    for _, ddl in _FTS_TRIGGER_DDLS:
        op.execute(ddl)
