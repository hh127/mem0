"""LLM 调用调试记录：capture_llm_call 纯逻辑与 /debug/llm-calls 端点。"""

import json
from datetime import datetime, timedelta, timezone

import db
import pytest
import server_state
import usage_hooks
from conftest import USER_PASSWORD, TestingSessionLocal

from debug_capture import (
    DEBUG_LLM_CALLS_KEEP,
    MAX_DEBUG_PROMPT_CHARS,
    MAX_DEBUG_RESPONSE_CHARS,
    capture_llm_call,
    capture_source_messages,
)
from models import DebugLlmCall


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _reset_debug_switches():
    """两个调试开关都是模块级缓存，用例之间必须复位，否则单跑/选跑会串味。"""
    server_state.set_debug_source_messages_enabled(False)
    server_state.set_debug_llm_calls_enabled(False)
    yield
    server_state.set_debug_source_messages_enabled(False)
    server_state.set_debug_llm_calls_enabled(False)


def _insert_call(created_at, *, request_id="req-1", operation="add"):
    with TestingSessionLocal() as session:
        row = DebugLlmCall(
            created_at=created_at,
            request_id=request_id,
            user_id="u1",
            operation=operation,
            model_name="test-model",
            message_count=1,
            prompt_chars=10,
            response_chars=5,
            truncated=False,
            messages_json=json.dumps([{"role": "user", "content": "hi"}], ensure_ascii=False),
            raw_response="ok",
        )
        session.add(row)
        session.commit()
        return str(row.id)


# --- 纯逻辑 -------------------------------------------------------------------


def test_capture_llm_call_basic_shape():
    captured = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
    messages = [
        {"role": "system", "content": "你是记忆抽取器"},
        {"role": "user", "content": "我住在杭州"},
    ]

    result = capture_llm_call(
        messages,
        "用户住在杭州",
        captured_at=captured,
        request_id="req-1",
        user_id="u1",
        operation="add",
        model_name="test-model",
    )

    expected_json = json.dumps(messages, ensure_ascii=False)
    assert isinstance(result["created_at"], datetime)
    assert result["created_at"] == captured
    assert result["messages_json"] == expected_json
    assert result["message_count"] == 2
    assert result["prompt_chars"] == len(expected_json)
    assert result["response_chars"] == len("用户住在杭州")
    assert result["truncated"] is False
    assert result["request_id"] == "req-1"
    assert result["user_id"] == "u1"
    assert result["operation"] == "add"
    assert result["model_name"] == "test-model"
    assert result["raw_response"] == "用户住在杭州"


def test_capture_llm_call_handles_missing_messages():
    result = capture_llm_call(None, "")

    assert result["messages_json"] == ""
    assert result["message_count"] == 0
    assert result["prompt_chars"] == 0


def test_capture_llm_call_truncates_long_prompt():
    messages = [{"role": "user", "content": "x" * MAX_DEBUG_PROMPT_CHARS}]
    expected_chars = len(json.dumps(messages, ensure_ascii=False))

    result = capture_llm_call(messages, "")

    assert expected_chars > MAX_DEBUG_PROMPT_CHARS
    assert len(result["messages_json"]) == MAX_DEBUG_PROMPT_CHARS
    assert result["prompt_chars"] == expected_chars
    assert result["truncated"] is True


def test_capture_llm_call_truncates_long_response():
    result = capture_llm_call([], "y" * (MAX_DEBUG_RESPONSE_CHARS + 1))

    assert len(result["raw_response"]) == MAX_DEBUG_RESPONSE_CHARS
    assert result["response_chars"] == MAX_DEBUG_RESPONSE_CHARS + 1
    assert result["truncated"] is True


def test_capture_llm_call_handles_none_response():
    result = capture_llm_call([], None)

    assert result["raw_response"] == ""
    assert result["response_chars"] == 0


def test_capture_llm_call_defaults_and_column_widths():
    defaults = capture_llm_call([], "", request_id=None, user_id=None, operation=None, model_name=None)
    assert defaults["request_id"] is None
    assert defaults["user_id"] is None
    assert defaults["operation"] == ""
    assert defaults["model_name"] == ""

    trimmed = capture_llm_call(
        [],
        "",
        request_id="r" * 100,
        user_id="u" * 200,
        operation="o" * 100,
        model_name="m" * 200,
    )
    assert trimmed["request_id"] == "r" * 64
    assert trimmed["user_id"] == "u" * 128
    assert trimmed["operation"] == "o" * 32
    assert trimmed["model_name"] == "m" * 128


