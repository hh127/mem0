import json
import logging
import os
import threading
from copy import deepcopy
from typing import Any, Callable, Dict

from mem0 import Memory

_state_lock = threading.RLock()
# Serializes config mutations without holding _state_lock across Memory.from_config
# (which opens provider clients and may do network I/O). Readers only need _state_lock.
_update_lock = threading.Lock()
_current_config: Dict[str, Any] = {}
_memory_instance: Memory | None = None
_session_factory: Callable | None = None


def set_session_factory(factory: Callable) -> None:
    global _session_factory
    _session_factory = factory


def _load_overrides() -> Dict[str, Any]:
    try:
        if _session_factory is None:
            return {}
        from models import Settings

        session = _session_factory()
        try:
            row = session.get(Settings, "config_overrides")
            if row is None:
                return {}
            return json.loads(row.value)
        finally:
            session.close()
    except Exception:
        return {}


def _save_overrides(overrides: Dict[str, Any]) -> bool:
    """Persist config overrides; returns False when the write failed (caller rolls back)."""
    try:
        if _session_factory is None:
            return True
        from models import Settings
        from sqlalchemy.dialects.postgresql import insert

        session = _session_factory()
        try:
            serialized = json.dumps(overrides)
            stmt = (
                insert(Settings)
                .values(key="config_overrides", value=serialized)
                .on_conflict_do_update(
                    index_elements=[Settings.key],
                    set_={"value": serialized},
                )
            )
            session.execute(stmt)
            session.commit()
        finally:
            session.close()
        return True
    except Exception:
        logging.warning("Failed to persist config overrides to database", exc_info=True)
        return False


def _load_setting(key: str) -> str | None:
    """Read a single settings row. Returns None when absent or the DB is unavailable."""
    try:
        if _session_factory is None:
            return None
        from models import Settings

        session = _session_factory()
        try:
            row = session.get(Settings, key)
            return row.value if row is not None else None
        finally:
            session.close()
    except Exception:
        return None


def _save_setting(key: str, value: str) -> None:
    """Upsert a single settings row (best-effort, same contract as _save_overrides)."""
    try:
        if _session_factory is None:
            return
        from models import Settings
        from sqlalchemy.dialects.postgresql import insert

        session = _session_factory()
        try:
            stmt = (
                insert(Settings)
                .values(key=key, value=value)
                .on_conflict_do_update(
                    index_elements=[Settings.key],
                    set_={"value": value},
                )
            )
            session.execute(stmt)
            session.commit()
        finally:
            session.close()
    except Exception:
        logging.warning("Failed to persist setting %s to database", key, exc_info=True)


# --- Search-time decay toggle -------------------------------------------------
# The mem0 library reads MEM0_DECAY from os.environ on every search (see
# mem0/memory/decay.py:is_enabled), so flipping the process env takes effect
# immediately — no Memory rebuild and no container restart required.

DECAY_SETTING_KEY = "decay_enabled"
_TRUTHY = {"1", "true", "yes", "on"}


def get_decay_enabled() -> bool:
    return os.environ.get("MEM0_DECAY", "").strip().lower() in _TRUTHY


def set_decay_enabled(enabled: bool) -> bool:
    os.environ["MEM0_DECAY"] = "true" if enabled else "false"
    _save_setting(DECAY_SETTING_KEY, "true" if enabled else "false")
    return enabled


def restore_decay_setting() -> None:
    """Re-apply the persisted toggle at startup; an unset row leaves the env alone."""
    raw = _load_setting(DECAY_SETTING_KEY)
    if raw is None:
        return
    os.environ["MEM0_DECAY"] = "true" if raw.strip().lower() in _TRUTHY else "false"


# --- Default memory expiry ----------------------------------------------------
# Applied by the REST layer (main.add_memory) when a create call omits
# `expiration_date`. Unlike the decay toggle, the mem0 library never reads this
# value, so a module-level cache plus the settings row is enough — no os.environ
# hop and no Memory rebuild. Persisted under one key so the choice survives restarts.

DEFAULT_EXPIRY_SETTING_KEY = "default_expiry_days"
_default_expiry_days: int | None = None


def get_default_expiry_days() -> int | None:
    """Days after creation at which a new memory expires; ``None`` means never."""
    return _default_expiry_days


def set_default_expiry_days(days: int | None) -> int | None:
    """Persist the default. A missing / non-positive value is stored as "never"."""
    global _default_expiry_days
    normalized = days if isinstance(days, int) and days > 0 else None
    _default_expiry_days = normalized
    _save_setting(DEFAULT_EXPIRY_SETTING_KEY, "" if normalized is None else str(normalized))
    return normalized


def restore_default_expiry_setting() -> None:
    """Re-apply the persisted default at startup; an unset row leaves it as never."""
    global _default_expiry_days
    raw = _load_setting(DEFAULT_EXPIRY_SETTING_KEY)
    if raw is None:
        return
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return
    _default_expiry_days = value if value > 0 else None


# --- 原始消息快照（调试开关）--------------------------------------------------
# 调试排查用：开启后 REST 层把本轮请求的原始 messages 快照随每条抽取出的记忆写进
# metadata，方便回看记忆是从哪段原文抽出来的。库本身不读这个值，所以只需模块级缓存
# 加 Settings 行（与 default_expiry 同样的三件套），重启后由 restore_... 恢复。
# 默认关闭，关闭时行为与没有这个功能完全一致。

