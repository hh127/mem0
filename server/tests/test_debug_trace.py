"""写入过程追踪：GET /debug/trace 的完整链路与 scope 隔离。"""

import json
from datetime import datetime, timezone

import pytest
import server_state
from conftest import USER_PASSWORD, TestingSessionLocal

from models import DebugLlmCall

EXPECTED_NOTES = (
    "source_messages 是这次写入收到的原始对话；llm_calls 是同一 request_id 发生的全部模型调用"
    "（自动抽取时通常是「抽取」+「分类」两次）；memories 是最终落库的记忆。"
    "对照三者可以看出哪句话被抽成了哪条记忆、有没有遗漏或臆造。"
)

TRACE_KEYS = {
    "request_id",
    "found",
    "user_id",
    "captured_at",
    "source_messages",
    "counts",
    "llm_calls",
    "memories",
    "notes",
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


def _snapshot(request_id: str) -> dict:
    return {
        "captured_at": "2026-11-19T18:03:28.703484+00:00",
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
):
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


def test_admin_trace_full_chain(api, admin_headers, memory):
    snapshot = _snapshot("req-1")
    first_id = memory.seed(
        "用户居住在杭州",
        user_id="u1",
        categories=["个人信息"],
        hash="hash-1",
        debug_source=snapshot,
    )
    second_id = memory.seed(
        "用户喜欢深色界面",
        user_id="u1",
        categories=["个人偏好"],
        hash="hash-2",
        debug_source=snapshot,
    )
    _insert_call("req-1", datetime(2026, 11, 19, 18, 3, 37, tzinfo=timezone.utc))
    _insert_call("req-1", datetime(2026, 11, 19, 18, 3, 36, tzinfo=timezone.utc))

    response = api.get("/debug/trace", params={"request_id": "req-1"}, headers=admin_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TRACE_KEYS
    assert body["found"] is True
    assert body["user_id"] == "u1"
    assert body["captured_at"] == snapshot["captured_at"]
    assert body["source_messages"] == snapshot["messages"]
    assert body["counts"] == {"llm_calls": 2, "memories": 2}
    assert body["notes"] == EXPECTED_NOTES

    assert set(body["llm_calls"][0]) == {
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
    assert [call["created_at"] for call in body["llm_calls"]] == sorted(
        call["created_at"] for call in body["llm_calls"]
    )
    assert body["llm_calls"][0]["messages"] == [{"role": "user", "content": "我住在杭州"}]

    memories = {item["id"]: item for item in body["memories"]}
    assert set(memories) == {first_id, second_id}
    for item in body["memories"]:
        assert set(item) == {
            "id",
            "memory",
            "categories",
            "hash",
            "created_at",
            "updated_at",
            "event",
        }
        assert item["event"] == "ADD"
    assert memories[first_id]["memory"] == "用户居住在杭州"
    assert memories[first_id]["categories"] == ["个人信息"]


def test_unknown_request_id_returns_found_false(api, admin_headers):
    response = api.get("/debug/trace", params={"request_id": "missing"}, headers=admin_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TRACE_KEYS
    assert body["found"] is False
    assert body["user_id"] is None
    assert body["captured_at"] is None
    assert body["source_messages"] is None
    assert body["counts"] == {"llm_calls": 0, "memories": 0}
    assert body["llm_calls"] == []
    assert body["memories"] == []
    assert body["notes"] == EXPECTED_NOTES


def test_missing_request_id_is_rejected(api, admin_headers):
    response = api.get("/debug/trace", headers=admin_headers)
    assert response.status_code == 422


def test_non_admin_can_only_trace_own_scope(api, create_user, login, memory):
    memory.seed(
        "别人的记忆", user_id="other", debug_source=_snapshot("req-other")
    )
    _insert_call(
        "req-other",
        datetime(2026, 11, 19, 18, 0, 0, tzinfo=timezone.utc),
        user_id="other",
    )
    memory.seed("自己的记忆", user_id="u1", debug_source=_snapshot("req-self"))
    _insert_call(
        "req-self",
        datetime(2026, 11, 19, 18, 1, 0, tzinfo=timezone.utc),
        user_id="u1",
    )
    headers = _login_user(create_user, login, scope="u1")

    forbidden = api.get(
        "/debug/trace", params={"request_id": "req-other"}, headers=headers
    )
    assert forbidden.status_code == 200, forbidden.text
    assert forbidden.json()["found"] is False
    assert forbidden.json()["memories"] == []

    own = api.get("/debug/trace", params={"request_id": "req-self"}, headers=headers)
    assert own.status_code == 200, own.text
    body = own.json()
    assert body["found"] is True
    assert body["counts"] == {"llm_calls": 1, "memories": 1}
    assert [item["memory"] for item in body["memories"]] == ["自己的记忆"]


def test_admin_falls_back_to_snapshot_without_llm_calls(api, admin_headers, memory):
    snapshot = _snapshot("req-snap-only")
    memory_id = memory.seed(
        "用户居住在杭州",
        user_id="u1",
        categories=["个人信息"],
        hash="hash-snap",
        debug_source=snapshot,
    )

    response = api.get(
        "/debug/trace", params={"request_id": "req-snap-only"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TRACE_KEYS
    assert body["found"] is True
    assert body["request_id"] == "req-snap-only"
    assert body["user_id"] == "u1"
    assert body["captured_at"] == snapshot["captured_at"]
    assert body["source_messages"] == snapshot["messages"]
    assert body["counts"] == {"llm_calls": 0, "memories": 1}
    assert body["llm_calls"] == []
    assert body["notes"] == EXPECTED_NOTES
    assert [item["id"] for item in body["memories"]] == [memory_id]
    assert body["memories"][0]["event"] == "ADD"
    assert set(body["memories"][0]) == {
        "id",
        "memory",
        "categories",
        "hash",
        "created_at",
        "updated_at",
        "event",
    }
    assert body["memories"][0]["categories"] == ["个人信息"]


def test_admin_fallback_collects_all_memories_sharing_request_id(api, admin_headers, memory):
    snapshot = _snapshot("req-snap-shared")
    memory.seed("用户居住在杭州", user_id="u1", debug_source=snapshot)
    memory.seed("用户喜欢深色界面", user_id="u1", debug_source=snapshot)

    response = api.get(
        "/debug/trace", params={"request_id": "req-snap-shared"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["found"] is True
    assert body["counts"] == {"llm_calls": 0, "memories": 2}
    assert len(body["memories"]) == 2


def test_non_admin_fallback_hides_other_scope_snapshot(
    api, create_user, login, memory
):
    memory.seed(
        "别人的记忆", user_id="other", debug_source=_snapshot("req-other-snap")
    )
    headers = _login_user(create_user, login, scope="u1")

    response = api.get(
        "/debug/trace", params={"request_id": "req-other-snap"}, headers=headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TRACE_KEYS
    assert body["found"] is False
    assert body["memories"] == []


def test_non_admin_fallback_finds_own_snapshot(api, create_user, login, memory):
    memory.seed("自己的记忆", user_id="u1", debug_source=_snapshot("req-self-snap"))
    headers = _login_user(create_user, login, scope="u1")

    response = api.get(
        "/debug/trace", params={"request_id": "req-self-snap"}, headers=headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["found"] is True
    assert body["user_id"] == "u1"
    assert body["counts"] == {"llm_calls": 0, "memories": 1}


def test_admin_fallback_finds_expired_memory(api, admin_headers, memory):
    snapshot = _snapshot("req-expired-snap")
    memory_id = memory.seed(
        "已过期的记忆",
        user_id="u1",
        debug_source=snapshot,
        expiration_date="2020-01-01T00:00:00+00:00",
    )

    response = api.get(
        "/debug/trace", params={"request_id": "req-expired-snap"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["found"] is True
    assert body["counts"] == {"llm_calls": 0, "memories": 1}
    assert [item["id"] for item in body["memories"]] == [memory_id]


def test_llm_calls_path_is_not_taken_over_by_fallback(api, admin_headers, memory):
    memory.seed("用户居住在杭州", user_id="u1", debug_source=_snapshot("req-main"))
    _insert_call("req-main", datetime(2026, 11, 19, 18, 3, 37, tzinfo=timezone.utc))

    response = api.get(
        "/debug/trace", params={"request_id": "req-main"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["found"] is True
    assert body["counts"]["llm_calls"] != 0
    assert body["counts"] == {"llm_calls": 1, "memories": 1}
    assert len(body["llm_calls"]) == 1


def test_trace_without_memories(api, admin_headers):
    _insert_call(
        "req-deleted",
        datetime(2026, 11, 19, 18, 2, 0, tzinfo=timezone.utc),
    )

    response = api.get(
        "/debug/trace", params={"request_id": "req-deleted"}, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["found"] is True
    assert body["counts"] == {"llm_calls": 1, "memories": 0}
    assert body["memories"] == []
    assert body["source_messages"] is None
    assert body["captured_at"] is None
