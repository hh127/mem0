"""写入对照：GET /debug/writes 与 POST /debug/writes/export。"""

import json
from datetime import datetime, timezone

import pytest
import server_state
from conftest import USER_PASSWORD, TestingSessionLocal

from models import DebugLlmCall

EXPECTED_NOTES = (
    "输入消息来自写入时的快照或该次调用的 prompt，输出记忆是这次写入最终落库的结果；"
    "只开其中一个调试开关也能列出写入，两者都有时 source 为 both。"
)

WRITE_KEYS = {
    "request_id",
    "user_id",
    "captured_at",
    "source",
    "message_count",
    "input_truncated",
    "input_messages",
    "llm_call_count",
    "memories",
}

LLM_CALL_KEYS = {
    "created_at",
    "operation",
    "model_name",
    "message_count",
    "prompt_chars",
    "response_chars",
    "truncated",
    "messages",
    "response",
}

MEMORY_KEYS = {
    "id",
    "memory",
    "categories",
    "hash",
    "created_at",
    "updated_at",
    "event",
}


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


def _snapshot(request_id: str, captured_at: str = "2026-11-19T18:03:28.703484+00:00") -> dict:
    return {
        "captured_at": captured_at,
        "message_count": 2,
        "truncated": False,
        "request_id": request_id,
        "messages": [
            {"role": "user", "content": "我住在杭州"},
            {"role": "assistant", "content": "好的，记住了"},
        ],
    }


