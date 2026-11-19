"""Add debug_llm_calls table

Revision ID: 010
Revises: 009
Create Date: 2026-11-18

调试用：记录每次 LLM chat 调用的 prompt 与原始返回，只在 /debug/llm-calls
开关打开时写入。与 token_usage 并列但相互独立，不进入记忆 payload。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "010"
down_revision: Union[str, None] = "009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "debug_llm_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("user_id", sa.String(128), nullable=True),
        sa.Column("operation", sa.String(32), nullable=False, server_default=""),
        sa.Column("model_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("prompt_chars", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("response_chars", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("messages_json", sa.Text(), nullable=False, server_default=""),
        sa.Column("raw_response", sa.Text(), nullable=False, server_default=""),
    )
    op.create_index("ix_debug_llm_calls_created_at", "debug_llm_calls", ["created_at"])
    op.create_index("ix_debug_llm_calls_request_id", "debug_llm_calls", ["request_id"])
    op.create_index("ix_debug_llm_calls_operation", "debug_llm_calls", ["operation"])
    op.create_index("ix_debug_llm_calls_user_id", "debug_llm_calls", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_debug_llm_calls_user_id", table_name="debug_llm_calls")
    op.drop_index("ix_debug_llm_calls_operation", table_name="debug_llm_calls")
    op.drop_index("ix_debug_llm_calls_request_id", table_name="debug_llm_calls")
    op.drop_index("ix_debug_llm_calls_created_at", table_name="debug_llm_calls")
    op.drop_table("debug_llm_calls")