def test_capture_source_messages_request_id_is_optional():
    plain = capture_source_messages([{"role": "user", "content": "x"}])
    assert "request_id" not in plain

    with_id = capture_source_messages([{"role": "user", "content": "x"}], request_id="req-1")
    assert with_id["request_id"] == "req-1"


# --- REST 层 -------------------------------------------------------------------


def test_llm_calls_default_off(api, admin_headers):
    response = api.get("/debug/llm-calls", headers=admin_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] is False
    assert body["count"] == 0
    assert body["results"] == []


def test_admin_can_toggle_llm_calls(api, admin_headers):
    enabled = api.post("/debug/llm-calls", json={"enabled": True}, headers=admin_headers)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json() == {"enabled": True}

    state = api.get("/debug/llm-calls", headers=admin_headers)
    assert state.status_code == 200, state.text
    assert state.json()["enabled"] is True


def test_llm_calls_endpoint_permissions(api, admin_headers, create_user, login):
    assert create_user(email="user@example.com", memory_scope="u1").status_code == 201
    headers = _auth(login("user@example.com", USER_PASSWORD)["access_token"])

    forbidden = api.post("/debug/llm-calls", json={"enabled": True}, headers=headers)
    assert forbidden.status_code == 403

    readable = api.get("/debug/llm-calls", headers=headers)
    assert readable.status_code == 200, readable.text
    assert isinstance(readable.json()["enabled"], bool)


def test_list_llm_calls_order_filter_and_limit(api, admin_headers):
    older = _insert_call(
        datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc), request_id="req-old", operation="add"
    )
    newer = _insert_call(
        datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc), request_id="req-new", operation="search"
    )

    body = api.get("/debug/llm-calls", headers=admin_headers).json()
    assert body["count"] == 2
    assert [row["id"] for row in body["results"]] == [newer, older]
    assert body["results"][0]["messages"] == [{"role": "user", "content": "hi"}]

    by_request = api.get(
        "/debug/llm-calls", params={"request_id": "req-old"}, headers=admin_headers
    ).json()
    assert by_request["count"] == 1
    assert by_request["results"][0]["id"] == older

    by_operation = api.get(
        "/debug/llm-calls", params={"operation": "search"}, headers=admin_headers
    ).json()
    assert by_operation["count"] == 1
    assert by_operation["results"][0]["id"] == newer

    limited = api.get("/debug/llm-calls", params={"limit": 1}, headers=admin_headers).json()
    assert limited["count"] == 1
    assert limited["results"][0]["id"] == newer


def test_clear_llm_calls(api, admin_headers):
    now = datetime.now(timezone.utc)
    _insert_call(now)
    _insert_call(now + timedelta(seconds=1))

    cleared = api.delete("/debug/llm-calls", headers=admin_headers)

    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"deleted": 2}

    body = api.get("/debug/llm-calls", headers=admin_headers).json()
    assert body["count"] == 0


def test_clear_llm_calls_requires_admin(api, admin_headers, create_user, login):
    assert create_user(email="user@example.com", memory_scope="u1").status_code == 201
    headers = _auth(login("user@example.com", USER_PASSWORD)["access_token"])

    response = api.delete("/debug/llm-calls", headers=headers)
    assert response.status_code == 403


def test_trim_llm_calls_keeps_newest(monkeypatch):
    monkeypatch.setattr(db, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(usage_hooks, "DEBUG_LLM_CALLS_KEEP", 5)

    base = datetime(2026, 11, 18, 0, 0, tzinfo=timezone.utc)
    for index in range(8):
        _insert_call(base + timedelta(minutes=index), request_id=f"req-{index}")

    usage_hooks._trim_llm_calls()

    with TestingSessionLocal() as session:
        remaining = {
            row.request_id for row in session.query(DebugLlmCall).all()
        }
    assert DEBUG_LLM_CALLS_KEEP == 2000
    assert remaining == {f"req-{index}" for index in range(3, 8)}