def _insert_call(
    request_id: str,
    created_at: datetime,
    *,
    user_id: str = "u1",
    operation: str = "add",
    truncated: bool = False,
):
    with TestingSessionLocal() as session:
        session.add(
            DebugLlmCall(
                request_id=request_id,
                user_id=user_id,
                operation=operation,
                model_name="test-model",
                message_count=1,
                prompt_chars=100,
                response_chars=10,
                truncated=truncated,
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


def _writes(api, headers, **params) -> dict:
    response = api.get("/debug/writes", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_snapshot_only(api, admin_headers, memory):
    snapshot = _snapshot("req-snap")
    memory_id = memory.seed(
        "用户居住在杭州",
        user_id="u1",
        categories=["个人信息"],
        hash="hash-1",
        debug_source=snapshot,
    )

    body = _writes(api, admin_headers)

    assert set(body) == {"enabled", "filters", "counts", "writes", "notes"}
    assert body["enabled"] == {"source_messages": False, "llm_calls": False}
    assert body["filters"] == {"user_id": None, "limit": 50}
    assert body["counts"] == {"writes": 1}
    assert body["notes"] == EXPECTED_NOTES

    write = body["writes"][0]
    assert set(write) == WRITE_KEYS
    assert write["request_id"] == "req-snap"
    assert write["source"] == "snapshot"
    assert write["user_id"] == "u1"
    assert write["captured_at"] == snapshot["captured_at"]
    assert write["input_messages"] == snapshot["messages"]
    assert write["message_count"] == 2
    assert write["input_truncated"] is False
    assert write["llm_call_count"] == 0
    assert len(write["memories"]) == 1
    assert set(write["memories"][0]) == MEMORY_KEYS
    assert write["memories"][0]["id"] == memory_id
    assert write["memories"][0]["event"] == "ADD"


def test_llm_call_only(api, admin_headers):
    _insert_call(
        "req-call",
        datetime(2026, 11, 19, 18, 3, 37, tzinfo=timezone.utc),
    )

    body = _writes(api, admin_headers)

    assert body["counts"] == {"writes": 1}
    write = body["writes"][0]
    assert write["request_id"] == "req-call"
    assert write["source"] == "llm_call"
    assert write["user_id"] == "u1"
    assert write["captured_at"] == "2026-11-19T18:03:37+00:00"
    assert write["input_messages"] == [{"role": "user", "content": "我住在杭州"}]
    assert write["message_count"] == 1
    assert write["llm_call_count"] == 1
    assert write["memories"] == []


def test_snapshot_and_llm_calls_are_merged(api, admin_headers, memory):
    snapshot = _snapshot("req-both")
    memory.seed("用户居住在杭州", user_id="u1", debug_source=snapshot)
    _insert_call(
        "req-both", datetime(2026, 11, 19, 18, 3, 37, tzinfo=timezone.utc)
    )
    _insert_call(
        "req-both", datetime(2026, 11, 19, 18, 3, 38, tzinfo=timezone.utc)
    )

    body = _writes(api, admin_headers)

    assert body["counts"] == {"writes": 1}
    write = body["writes"][0]
    assert write["source"] == "both"
    assert write["llm_call_count"] == 2
    assert len(write["memories"]) == 1
    assert write["input_messages"] == snapshot["messages"]


def test_memories_sharing_request_id_stay_one_write(api, admin_headers, memory):
    snapshot = _snapshot("req-shared")
    memory.seed("用户居住在杭州", user_id="u1", debug_source=snapshot)
    memory.seed("用户喜欢深色界面", user_id="u1", debug_source=snapshot)

    body = _writes(api, admin_headers)

    assert body["counts"] == {"writes": 1}
    write = body["writes"][0]
    assert write["request_id"] == "req-shared"
    assert write["user_id"] == "u1"
    assert len(write["memories"]) == 2
    assert {item["memory"] for item in write["memories"]} == {
        "用户居住在杭州",
        "用户喜欢深色界面",
    }


def test_writes_are_sorted_by_captured_at_desc(api, admin_headers, memory):
    memory.seed(
        "较早的记忆",
        user_id="u1",
        debug_source=_snapshot("req-old", "2026-11-19T18:00:00+00:00"),
    )
    memory.seed(
        "较新的记忆",
        user_id="u1",
        debug_source=_snapshot("req-new", "2026-11-19T19:00:00+00:00"),
    )

    body = _writes(api, admin_headers)

    assert [write["request_id"] for write in body["writes"]] == ["req-new", "req-old"]


def test_limit_truncates_writes(api, admin_headers, memory):
    memory.seed(
        "较早的记忆",
        user_id="u1",
        debug_source=_snapshot("req-old", "2026-11-19T18:00:00+00:00"),
    )
    memory.seed(
        "较新的记忆",
        user_id="u1",
        debug_source=_snapshot("req-new", "2026-11-19T19:00:00+00:00"),
    )

    body = _writes(api, admin_headers, limit=1)

    assert body["filters"] == {"user_id": None, "limit": 1}
    assert body["counts"] == {"writes": 1}
    assert [write["request_id"] for write in body["writes"]] == ["req-new"]


def test_non_admin_sees_only_own_scope(api, create_user, login, memory):
    memory.seed("别人的记忆", user_id="other", debug_source=_snapshot("req-other"))
    _insert_call(
        "req-other",
        datetime(2026, 11, 19, 18, 0, 0, tzinfo=timezone.utc),
        user_id="other",
    )
    memory.seed("自己的记忆", user_id="u1", debug_source=_snapshot("req-self"))
    headers = _login_user(create_user, login, scope="u1")

    body = _writes(api, headers)

    assert body["filters"] == {"user_id": "u1", "limit": 50}
    assert body["counts"] == {"writes": 1}
    assert [write["request_id"] for write in body["writes"]] == ["req-self"]


def test_admin_user_filter_and_non_admin_forbidden_scope(
    api, admin_headers, create_user, login, memory
):
    memory.seed("甲的记忆", user_id="alice", debug_source=_snapshot("req-alice"))
    memory.seed("乙的记忆", user_id="bob", debug_source=_snapshot("req-bob"))

    filtered = _writes(api, admin_headers, user_id="alice")
    assert filtered["filters"] == {"user_id": "alice", "limit": 50}
    assert [write["request_id"] for write in filtered["writes"]] == ["req-alice"]

    headers = _login_user(create_user, login, scope="u1")
    response = api.get(
        "/debug/writes", params={"user_id": "alice"}, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "You can only access memories in your own scope."


def test_export_selected_writes_with_llm_calls(api, admin_headers, memory):
    memory.seed("甲的居住地", user_id="u1", debug_source=_snapshot("req-a"))
    memory.seed("甲的偏好", user_id="u1", debug_source=_snapshot("req-a"))
    memory.seed("乙的居住地", user_id="u1", debug_source=_snapshot("req-b"))
    _insert_call("req-a", datetime(2026, 11, 19, 18, 0, 0, tzinfo=timezone.utc))
    _insert_call("req-b", datetime(2026, 11, 19, 18, 2, 0, tzinfo=timezone.utc))
    _insert_call("req-b", datetime(2026, 11, 19, 18, 1, 0, tzinfo=timezone.utc))

    response = api.post(
        "/debug/writes/export",
        json={"request_ids": ["req-b", "req-a", "req-b"]},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "exported_at",
        "source",
        "notes",
        "filters",
        "counts",
        "writes",
    }
    assert body["source"] == "mem0-console"
    assert body["notes"] == EXPECTED_NOTES
    assert body["filters"] == {"request_ids": ["req-b", "req-a"]}
    assert body["counts"] == {"writes": 2, "memories": 3, "llm_calls": 3}

    writes = {write["request_id"]: write for write in body["writes"]}
    assert list(write["request_id"] for write in body["writes"]) == ["req-b", "req-a"]
    assert writes["req-a"]["source"] == "both"
    assert writes["req-a"]["llm_call_count"] == 1
    assert len(writes["req-a"]["memories"]) == 2
    assert len(writes["req-b"]["llm_calls"]) == 2
    for call in writes["req-b"]["llm_calls"]:
        assert set(call) == LLM_CALL_KEYS
    created = [call["created_at"] for call in writes["req-b"]["llm_calls"]]
    assert created == sorted(created)


def test_export_without_llm_calls_keeps_count(api, admin_headers, memory):
    memory.seed("甲的居住地", user_id="u1", debug_source=_snapshot("req-a"))
    _insert_call("req-a", datetime(2026, 11, 19, 18, 0, 0, tzinfo=timezone.utc))

    response = api.post(
        "/debug/writes/export",
        json={"request_ids": ["req-a"], "include_llm_calls": False},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    write = body["writes"][0]
    assert write["llm_calls"] == []
    assert write["llm_call_count"] == 1
    assert body["counts"] == {"writes": 1, "memories": 1, "llm_calls": 0}


def test_export_rejects_empty_and_too_many_request_ids(api, admin_headers):
    empty = api.post(
        "/debug/writes/export",
        json={"request_ids": []},
        headers=admin_headers,
    )
    assert empty.status_code == 422

    too_many = api.post(
        "/debug/writes/export",
        json={"request_ids": [f"req-{index}" for index in range(201)]},
        headers=admin_headers,
    )
    assert too_many.status_code == 422


def test_export_ignores_other_scope_for_non_admin(
    api, create_user, login, memory
):
    memory.seed("别人的记忆", user_id="other", debug_source=_snapshot("req-other"))
    memory.seed("自己的记忆", user_id="u1", debug_source=_snapshot("req-self"))
    headers = _login_user(create_user, login, scope="u1")

    response = api.post(
        "/debug/writes/export",
        json={"request_ids": ["req-other", "req-self"]},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [write["request_id"] for write in body["writes"]] == ["req-self"]
    assert body["counts"] == {"writes": 1, "memories": 1, "llm_calls": 0}


def test_export_unknown_request_id_returns_empty(api, admin_headers):
    response = api.post(
        "/debug/writes/export",
        json={"request_ids": ["missing"]},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["writes"] == []
    assert body["filters"] == {"request_ids": ["missing"]}
    assert body["counts"] == {"writes": 0, "memories": 0, "llm_calls": 0}
