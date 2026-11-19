"""调试数据导出：/debug/export 与 /debug/llm-calls 的 scope 隔离。"""

import json
from datetime import datetime, timezone

import pytest
import server_state
from conftest import USER_PASSWORD, TestingSessionLocal

from models import DebugLlmCall

EXPECTED_NOTES = (
    "debug_source 是写入这条记忆时收到的原始对话；llm_calls 是同一 request_id 的模型调用往返；"
    "memory 是 LLM 抽取后的结果。比对 memory 与 debug_source.messages，可判断抽取是否遗漏、改写或臆造。"
    "没有 debug_source 的记忆说明写入时未开启该调试开关。"
)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _reset_debug_switches():
    """两个调试开关都是模块级缓存，用例之间必须复位。"""
    server_state.set_debug_source_messages_enabled(False)
    server_state.set_debug_llm_calls_enabled(False)
    yield
    server_state.set_debug_source_messages_enabled(False)
    server_state.set_debug_llm_calls_enabled(False)


def _snapshot(request_id: str) -> dict:
    return {
        "captured_at": "2026-11-18T00:00:00+00:00",
        "message_count": 2,
        "truncated": False,
        "request_id": request_id,
        "messages": [
            {"role": "user", "content": "我住在杭州"},
            {"role": "assistant", "content": "好的，记住了"},
        ],
    }


def _insert_call(request_id: str, created_at: datetime, *, user_id: str = "u1", operation: str = "add"):
    with TestingSessionLocal() as session:
        session.add(
            DebugLlmCall(
                request_id=request_id,
                user_id=user_id,
                operation=operation,
                model_name="test-model",
                message_count=2,
                prompt_chars=100,
                response_chars=10,
                truncated=False,
                messages_json=json.dumps(
                    [{"role": "user", "content": "我住在杭州"}], ensure_ascii=False
                ),
                raw_response="抽取结果",
                created_at=created_at,
            )
        )
        session.commit()


def _login_user(create_user, login, scope: str = "u1") -> dict:
    assert create_user(email="user@example.com", memory_scope=scope).status_code == 201
    return _auth(login("user@example.com", USER_PASSWORD)["access_token"])


# --- 导出 ---------------------------------------------------------------------


def test_admin_export_includes_snapshots_and_llm_calls(api, admin_headers, memory):
    snapshot = _snapshot("req-1")
    with_snapshot = memory.seed(
        "用户住在杭州",
        user_id="u1",
        categories=["个人信息"],
        debug_source=snapshot,
    )
    without_snapshot = memory.seed("用户喜欢深色界面", user_id="u1", categories=["个人偏好"])
    _insert_call("req-1", datetime(2026, 11, 18, 0, 1, tzinfo=timezone.utc))
    _insert_call("req-1", datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc))

    response = api.get("/debug/export", headers=admin_headers)

    assert response.status_code == 200, response.text
    bundle = response.json()
    assert set(bundle) == {"exported_at", "source", "notes", "filters", "counts", "memories"}
    assert bundle["source"] == "mem0-console"
    assert bundle["notes"] == EXPECTED_NOTES
    assert bundle["filters"] == {"user_id": None, "agent_id": None, "run_id": None}
    assert bundle["counts"] == {"memories": 2, "memories_with_snapshot": 1, "llm_calls": 2}

    by_id = {item["id"]: item for item in bundle["memories"]}
    item = by_id[with_snapshot]
    assert item["debug_source"] == snapshot
    assert item["debug_source"]["request_id"] == "req-1"
    assert len(item["llm_calls"]) == 2
    assert [call["created_at"] for call in item["llm_calls"]] == sorted(
        call["created_at"] for call in item["llm_calls"]
    )
    assert item["metadata"] == {}

    empty = by_id[without_snapshot]
    assert empty["debug_source"] is None
    assert empty["llm_calls"] == []


def test_export_can_skip_llm_calls(api, admin_headers, memory):
    memory.seed("用户住在杭州", user_id="u1", debug_source=_snapshot("req-1"))
    _insert_call("req-1", datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc))

    response = api.get(
        "/debug/export", params={"include_llm_calls": "false"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    bundle = response.json()
    assert bundle["counts"] == {"memories": 1, "memories_with_snapshot": 1, "llm_calls": 0}
    assert all(item["llm_calls"] == [] for item in bundle["memories"])


# --- scope 隔离 ---------------------------------------------------------------


def test_non_admin_export_is_scoped(api, create_user, login, memory):
    memory.seed("自己的记忆", user_id="u1", debug_source=_snapshot("req-u1"))
    memory.seed("别人的记忆", user_id="other")
    headers = _login_user(create_user, login, scope="u1")

    response = api.get("/debug/export", headers=headers)

    assert response.status_code == 200, response.text
    bundle = response.json()
    assert bundle["filters"]["user_id"] == "u1"
    assert bundle["counts"]["memories"] == 1
    assert [item["user_id"] for item in bundle["memories"]] == ["u1"]


def test_non_admin_export_rejects_other_user_id(api, create_user, login, memory):
    memory.seed("自己的记忆", user_id="u1")
    memory.seed("别人的记忆", user_id="other")
    headers = _login_user(create_user, login, scope="u1")

    response = api.get("/debug/export", params={"user_id": "other"}, headers=headers)

    assert response.status_code == 403


def test_llm_calls_hide_other_scopes(api, create_user, login):
    _insert_call("req-own", datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc), user_id="u1")
    _insert_call(
        "req-other", datetime(2026, 11, 18, 0, 1, tzinfo=timezone.utc), user_id="other"
    )
    headers = _login_user(create_user, login, scope="u1")

    response = api.get("/debug/llm-calls", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert [row["request_id"] for row in body["results"]] == ["req-own"]
    assert body["results"][0]["user_id"] == "u1"
