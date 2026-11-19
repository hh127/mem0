"""原始消息快照（调试开关）：纯逻辑与 /debug/source-messages、列表/搜索剥离。"""

import pytest
import server_state

from conftest import USER_PASSWORD

from debug_capture import (
    DEBUG_SOURCE_KEY,
    MAX_CAPTURED_CONTENT_CHARS,
    MAX_CAPTURED_MESSAGES,
    capture_source_messages,
    strip_debug_source,
)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _create_memory(api, headers, **overrides):
    payload = {
        "messages": [{"role": "user", "content": "我喜欢深色界面"}],
        "user_id": "u1",
    }
    payload.update(overrides)
    return api.post("/memories", json=payload, headers=headers)


@pytest.fixture(autouse=True)
def _reset_debug_switch():
    """开关是模块级缓存，用例之间必须复位，否则单跑/选跑会串味。"""
    server_state.set_debug_source_messages_enabled(False)
    yield
    server_state.set_debug_source_messages_enabled(False)


# --- 纯逻辑 -------------------------------------------------------------------


def test_capture_source_messages_basic_shape():
    snapshot = capture_source_messages(
        [
            {"role": "user", "content": "我住在杭州"},
            {"role": "assistant", "content": "好的，记住了"},
        ],
        captured_at="2026-11-18T00:00:00+00:00",
    )
    assert snapshot == {
        "captured_at": "2026-11-18T00:00:00+00:00",
        "message_count": 2,
        "truncated": False,
        "messages": [
            {"role": "user", "content": "我住在杭州"},
            {"role": "assistant", "content": "好的，记住了"},
        ],
    }


def test_capture_source_messages_caps_message_count():
    messages = [{"role": "user", "content": f"m{i}"} for i in range(60)]
    snapshot = capture_source_messages(messages, captured_at="now")

    assert snapshot["message_count"] == 60
    assert snapshot["truncated"] is True
    assert len(snapshot["messages"]) == MAX_CAPTURED_MESSAGES
    assert snapshot["messages"][0]["content"] == "m0"
    assert snapshot["messages"][-1]["content"] == f"m{MAX_CAPTURED_MESSAGES - 1}"


def test_capture_source_messages_truncates_long_content():
    snapshot = capture_source_messages(
        [{"role": "user", "content": "x" * (MAX_CAPTURED_CONTENT_CHARS + 1)}],
        captured_at="now",
    )

    assert snapshot["truncated"] is True
    assert len(snapshot["messages"][0]["content"]) == MAX_CAPTURED_CONTENT_CHARS


def test_capture_source_messages_skips_invalid_items():
    snapshot = capture_source_messages(
        [
            "not a dict",
            {"role": "user", "content": None},
            {"role": "user", "content": 42},
            {"role": "user", "content": "保留"},
        ],
        captured_at="now",
    )

    assert snapshot["messages"] == [{"role": "user", "content": "保留"}]
    assert snapshot["message_count"] == 4
    assert snapshot["truncated"] is False


def test_strip_debug_source_sdk_shape_does_not_mutate_input():
    original = {
        "id": "m1",
        "memory": "喜欢深色界面",
        "metadata": {DEBUG_SOURCE_KEY: {"messages": []}, "source": "test"},
    }

    stripped = strip_debug_source(original)

    assert stripped == {"id": "m1", "memory": "喜欢深色界面", "metadata": {"source": "test"}}
    assert DEBUG_SOURCE_KEY in original["metadata"], "调用方的 dict 不能被就地修改"


def test_strip_debug_source_flat_payload_shape():
    original = {"data": "喜欢深色界面", DEBUG_SOURCE_KEY: {"messages": []}, "review_status": "approved"}

    stripped = strip_debug_source(original)

    assert stripped == {"data": "喜欢深色界面", "review_status": "approved"}
    assert DEBUG_SOURCE_KEY in original, "调用方的 dict 不能被就地修改"


def test_strip_debug_source_passes_through_other_values():
    assert strip_debug_source(None) is None

    value = ["not", "a", "mapping"]
    assert strip_debug_source(value) is value


# --- REST 层 -------------------------------------------------------------------


def test_debug_source_disabled_by_default(api, admin_headers, memory):
    response = _create_memory(api, admin_headers)

    assert response.status_code == 200, response.text
    assert DEBUG_SOURCE_KEY not in (memory.add_calls[-1].get("metadata") or {})


