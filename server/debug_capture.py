"""原始消息快照的纯逻辑（仅供调试排查）。

写入链路默认只保留 LLM 抽取出的 fact，原始 messages 用完即丢。排查「这条记忆是从哪段
原文抽出来的」时需要一个开关：打开后把本轮请求的 messages 快照随每条抽取出的记忆一起
写进 metadata。关掉时行为与没有这个功能时完全一致。

这里只放不依赖 FastAPI / sqlalchemy / mem0 运行时的函数，方便单测。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

DEBUG_SOURCE_KEY = "debug_source"
MAX_CAPTURED_MESSAGES = 50
MAX_CAPTURED_CONTENT_CHARS = 4000

MAX_DEBUG_PROMPT_CHARS = 200_000
MAX_DEBUG_RESPONSE_CHARS = 100_000
DEBUG_LLM_CALLS_KEEP = 2000


def capture_source_messages(
    messages: List[Dict[str, Any]],
    *,
    captured_at: Optional[str] = None,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    """把一轮 add 的 messages 变成可落进 metadata 的快照。

    只保留 ``role`` / ``content`` 两个字段；非 dict、content 不是字符串的项直接跳过。
    最多取前 ``MAX_CAPTURED_MESSAGES`` 条，单条 content 最多保留
    ``MAX_CAPTURED_CONTENT_CHARS`` 个字符，发生任一截断时 ``truncated`` 为 True。
    ``request_id`` 不为 None 时一并带上，用于关联同一请求里的 LLM 调用记录。
    """
    source = messages if isinstance(messages, list) else []
    captured: List[Dict[str, Any]] = []
    truncated = False

    for message in source:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        if len(captured) >= MAX_CAPTURED_MESSAGES:
            truncated = True
            break
        if len(content) > MAX_CAPTURED_CONTENT_CHARS:
            content = content[:MAX_CAPTURED_CONTENT_CHARS]
            truncated = True
        captured.append({"role": message.get("role"), "content": content})

    snapshot = {
        "captured_at": captured_at if captured_at is not None else datetime.now(timezone.utc).isoformat(),
        "message_count": len(source),
        "truncated": truncated,
        "messages": captured,
    }
    if request_id is not None:
        snapshot["request_id"] = request_id
    return snapshot


def capture_llm_call(
    messages: Any,
    response_text: Any,
    *,
    captured_at: Optional[datetime] = None,
    request_id: Optional[str] = None,
    user_id: Optional[str] = None,
    operation: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """把一次 LLM 调用整理成可直接落进 DebugLlmCall 的字段字典。

    prompt / response 都会按上限截断，但 ``prompt_chars`` / ``response_chars`` 记的是
    截断前的长度，方便判断是不是被截断过。
    """
    if messages:
        try:
            messages_json = json.dumps(messages, ensure_ascii=False)
        except Exception:
            try:
                messages_json = str(messages)
            except Exception:
                messages_json = ""
    else:
        messages_json = ""

    prompt_chars = len(messages_json)
    truncated = False
    if prompt_chars > MAX_DEBUG_PROMPT_CHARS:
        messages_json = messages_json[:MAX_DEBUG_PROMPT_CHARS]
        truncated = True

    if response_text is None:
        raw_response = ""
    elif isinstance(response_text, str):
        raw_response = response_text
    else:
        raw_response = str(response_text)

    response_chars = len(raw_response)
    if response_chars > MAX_DEBUG_RESPONSE_CHARS:
        raw_response = raw_response[:MAX_DEBUG_RESPONSE_CHARS]
        truncated = True

    return {
        "created_at": captured_at if captured_at is not None else datetime.now(timezone.utc),
        "request_id": None if request_id is None else str(request_id)[:64],
        "user_id": None if user_id is None else str(user_id)[:128],
        "operation": "" if operation is None else str(operation)[:32],
        "model_name": "" if model_name is None else str(model_name)[:128],
        "message_count": len(messages) if isinstance(messages, list) else 0,
        "prompt_chars": prompt_chars,
        "response_chars": response_chars,
        "truncated": truncated,
        "messages_json": messages_json,
        "raw_response": raw_response,
    }


def strip_debug_source(record: Optional[Mapping[str, Any]]) -> Any:
    """从一条记忆的返回形状里剥掉快照；返回新对象，绝不就地修改入参。

    支持两种形状，与 ``review._metadata_of`` 保持一致：

    1. SDK 返回形状 ``{"id": ..., "memory": ..., "metadata": {...}}``——快照在
       ``metadata`` 里，替换成去掉 ``DEBUG_SOURCE_KEY`` 的新 dict。
    2. 管理端平铺 payload 形状（``_serialize_memory`` 的输出）——``debug_source`` 与
       ``data`` 同级，直接删掉顶层 key。

    ``record`` 为 None 或不是 Mapping 时原样返回，不报错。
    """
    if not isinstance(record, Mapping):
        return record

    stripped = dict(record)
    metadata = record.get("metadata")
    if isinstance(metadata, Mapping) and DEBUG_SOURCE_KEY in metadata:
        stripped["metadata"] = {key: value for key, value in metadata.items() if key != DEBUG_SOURCE_KEY}
        return stripped
    if DEBUG_SOURCE_KEY in stripped:
        del stripped[DEBUG_SOURCE_KEY]
    return stripped