DEBUG_SOURCE_MESSAGES_SETTING_KEY = "debug_source_messages_enabled"
_debug_source_messages_enabled: bool = False


def get_debug_source_messages_enabled() -> bool:
    """原始消息调试快照是否开启（默认关闭）。"""
    return _debug_source_messages_enabled


def set_debug_source_messages_enabled(enabled: bool) -> bool:
    """更新模块级缓存并持久化；返回规范化后的开关值。"""
    global _debug_source_messages_enabled
    normalized = bool(enabled)
    _debug_source_messages_enabled = normalized
    _save_setting(DEBUG_SOURCE_MESSAGES_SETTING_KEY, "true" if normalized else "false")
    return normalized


def restore_debug_source_messages_setting() -> None:
    """启动时重新应用持久化的调试开关；行不存在则保持关闭。"""
    global _debug_source_messages_enabled
    raw = _load_setting(DEBUG_SOURCE_MESSAGES_SETTING_KEY)
    if raw is None:
        return
    _debug_source_messages_enabled = raw.strip().lower() in _TRUTHY


# --- LLM 调用调试记录（调试开关）----------------------------------------------
# 调试排查用：开启后把每次 LLM chat 调用的 prompt 与原始返回写进独立的
# debug_llm_calls 表（不进记忆 payload）。与 debug_source_messages 一样是模块级缓存
# 加 Settings 行，重启后由 restore_... 恢复。默认关闭，关闭时行为与没有这个功能一致。

DEBUG_LLM_CALLS_SETTING_KEY = "debug_llm_calls_enabled"
_debug_llm_calls_enabled: bool = False


def get_debug_llm_calls_enabled() -> bool:
    """LLM 调用调试记录是否开启（默认关闭）。"""
    return _debug_llm_calls_enabled


def set_debug_llm_calls_enabled(enabled: bool) -> bool:
    """更新模块级缓存并持久化；返回规范化后的开关值。"""
    global _debug_llm_calls_enabled
    normalized = bool(enabled)
    _debug_llm_calls_enabled = normalized
    _save_setting(DEBUG_LLM_CALLS_SETTING_KEY, "true" if normalized else "false")
    return normalized


def restore_debug_llm_calls_setting() -> None:
    """启动时重新应用持久化的调试开关；行不存在则保持关闭。"""
    global _debug_llm_calls_enabled
    raw = _load_setting(DEBUG_LLM_CALLS_SETTING_KEY)
    if raw is None:
        return
    _debug_llm_calls_enabled = raw.strip().lower() in _TRUTHY


def _merge_config(base: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = deepcopy(base)

    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_config(merged[key], value)
        else:
            merged[key] = value

    return merged


def _without_disabled_categories(config: Dict[str, Any]) -> Dict[str, Any]:
    """Drop ``enabled: false`` entries from the catalog the Memory instance is built with.

    The stored config keeps the full catalog (the dashboard shows disabled categories and
    can re-enable them), but the classifier must never see one — otherwise a category the
    user switched off can still be assigned to new memories. An all-disabled catalog
    becomes empty, which is exactly "categorization off".
    """
    catalog = config.get("custom_categories")
    if not isinstance(catalog, list):
        return config
    enabled = [entry for entry in catalog if not (isinstance(entry, dict) and entry.get("enabled") is False)]
    if len(enabled) == len(catalog):
        return config
    trimmed = deepcopy(config)
    trimmed["custom_categories"] = enabled
    return trimmed


def initialize_state(default_config: Dict[str, Any]) -> None:
    global _current_config, _memory_instance
    restore_decay_setting()
    restore_default_expiry_setting()
    restore_debug_source_messages_setting()
    restore_debug_llm_calls_setting()
    with _state_lock:
        _current_config = deepcopy(default_config)
        overrides = _load_overrides()
        if overrides:
            _current_config = _merge_config(_current_config, overrides)
        _memory_instance = Memory.from_config(_without_disabled_categories(_current_config))


def update_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Apply a configuration change atomically.

    The new ``Memory`` is built outside ``_state_lock`` on purpose: ``Memory.from_config``
    opens provider clients (network I/O), and holding the state lock would block every
    request that calls ``get_memory_instance()``. A failed build or failed persist must
    leave the previous config + instance in place — the old implementation swapped the
    config first, so one rejected config could leave the runtime permanently inconsistent.
    """
    global _current_config, _memory_instance
    with _update_lock:
        with _state_lock:
            next_config = _merge_config(_current_config, updates)
        new_instance = Memory.from_config(_without_disabled_categories(next_config))
        with _state_lock:
            previous_config, previous_instance = _current_config, _memory_instance
            _current_config, _memory_instance = next_config, new_instance
        overrides = _load_overrides()
        overrides = _merge_config(overrides, updates)
        if not _save_overrides(overrides):
            with _state_lock:
                _current_config, _memory_instance = previous_config, previous_instance
            raise RuntimeError("Could not persist the new configuration.")
        return deepcopy(next_config)


def get_current_config() -> Dict[str, Any]:
    with _state_lock:
        return deepcopy(_current_config)


def get_memory_instance() -> Memory:
    with _state_lock:
        if _memory_instance is None:
            raise RuntimeError("Mem0 runtime has not been initialized.")
        return _memory_instance