def test_enable_debug_source_captures_messages(api, admin_headers, memory):
    enabled = api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json() == {"enabled": True}

    messages = [
        {"role": "user", "content": "我住在杭州"},
        {"role": "assistant", "content": "好的，记住了"},
    ]
    response = _create_memory(api, admin_headers, messages=messages)
    assert response.status_code == 200, response.text

    snapshot = memory.add_calls[-1]["metadata"][DEBUG_SOURCE_KEY]
    assert snapshot["messages"] == messages
    assert snapshot["message_count"] == 2


def test_debug_source_skips_manual_infer_false(api, admin_headers, memory):
    api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)

    response = _create_memory(api, admin_headers, infer=False)

    assert response.status_code == 200, response.text
    assert DEBUG_SOURCE_KEY not in (memory.add_calls[-1].get("metadata") or {})


def test_debug_source_injects_when_infer_explicitly_true(api, admin_headers, memory):
    api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)

    response = _create_memory(api, admin_headers, infer=True)

    assert response.status_code == 200, response.text
    assert DEBUG_SOURCE_KEY in (memory.add_calls[-1].get("metadata") or {})


def test_single_memory_includes_debug_source(api, admin_headers, memory):
    api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)
    created = _create_memory(api, admin_headers)
    assert created.status_code == 200, created.text
    memory_id = created.json()["results"][0]["id"]

    fetched = api.get(f"/memories/{memory_id}", headers=admin_headers)

    assert fetched.status_code == 200, fetched.text
    assert DEBUG_SOURCE_KEY in (fetched.json().get("metadata") or {})


def test_list_memories_hides_debug_source_by_default(api, admin_headers, memory):
    api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)
    created = _create_memory(api, admin_headers)
    assert created.status_code == 200, created.text
    memory_id = created.json()["results"][0]["id"]

    # 无过滤器分支（管理员全量列表）。
    listed = api.get("/memories", headers=admin_headers)
    assert listed.status_code == 200, listed.text
    row = next(item for item in listed.json()["results"] if item["id"] == memory_id)
    assert DEBUG_SOURCE_KEY not in (row.get("metadata") or {})

    with_source = api.get("/memories", params={"include_source": "true"}, headers=admin_headers)
    assert with_source.status_code == 200, with_source.text
    row = next(item for item in with_source.json()["results"] if item["id"] == memory_id)
    assert DEBUG_SOURCE_KEY in (row.get("metadata") or {})

    # 有过滤器分支。
    filtered = api.get("/memories", params={"user_id": "u1"}, headers=admin_headers)
    assert filtered.status_code == 200, filtered.text
    row = next(item for item in filtered.json()["results"] if item["id"] == memory_id)
    assert DEBUG_SOURCE_KEY not in (row.get("metadata") or {})

    filtered_source = api.get(
        "/memories", params={"user_id": "u1", "include_source": "true"}, headers=admin_headers
    )
    assert filtered_source.status_code == 200, filtered_source.text
    row = next(item for item in filtered_source.json()["results"] if item["id"] == memory_id)
    assert DEBUG_SOURCE_KEY in (row.get("metadata") or {})


def test_debug_source_endpoint_permissions(api, admin_headers, create_user, login):
    assert create_user(email="user@example.com", memory_scope="u1").status_code == 201
    headers = _auth(login("user@example.com", USER_PASSWORD)["access_token"])

    forbidden = api.post("/debug/source-messages", json={"enabled": True}, headers=headers)
    assert forbidden.status_code == 403

    readable = api.get("/debug/source-messages", headers=headers)
    assert readable.status_code == 200, readable.text
    assert isinstance(readable.json()["enabled"], bool)


def test_disable_debug_source_stops_injection(api, admin_headers, memory):
    api.post("/debug/source-messages", json={"enabled": True}, headers=admin_headers)
    disabled = api.post("/debug/source-messages", json={"enabled": False}, headers=admin_headers)

    assert disabled.status_code == 200, disabled.text
    assert disabled.json() == {"enabled": False}

    response = _create_memory(api, admin_headers)
    assert response.status_code == 200, response.text
    assert DEBUG_SOURCE_KEY not in (memory.add_calls[-1].get("metadata") or {})
