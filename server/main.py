import os

from dotenv import load_dotenv

load_dotenv()
# mem0 官方遥测默认关闭：库在自己的模块加载时读取 MEM0_TELEMETRY，所以必须在
# `from mem0 import ...`（经 server_state 间接导入）之前把它落进 os.environ。
# .env 里显式写 MEM0_TELEMETRY=true 仍可打开（load_dotenv 先执行，setdefault 不覆盖已有值）。
os.environ.setdefault("MEM0_TELEMETRY", "false")

import asyncio
import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import telemetry
from auth import (
    ADMIN_API_KEY,
    AUTH_DISABLED,
    JWT_SECRET,
    enforce_memory_scope,
    memory_user_id,
    require_admin,
    verify_auth,
)
from db import SessionLocal
from debug_capture import DEBUG_SOURCE_KEY, capture_source_messages, strip_debug_source
from errors import (
    UpstreamError,
    install_request_id_logging,
    new_request_id,
    request_id_var,
    upstream_error,
    upstream_error_handler,
)
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from models import DebugLlmCall, RequestLog, User
from pydantic import BaseModel, Field
from rate_limit import limiter
from review import (
    APPROVE_ACTION,
    REJECT_ACTION,
    REJECTED,
    review_patch,
    review_status_of,
    strip_review_metadata,
)
from routers import api_keys as api_keys_router
from routers import auth as auth_router
from routers import entities as entities_router
from routers import requests as requests_router
from routers import users as users_router
from schemas import MessageResponse
from server_state import (
    get_current_config,
    get_debug_llm_calls_enabled,
    get_debug_source_messages_enabled,
    get_decay_enabled,
    get_default_expiry_days,
    get_memory_instance,
    initialize_state,
    set_debug_llm_calls_enabled,
    set_debug_source_messages_enabled,
    set_decay_enabled,
    set_default_expiry_days,
    set_session_factory,
    update_config,
)
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import delete, func, select

from mem0.exceptions import ValidationError as Mem0ValidationError
from usage_hooks import (
    current_usage_context,
    install_usage_hooks,
    reset_usage_context,
    resume_usage_recording,
    set_usage_context,
    suppress_usage_recording,
)

install_request_id_logging()
install_usage_hooks()
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - [%(request_id)s] %(message)s")

MIN_KEY_LENGTH = 16
SENSITIVE_CONFIG_KEYS = {
    "admin_api_key",
    "api_key",
    "authorization",
    "jwt_secret",
    "password",
    "password_hash",
    "secret",
    "token",
}
SKIPPED_REQUEST_LOG_PATHS = {"/api/health", "/docs", "/redoc", "/openapi.json"}
SKIPPED_REQUEST_LOG_PREFIXES = ("/requests",)

BUNDLED_LLM_PROVIDERS = ("openai", "opencode", "anthropic", "gemini")
BUNDLED_EMBEDDER_PROVIDERS = ("openai", "gemini")
ALL_MEMORIES_LIMIT = 1000


def _warn_if_unconfigured() -> None:
    """Pre-auth deployments upgrading into this build will 401 everywhere until
    an admin key or admin user exists. Surface the fix before the support tickets."""
    try:
        with SessionLocal() as session:
            if session.scalar(select(func.count(User.id))) > 0:
                return
    except Exception:
        return

    logging.warning(
        "\n%s\n"
        "  Auth is enabled by default and this server has no admin configured.\n"
        "  Protected endpoints will return 401 until you either:\n"
        "    1. Set ADMIN_API_KEY=<long-random-value>  (fastest, no client changes)\n"
        "    2. Register an admin at http://<host>:3000/setup\n"
        "    3. Set AUTH_DISABLED=true                 (local development only)\n"
        "  Docs: https://docs.mem0.ai/open-source/features/rest-api#authentication\n"
        "%s",
        "=" * 72,
        "=" * 72,
    )


if not AUTH_DISABLED and not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET is required. Set it in .env (generate with `openssl rand -base64 48`) "
        "or set AUTH_DISABLED=true for local development only."
    )

if AUTH_DISABLED:
    logging.warning("AUTH_DISABLED is enabled. Protected endpoints are open for local development only.")
elif ADMIN_API_KEY and len(ADMIN_API_KEY) < MIN_KEY_LENGTH:
    logging.warning(
        "ADMIN_API_KEY is shorter than %d characters - consider using a longer key for production.",
        MIN_KEY_LENGTH,
    )
elif not ADMIN_API_KEY:
    _warn_if_unconfigured()

telemetry.log_status()

POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "postgres")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "postgres")
POSTGRES_COLLECTION_NAME = os.environ.get("POSTGRES_COLLECTION_NAME", "memories")

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
EMBEDDER_BASE_URL = os.environ.get("EMBEDDER_BASE_URL", "")
EMBEDDER_API_KEY = os.environ.get("EMBEDDER_API_KEY", OPENAI_API_KEY)
HISTORY_DB_PATH = os.environ.get("HISTORY_DB_PATH", "/app/history/history.db")
DEFAULT_LLM_MODEL = os.environ.get("MEM0_DEFAULT_LLM_MODEL", "gpt-5-mini")
DEFAULT_EMBEDDER_MODEL = os.environ.get("MEM0_DEFAULT_EMBEDDER_MODEL", "text-embedding-3-small")

EMBEDDING_DIMS = int(os.environ.get("EMBEDDING_DIMS", "4096"))

# --- Optional reranker (third-party cloud rerank API) --------------------------
# Any provider registered in mem0.utils.factory.RerankerFactory may be used
# (cloud_reranker, llm_reranker, cohere, zero_entropy, huggingface,
# sentence_transformer). For provider="cloud_reranker" the simple env vars
# below are sufficient; for anything else set RERANKER_CONFIG_JSON instead.
RERANKER_PROVIDER = os.environ.get("RERANKER_PROVIDER", "").strip()
RERANKER_BASE_URL = os.environ.get("RERANKER_BASE_URL", "").strip()
RERANKER_API_KEY = os.environ.get("RERANKER_API_KEY", "").strip()
RERANKER_MODEL = os.environ.get("MEM0_DEFAULT_RERANKER_MODEL", "").strip()
RERANKER_TOP_K = int(os.environ.get("RERANKER_TOP_K", "3") or 3)
RERANKER_CONFIG_JSON = os.environ.get("RERANKER_CONFIG_JSON", "").strip()


def _build_reranker_config() -> Dict[str, Any]:
    """Build the optional reranker section of DEFAULT_CONFIG.

    Returns an empty dict when no reranker is configured, so the server keeps
    running without reranking (search still works, just without rescoring).
    """
    if RERANKER_CONFIG_JSON:
        try:
            return {"reranker": json.loads(RERANKER_CONFIG_JSON)}
        except json.JSONDecodeError as e:
            logging.warning("RERANKER_CONFIG_JSON is not valid JSON, ignoring: %s", e)
            return {}
    if not RERANKER_PROVIDER:
        return {}

    config: Dict[str, Any] = {"top_k": RERANKER_TOP_K}
    if RERANKER_BASE_URL:
        config["base_url"] = RERANKER_BASE_URL
    if RERANKER_API_KEY:
        config["api_key"] = RERANKER_API_KEY
    if RERANKER_MODEL:
        config["model"] = RERANKER_MODEL
    return {"reranker": {"provider": RERANKER_PROVIDER, "config": config}}


# v3 extraction (ADDITIVE_EXTRACTION_PROMPT) carries NO language instruction, so memories come out
# in ENGLISH even for Chinese input. Upstream ships a `use_input_language=True` block in
# mem0/configs/prompts.py but never wires it up at its call sites. This default keeps extraction
# in Chinese even when the Postgres `config_overrides` row is absent (fresh/reset DB, new host).
# Note: the DB override still wins when it sets custom_instructions.
DEFAULT_CUSTOM_INSTRUCTIONS = os.environ.get(
    "MEM0_CUSTOM_INSTRUCTIONS",
    "【语言要求 — 最重要】无论对话使用何种语言，记忆内容必须始终用【简体中文】书写，"
    "严禁翻译成英文。技术术语、产品型号、公司名、人名、专有名词保持输入中的原样形式。",
)

DEFAULT_CATEGORIES_FILE = os.environ.get(
    "MEM0_CATEGORIES_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "categories.json"),
)


def _load_category_catalog() -> Dict[str, Any]:
    """Load the shipped category catalog: entries (name/description) + ordered decision rules.

    Returns ``{}`` when the file is missing or malformed so the server still boots — a
    deployment shipping no catalog simply ends up with categorization disabled.
    """
    try:
        with open(DEFAULT_CATEGORIES_FILE, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return {}
    except Exception:
        logging.warning("Failed to load category catalog from %s", DEFAULT_CATEGORIES_FILE, exc_info=True)
        return {}
    if not isinstance(payload, dict):
        return {}
    loaded: Dict[str, Any] = {}
    categories = payload.get("categories") or None
    rules = payload.get("decision_rules") or None
    if categories:
        loaded["custom_categories"] = categories
    if rules:
        loaded["custom_category_rules"] = rules
    return loaded


DEFAULT_CONFIG = {
    "version": "v1.1",
    "custom_instructions": DEFAULT_CUSTOM_INSTRUCTIONS,
    # Category catalog (Platform parity): shipped in categories.json, overridable per
    # deployment via MEM0_CATEGORIES_FILE and per project via the config_overrides row.
    **_load_category_catalog(),
    "vector_store": {
        "provider": "pgvector",
        "config": {
            "host": POSTGRES_HOST,
            "port": int(POSTGRES_PORT),
            "dbname": POSTGRES_DB,
            "user": POSTGRES_USER,
            "password": POSTGRES_PASSWORD,
            "collection_name": POSTGRES_COLLECTION_NAME,
            "embedding_model_dims": EMBEDDING_DIMS,
        },
    },
    "llm": {
        "provider": "openai",
        "config": {"api_key": OPENAI_API_KEY, "temperature": 0.2, "model": DEFAULT_LLM_MODEL, **({"openai_base_url": LLM_BASE_URL} if LLM_BASE_URL else {})},
    },
    "embedder": {"provider": "openai", "config": {"api_key": EMBEDDER_API_KEY, "model": DEFAULT_EMBEDDER_MODEL, **({"openai_base_url": EMBEDDER_BASE_URL} if EMBEDDER_BASE_URL else {})}},
    "history_db_path": HISTORY_DB_PATH,
    # Injected only when the RERANKER_* env vars are set.
    **_build_reranker_config(),
}


set_session_factory(SessionLocal)
initialize_state(DEFAULT_CONFIG)


app = FastAPI(
    title="Mem0 REST APIs",
    description=(
        "A REST API for managing and searching memories for your AI Agents and Apps.\n\n"
        "## Authentication\n"
        "Supports Bearer JWT tokens, per-user API keys via `X-API-Key` header, "
        "or the legacy `ADMIN_API_KEY` environment variable. Set `AUTH_DISABLED=true` for local development only."
    ),
    version="1.0.0",
    redirect_slashes=False,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_exception_handler(UpstreamError, upstream_error_handler)
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:3000")
# Extra browser origins allowed to call the API with credentials (the Vite console normally
# proxies same-origin through nginx, but a dev server on :5173 needs its own entry).
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CORS_ORIGINS", "").split(",")
    if origin.strip() and origin.strip() != "*"
]
if any(origin.strip() == "*" for origin in os.environ.get("CORS_ORIGINS", "").split(",")):
    logging.warning(
        "CORS_ORIGINS contains '*' which is ignored: credentials cannot be combined with a wildcard origin."
    )
ALLOWED_ORIGINS = list(dict.fromkeys([DASHBOARD_URL, *CORS_ORIGINS]))
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(api_keys_router.router)
app.include_router(entities_router.router)
app.include_router(requests_router.router)
app.include_router(users_router.router)


class Message(BaseModel):
    role: str = Field(..., description="Role of the message (user or assistant).")
    content: str = Field(..., description="Message content.")


class MemoryCreate(BaseModel):
    messages: List[Message] = Field(..., description="List of messages to store.")
    user_id: Optional[str] = None
    agent_id: Optional[str] = None
    run_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    expiration_date: Optional[str] = Field(None, description="Expiration date in YYYY-MM-DD format.")
    infer: Optional[bool] = Field(None, description="Whether to extract facts from messages. Defaults to True.")
    memory_type: Optional[str] = Field(None, description="Type of memory to store (e.g. 'core').")
    prompt: Optional[str] = Field(None, description="Custom prompt to use for fact extraction.")
    custom_categories: Optional[List[Dict[str, Any]]] = Field(
        None,
        description=(
            "Per-call category catalog: the memories extracted by this call are tagged with the "
            "closest matches and the tags are stored under `categories`. Replaces (does not merge "
            "with) the project catalog. Accepts [{\"name\": ..., \"description\": ...}] or "
            "{\"name\": \"description\"} entries. Defaults to the project catalog."
        ),
    )
    custom_category_rules: Optional[List[str]] = Field(
        None,
        description="Ordered disambiguation rules injected into the categorization prompt for this call.",
    )
    categories: Optional[List[str]] = Field(
        None,
        description=(
            "手动录入（infer=false）时写入的分类标签：原样落库并跳过自动分类。"
            "必须与 infer=false 一起使用；自动抽取模式传该字段会返回 400。"
        ),
    )


class MemoryUpdate(BaseModel):
    text: Optional[str] = Field(None, description="New content to update the memory with.")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Metadata to update the memory.")
    expiration_date: Optional[str] = Field(None, description="Expiration date in YYYY-MM-DD format, or null to clear.")
    categories: Optional[List[str]] = Field(
        None,
        description=(
            "Replace the memory's category tags with this list (trimmed, de-duplicated). "
            "Pass [] to clear all tags. Omit the field to leave tags untouched."
        ),
    )


class MemoryReviewRequest(BaseModel):
    action: str = Field(..., description="审核动作：'approve'（通过）或 'reject'（驳回）。")
    note: Optional[str] = Field(
        None,
        max_length=500,
        description="可选审核备注；驳回时作为驳回理由保存在记忆 metadata 里。",
    )


# 手工打标的上限：分类目录是 18 个，给足余量但挡住误传的巨型数组。
MAX_MANUAL_CATEGORIES = 20


def _normalize_manual_categories(value: Optional[List[str]]) -> List[str]:
    """Clean a caller-supplied tag list: trim, drop blanks, de-duplicate, cap the count.

    Fail loudly on wrong shapes so the REST layer can answer 400 instead of writing junk
    into the payload (tags are queried by ``filters={"categories": {"contains": ...}}``,
    so stray values would silently break filtering).
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("categories must be a list of category names")
    cleaned: List[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("each category name must be a string")
        name = item.strip()
        if not name or name in cleaned:
            continue
        cleaned.append(name)
        if len(cleaned) > MAX_MANUAL_CATEGORIES:
            raise ValueError(f"too many categories (max {MAX_MANUAL_CATEGORIES})")
    return cleaned


class SearchRequest(BaseModel):
    query: str = Field(..., description="Search query.")
    user_id: Optional[str] = Field(None, description="Deprecated: pass inside `filters` instead.", deprecated=True)
    run_id: Optional[str] = Field(None, description="Deprecated: pass inside `filters` instead.", deprecated=True)
    agent_id: Optional[str] = Field(None, description="Deprecated: pass inside `filters` instead.", deprecated=True)
    filters: Optional[Dict[str, Any]] = None
    top_k: Optional[int] = Field(None, description="Maximum number of results to return.")
    threshold: Optional[float] = Field(None, description="Minimum similarity score for results.")
    explain: Optional[bool] = Field(None, description="Include score details for each search result.")
    rerank: Optional[bool] = Field(
        None,
        description="Rescore results with the configured reranker and return them reordered.",
    )
    show_expired: Optional[bool] = Field(None, description="Include expired memories.")


class GenerateInstructionsRequest(BaseModel):
    use_case: str = Field(..., description="Description of what the user will use Mem0 for.")


def _client_error(exc: Exception) -> HTTPException:
    """Map core validation / not-found errors to 4xx so clients can tell a bad
    request from an upstream outage. 'not found' is a 404, everything else a 400."""
    detail = str(exc)
    status_code = 404 if isinstance(exc, ValueError) and "not found" in detail.lower() else 400
    return HTTPException(status_code=status_code, detail=detail)


def _redact_config(value: Any, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {item_key: _redact_config(item_value, item_key) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [_redact_config(item_value, key) for item_value in value]
    if key is not None and key.lower() in SENSITIVE_CONFIG_KEYS:
        return "[redacted]" if value else value
    return value


def _validate_bundled_providers(config: Dict[str, Any]) -> None:
    llm = config.get("llm")
    if isinstance(llm, dict) and (provider := llm.get("provider")) and provider not in BUNDLED_LLM_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"LLM provider '{provider}' is not bundled in this image. "
                f"Bundled providers: {', '.join(BUNDLED_LLM_PROVIDERS)}. "
                "To use another provider, install its Python package, rebuild the container, "
                "and extend BUNDLED_LLM_PROVIDERS in server/main.py."
            ),
        )

    embedder = config.get("embedder")
    if (
        isinstance(embedder, dict)
        and (provider := embedder.get("provider"))
        and provider not in BUNDLED_EMBEDDER_PROVIDERS
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Embedder provider '{provider}' is not bundled in this image. "
                f"Bundled providers: {', '.join(BUNDLED_EMBEDDER_PROVIDERS)}. "
                "To use another provider, install its Python package, rebuild the container, "
                "and extend BUNDLED_EMBEDDER_PROVIDERS in server/main.py."
            ),
        )


def _should_log_request(request: Request) -> bool:
    if request.method == "OPTIONS":
        return False
    path = request.url.path
    if path in SKIPPED_REQUEST_LOG_PATHS:
        return False
    return not path.startswith(SKIPPED_REQUEST_LOG_PREFIXES)


def _persist_request_log(method: str, path: str, status_code: int, latency_ms: float, auth_type: str) -> None:
    session = SessionLocal()

    try:
        session.add(
            RequestLog(
                method=method,
                path=path,
                status_code=status_code,
                latency_ms=latency_ms,
                auth_type=auth_type,
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        logging.exception("Failed to persist request log")
    finally:
        session.close()


def _operation_for_path(path: str, method: str) -> str:
    """把请求映射成用量统计里的操作维度。"""
    if path.startswith("/memories"):
        return {"POST": "add", "PUT": "update", "DELETE": "delete"}.get(method, "read")
    if path.startswith("/search"):
        return "search"
    return "other"


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request.state.auth_type = getattr(request.state, "auth_type", "none")
    rid = new_request_id()
    token = request_id_var.set(rid)
    reset_usage_context()
    set_usage_context(operation=_operation_for_path(request.url.path, request.method), request_id=rid)
    start = time.perf_counter()
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = rid
        return response
    except Exception:
        status_code = 500
        raise
    finally:
        reset_usage_context()
        request_id_var.reset(token)
        if _should_log_request(request):
            asyncio.get_running_loop().run_in_executor(
                None,
                _persist_request_log,
                request.method,
                request.url.path,
                status_code,
                round((time.perf_counter() - start) * 1000, 2),
                getattr(request.state, "auth_type", "none"),
            )


@app.get("/configure", summary="Get current Mem0 configuration")
def get_config(_auth=Depends(verify_auth)):
    return _redact_config(get_current_config())


class DecayConfig(BaseModel):
    enabled: bool = Field(..., description="Turn search-time recency bias on or off.")


@app.get("/decay", summary="Get search-time decay (recency bias) state")
def get_decay(_auth=Depends(verify_auth)):
    """Self-hosted parity for the Platform's Memory Decay feature.

    Decay is a soft ranking bias: it reorders search results by recency without
    ever deleting anything. Stored in the settings table and re-applied at startup.
    """
    return {"enabled": get_decay_enabled()}


@app.post("/decay", summary="Enable or disable search-time decay")
def set_decay(body: DecayConfig, _auth=Depends(require_admin)):
    """Takes effect immediately — the mem0 library reads MEM0_DECAY on every search."""
    return {"enabled": set_decay_enabled(bool(body.enabled))}


class DebugSourceMessagesConfig(BaseModel):
    enabled: bool = Field(..., description="Turn the raw-message debug snapshot on or off.")


@app.get("/debug/source-messages", summary="Get the raw-message debug snapshot state")
def get_debug_source_messages(_auth=Depends(verify_auth)):
    """原始消息调试快照是否开启（默认关闭）。

    开启后，新写入的记忆会把本轮请求的原始 messages 快照随每条抽取出的记忆一起写进
    metadata；只对自动抽取（infer 不为 false）生效。仅供调试排查，会增大 payload。
    """
    return {"enabled": get_debug_source_messages_enabled()}


@app.post("/debug/source-messages", summary="Enable or disable the raw-message debug snapshot")
def set_debug_source_messages(body: DebugSourceMessagesConfig, _auth=Depends(require_admin)):
    """打开或关闭原始消息调试快照（管理员）。

    默认关闭；开启后新写入的记忆会带上原始 messages 快照，只对自动抽取（infer 不为
    false）生效。仅供调试排查，会增大 payload。
    """
    return {"enabled": set_debug_source_messages_enabled(bool(body.enabled))}


class DebugLlmCallsConfig(BaseModel):
    enabled: bool = Field(..., description="Turn the LLM-call debug capture on or off.")


def _debug_llm_call_payload(row: DebugLlmCall) -> Dict[str, Any]:
    """把一条 DebugLlmCall 转成调试端点返回的形状。"""
    try:
        messages = json.loads(row.messages_json or "")
    except (TypeError, ValueError):
        messages = row.messages_json or ""
    created_at = row.created_at
    if isinstance(created_at, datetime):
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        created_at = created_at.astimezone(timezone.utc).isoformat()
    return {
        "id": str(row.id),
        "created_at": created_at,
        "request_id": row.request_id,
        "user_id": row.user_id,
        "operation": row.operation,
        "model_name": row.model_name,
        "message_count": row.message_count,
        "prompt_chars": row.prompt_chars,
        "response_chars": row.response_chars,
        "truncated": row.truncated,
        "messages": messages,
        "response": row.raw_response,
    }


@app.get("/debug/llm-calls", summary="Inspect captured LLM calls")
def list_debug_llm_calls(
    request: Request,
    request_id: Optional[str] = None,
    operation: Optional[str] = None,
    limit: int = Query(20, ge=1, le=200),
    _auth=Depends(verify_auth),
):
    """查看 LLM 抽取调用记录（调试用，默认关闭）。

    同一个端点既返回开关状态又返回最近的记录，可按 request_id / operation 过滤。
    非管理员只能看到自己 scope 的调用记录，避免读到他人的对话原文。
    数据库不可用时返回空列表和简短的 error，不让调试功能影响主业务。
    """
    enabled = get_debug_llm_calls_enabled()
    scope = enforce_memory_scope(request, _auth)
    try:
        stmt = select(DebugLlmCall)
        if scope is not None:
            # 非管理员只能看到自己 scope 的调用记录，避免读到他人的对话原文。
            stmt = stmt.where(DebugLlmCall.user_id == scope)
        if request_id is not None:
            stmt = stmt.where(DebugLlmCall.request_id == request_id)
        if operation is not None:
            stmt = stmt.where(DebugLlmCall.operation == operation)
        stmt = stmt.order_by(DebugLlmCall.created_at.desc()).limit(limit)
        with SessionLocal() as session:
            rows = session.scalars(stmt).all()
        results = [_debug_llm_call_payload(row) for row in rows]
        return {"enabled": enabled, "count": len(results), "results": results}
    except Exception:
        logging.warning("debug llm-calls query failed", exc_info=True)
        return {"enabled": enabled, "count": 0, "results": [], "error": "query failed"}


DEBUG_EXPORT_NOTES = (
    "debug_source 是写入这条记忆时收到的原始对话；llm_calls 是同一 request_id 的模型调用往返；"
    "memory 是 LLM 抽取后的结果。比对 memory 与 debug_source.messages，可判断抽取是否遗漏、改写或臆造。"
    "没有 debug_source 的记忆说明写入时未开启该调试开关。"
)


def _debug_export_messages(messages_json: Any) -> Any:
    """把 DebugLlmCall.messages_json 解析成数组；失败时退回原始字符串。"""
    try:
        return json.loads(messages_json or "")
    except (TypeError, ValueError):
        return messages_json or ""


def _debug_iso_utc(value: Any) -> Any:
    """把数据库里的时间统一成 UTC ISO 字符串（SQLite 读回来可能是 naive）。"""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return value


@app.get("/debug/export", summary="Export memories with debug snapshots as one JSON")
def export_debug_bundle(
    request: Request,
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    run_id: Optional[str] = None,
    top_k: int = Query(ALL_MEMORIES_LIMIT, ge=1, le=ALL_MEMORIES_LIMIT),
    include_llm_calls: bool = Query(True),
    _auth=Depends(verify_auth),
):
    """把记忆、原始消息快照与同一 request_id 的 LLM 调用导出成一个 JSON（调试用）。

    非管理员只能导出自己 scope 的记忆与该 scope 下的调用记录；管理员不受限制。
    与 /debug/llm-calls 的降级不同，导出失败会明确报错，避免返回半截数据。
    """
    scope = enforce_memory_scope(request, _auth)
    if scope is not None:
        if user_id is not None and user_id != scope:
            raise HTTPException(status_code=403, detail="You can only access memories in your own scope.")
        user_id = scope

    filters = {"user_id": user_id, "agent_id": agent_id, "run_id": run_id}
    active_filters = {key: value for key, value in filters.items() if value}

    try:
        if active_filters:
            response = get_memory_instance().get_all(
                filters=active_filters, top_k=top_k, show_expired=True
            )
            results = response.get("results") if isinstance(response, dict) else None
            items = results if isinstance(results, list) else []
        else:
            items = _list_all_memories(limit=top_k, include_source=True)["results"]

        memories: List[Dict[str, Any]] = []
        memory_request_ids: List[Optional[str]] = []
        request_ids = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            metadata = item.get("metadata")
            if not isinstance(metadata, dict):
                metadata = {}
            debug_source = metadata.get(DEBUG_SOURCE_KEY)
            if not isinstance(debug_source, dict):
                debug_source = None
            request_id = debug_source.get("request_id") if debug_source else None
            if not isinstance(request_id, str):
                request_id = None
            if request_id is not None:
                request_ids.add(request_id)
            memory_request_ids.append(request_id)
            memories.append(
                {
                    "id": item.get("id"),
                    "memory": item.get("memory"),
                    "user_id": item.get("user_id"),
                    "agent_id": item.get("agent_id"),
                    "run_id": item.get("run_id"),
                    "categories": item.get("categories") or [],
                    "hash": item.get("hash"),
                    "created_at": item.get("created_at"),
                    "updated_at": item.get("updated_at"),
                    "expiration_date": item.get("expiration_date"),
                    "debug_source": debug_source,
                    "llm_calls": [],
                    "metadata": {
                        key: value for key, value in metadata.items() if key != DEBUG_SOURCE_KEY
                    },
                }
            )

        calls_by_request: Dict[str, List[Dict[str, Any]]] = {}
        if include_llm_calls and request_ids:
            stmt = select(DebugLlmCall).where(DebugLlmCall.request_id.in_(sorted(request_ids)))
            if scope is not None:
                # 与 list_debug_llm_calls 同一原则：非管理员不能读到他人的调用记录。
                stmt = stmt.where(DebugLlmCall.user_id == scope)
            stmt = stmt.order_by(DebugLlmCall.created_at.asc())
            with SessionLocal() as session:
                rows = session.scalars(stmt).all()
            for row in rows:
                calls_by_request.setdefault(row.request_id, []).append(
                    {
                        "request_id": row.request_id,
                        "created_at": _debug_iso_utc(row.created_at),
                        "operation": row.operation,
                        "model_name": row.model_name,
                        "message_count": row.message_count,
                        "truncated": row.truncated,
                        "messages": _debug_export_messages(row.messages_json),
                        "response": row.raw_response,
                    }
                )

        llm_call_count = 0
        for memory, request_id in zip(memories, memory_request_ids):
            calls = calls_by_request.get(request_id, []) if include_llm_calls and request_id else []
            memory["llm_calls"] = calls
            llm_call_count += len(calls)

        bundle = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "source": "mem0-console",
            "notes": DEBUG_EXPORT_NOTES,
            "filters": {"user_id": user_id, "agent_id": agent_id, "run_id": run_id},
            "counts": {
                "memories": len(memories),
                "memories_with_snapshot": sum(1 for item in memories if item["debug_source"] is not None),
                "llm_calls": llm_call_count,
            },
            "memories": memories,
        }
        return JSONResponse(content=bundle)
    except HTTPException:
        raise
    except Exception:
        logging.exception("debug export failed")
        raise upstream_error()


DEBUG_TRACE_NOTES = (
    "source_messages 是这次写入收到的原始对话；llm_calls 是同一 request_id 发生的全部模型调用"
    "（自动抽取时通常是「抽取」+「分类」两次）；memories 是最终落库的记忆。"
    "对照三者可以看出哪句话被抽成了哪条记忆、有没有遗漏或臆造。"
)


def _collect_trace_memories(candidates: Any, request_id: str) -> Dict[str, Any]:
    """Pick the memories carrying ``request_id`` and build the trace response entries.

    Shared by the LLM-call path and the snapshot-only fallback so both return an
    identical ``memories`` shape. ``user_id`` is taken from the first matching memory
    and may be ``None``.
    """
    memories: List[Dict[str, Any]] = []
    source_messages: Optional[List[Dict[str, Any]]] = None
    captured_at: Optional[str] = None
    user_id: Optional[str] = None
    source_found = False

    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata")
        if not isinstance(metadata, dict):
            continue
        debug_source = metadata.get(DEBUG_SOURCE_KEY)
        if not isinstance(debug_source, dict):
            continue
        if debug_source.get("request_id") != request_id:
            continue

        if not memories:
            user_id = item.get("user_id")

        memory_id = item.get("id")
        event = None
        if memory_id is not None:
            try:
                history = get_memory_instance().history(memory_id=memory_id)
                if isinstance(history, list) and history:
                    last = history[-1]
                    if isinstance(last, dict):
                        event = last.get("event")
            except Exception:
                event = None

        memories.append(
            {
                "id": memory_id,
                "memory": item.get("memory"),
                "categories": item.get("categories") or [],
                "hash": item.get("hash"),
                "created_at": item.get("created_at"),
                "updated_at": item.get("updated_at"),
                "event": event,
            }
        )
        if not source_found:
            messages = debug_source.get("messages")
            source_messages = messages if isinstance(messages, list) else None
            captured_at = debug_source.get("captured_at")
            source_found = True

    return {
        "memories": memories,
        "source_messages": source_messages,
        "captured_at": captured_at,
        "user_id": user_id,
    }


@app.get("/debug/trace", summary="Trace one write: source messages → LLM calls → stored memories")
def trace_debug_write(
    request: Request,
    request_id: str = Query(..., min_length=1),
    _auth=Depends(verify_auth),
):
    """按 request_id 追踪一次写入：原始对话 → LLM 调用 → 最终落库的记忆（调试用）。

    非管理员只能看到自己 scope 的调用记录，避免读到他人的对话原文。LLM 调用记录缺失时会
    退回按记忆快照反查（仅快照开关也生效），管理员为此会扫描最近 ``ALL_MEMORIES_LIMIT`` 条记忆。
    查不到记录时统一返回 ``found: false``，不区分“不存在”和“无权限”，避免泄露 request_id
    是否存在。
    """
    scope = enforce_memory_scope(request, _auth)
    try:
        stmt = select(DebugLlmCall).where(DebugLlmCall.request_id == request_id)
        if scope is not None:
            stmt = stmt.where(DebugLlmCall.user_id == scope)
        stmt = stmt.order_by(DebugLlmCall.created_at.asc())
        with SessionLocal() as session:
            rows = session.scalars(stmt).all()

        if not rows:
            if scope is not None:
                response = get_memory_instance().get_all(
                    filters={"user_id": scope},
                    top_k=ALL_MEMORIES_LIMIT,
                    show_expired=True,
                )
                candidates = response.get("results") if isinstance(response, dict) else None
            else:
                candidates = _list_all_memories(
                    limit=ALL_MEMORIES_LIMIT, include_source=True
                )["results"]

            collected = _collect_trace_memories(candidates, request_id)
            if collected["memories"]:
                return JSONResponse(
                    content={
                        "request_id": request_id,
                        "found": True,
                        "user_id": collected["user_id"],
                        "captured_at": collected["captured_at"],
                        "source_messages": collected["source_messages"],
                        "counts": {
                            "llm_calls": 0,
                            "memories": len(collected["memories"]),
                        },
                        "llm_calls": [],
                        "memories": collected["memories"],
                        "notes": DEBUG_TRACE_NOTES,
                    }
                )

            return JSONResponse(
                content={
                    "request_id": request_id,
                    "found": False,
                    "user_id": None,
                    "captured_at": None,
                    "source_messages": None,
                    "counts": {"llm_calls": 0, "memories": 0},
                    "llm_calls": [],
                    "memories": [],
                    "notes": DEBUG_TRACE_NOTES,
                }
            )

        user_id = next((row.user_id for row in rows if row.user_id is not None), None)
        collected = {
            "memories": [],
            "source_messages": None,
            "captured_at": None,
            "user_id": None,
        }

        if user_id is not None:
            response = get_memory_instance().get_all(
                filters={"user_id": user_id},
                top_k=ALL_MEMORIES_LIMIT,
                show_expired=True,
            )
            results = response.get("results") if isinstance(response, dict) else None
            collected = _collect_trace_memories(results, request_id)

        memories = collected["memories"]
        source_messages = collected["source_messages"]
        captured_at = collected["captured_at"]

        llm_calls = [
            {
                "created_at": _debug_iso_utc(row.created_at),
                "operation": row.operation,
                "model_name": row.model_name,
                "message_count": row.message_count,
                "prompt_chars": row.prompt_chars,
                "response_chars": row.response_chars,
                "truncated": row.truncated,
                "messages": _debug_export_messages(row.messages_json),
                "response": row.raw_response,
            }
            for row in rows
        ]

        bundle = {
            "request_id": request_id,
            "found": True,
            "user_id": user_id,
            "captured_at": captured_at,
            "source_messages": source_messages,
            "counts": {"llm_calls": len(llm_calls), "memories": len(memories)},
            "llm_calls": llm_calls,
            "memories": memories,
            "notes": DEBUG_TRACE_NOTES,
        }
        return JSONResponse(content=bundle)
    except HTTPException:
        raise
    except Exception:
        logging.exception("debug trace failed")
        raise upstream_error()


WRITES_NOTES = (
    "输入消息来自写入时的快照或该次调用的 prompt，输出记忆是这次写入最终落库的结果；"
    "只开其中一个调试开关也能列出写入，两者都有时 source 为 both。"
)


class DebugWritesExportConfig(BaseModel):
    request_ids: List[str] = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Request IDs of the writes to export (at most 200).",
    )
    include_llm_calls: bool = Field(
        True, description="Include the full LLM-call records of each write."
    )


def _debug_trace_call(row: DebugLlmCall) -> Dict[str, Any]:
    """Build one LLM-call entry, matching the shape /debug/trace returns."""
    return {
        "created_at": _debug_iso_utc(row.created_at),
        "operation": row.operation,
        "model_name": row.model_name,
        "message_count": row.message_count,
        "prompt_chars": row.prompt_chars,
        "response_chars": row.response_chars,
        "truncated": row.truncated,
        "messages": _debug_export_messages(row.messages_json),
        "response": row.raw_response,
    }


def _debug_write_memories_entry(item: Dict[str, Any]) -> Dict[str, Any]:
    """Build one output-memory entry, matching the shape /debug/trace returns."""
    memory_id = item.get("id")
    event = None
    if memory_id is not None:
        try:
            history = get_memory_instance().history(memory_id=memory_id)
            if isinstance(history, list) and history:
                last = history[-1]
                if isinstance(last, dict):
                    event = last.get("event")
        except Exception:
            event = None
    return {
        "id": memory_id,
        "memory": item.get("memory"),
        "categories": item.get("categories") or [],
        "hash": item.get("hash"),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "event": event,
    }


def _debug_write_memories(
    scope: Optional[str], user_id: Optional[str]
) -> List[Dict[str, Any]]:
    """Load the memory candidates a caller may see for the write listing."""
    if scope is not None or user_id is not None:
        target = scope if scope is not None else user_id
        response = get_memory_instance().get_all(
            filters={"user_id": target},
            top_k=ALL_MEMORIES_LIMIT,
            show_expired=True,
        )
        results = response.get("results") if isinstance(response, dict) else None
        return results if isinstance(results, list) else []
    return _list_all_memories(limit=ALL_MEMORIES_LIMIT, include_source=True)["results"]


def _debug_write_call_window(limit: int) -> int:
    # 聚合只需要近期的调用；限制扫描窗口，避免全表按 request_id 分组拖垮数据库。
    return min(2000, max(limit * 10, 200))


def _build_debug_writes(
    memories: Any, call_rows: Any
) -> Dict[str, Dict[str, Any]]:
    """Merge snapshots and LLM calls into writes keyed by ``request_id``.

    Shared by ``GET /debug/writes`` and ``POST /debug/writes/export`` so both endpoints
    agree on ``source``, input messages, ``captured_at`` and the output memories.
    Returns the write map plus the call rows grouped by ``request_id`` (ascending).
    """
    writes: Dict[str, Dict[str, Any]] = {}

    for item in memories if isinstance(memories, list) else []:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata")
        if not isinstance(metadata, dict):
            continue
        snapshot = metadata.get(DEBUG_SOURCE_KEY)
        if not isinstance(snapshot, dict):
            continue
        request_id = snapshot.get("request_id")
        if not isinstance(request_id, str):
            continue
        write = writes.get(request_id)
        if write is None:
            messages = snapshot.get("messages")
            write = {
                "request_id": request_id,
                "user_id": item.get("user_id"),
                "captured_at": snapshot.get("captured_at"),
                "source": "snapshot",
                "input_messages": messages if isinstance(messages, list) else [],
                "input_truncated": bool(snapshot.get("truncated")),
                "memories": [],
            }
            writes[request_id] = write
        if snapshot.get("truncated"):
            write["input_truncated"] = True
        write["memories"].append(_debug_write_memories_entry(item))

    calls_by_request: Dict[str, List[DebugLlmCall]] = {}
    for row in call_rows if isinstance(call_rows, list) else []:
        if isinstance(row.request_id, str):
            calls_by_request.setdefault(row.request_id, []).append(row)

    for request_id, rows in calls_by_request.items():
        rows.sort(key=lambda row: _debug_iso_utc(row.created_at) or "")
        write = writes.get(request_id)
        if write is None:
            earliest = rows[0]
            messages = _debug_export_messages(earliest.messages_json)
            write = {
                "request_id": request_id,
                "user_id": earliest.user_id,
                "captured_at": _debug_iso_utc(earliest.created_at),
                "source": "llm_call",
                "input_messages": messages if isinstance(messages, list) else [],
                "input_truncated": any(bool(row.truncated) for row in rows),
                "memories": [],
            }
            writes[request_id] = write
        else:
            write["source"] = "both"
            if any(bool(row.truncated) for row in rows):
                write["input_truncated"] = True

    return {"writes": writes, "calls_by_request": calls_by_request}


def _debug_write_payload(
    write: Dict[str, Any],
    calls: List[DebugLlmCall],
    *,
    export: bool = False,
    include_llm_calls: bool = False,
) -> Dict[str, Any]:
    """Serialize one write; the export shape always carries ``llm_calls``."""
    payload = {
        "request_id": write["request_id"],
        "user_id": write["user_id"],
        "captured_at": write["captured_at"],
        "source": write["source"],
        "message_count": len(write["input_messages"]),
        "input_truncated": write["input_truncated"],
        "input_messages": write["input_messages"],
        "llm_call_count": len(calls),
        "memories": write["memories"],
    }
    if export:
        payload["llm_calls"] = (
            [_debug_trace_call(row) for row in calls] if include_llm_calls else []
        )
    return payload


def _sort_debug_writes(writes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort writes by ``captured_at`` descending, with ``None`` last."""
    dated = [write for write in writes if write.get("captured_at") is not None]
    undated = [write for write in writes if write.get("captured_at") is None]
    dated.sort(key=lambda write: write["captured_at"], reverse=True)
    return dated + undated


@app.get("/debug/writes", summary="List writes as input messages → output memories")
def list_debug_writes(
    request: Request,
    user_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    _auth=Depends(verify_auth),
):
    """把每次写入聚合成「输入消息 → 输出记忆」的对照列表（调试用）。

    数据来自记忆 metadata 的 debug_source 快照与 debug_llm_calls 调用记录；只有其一
    也能列出，两者都有时 source 为 both。非管理员只能看到自己 scope 的写入。
    """
    scope = enforce_memory_scope(request, _auth)
    if scope is not None:
        if user_id is not None and user_id != scope:
            raise HTTPException(
                status_code=403,
                detail="You can only access memories in your own scope.",
            )
        user_id = scope

    try:
        memories = _debug_write_memories(scope, user_id)

        stmt = select(DebugLlmCall)
        if scope is not None:
            stmt = stmt.where(DebugLlmCall.user_id == scope)
        elif user_id is not None:
            stmt = stmt.where(DebugLlmCall.user_id == user_id)
        stmt = stmt.order_by(DebugLlmCall.created_at.desc()).limit(
            _debug_write_call_window(limit)
        )
        with SessionLocal() as session:
            call_rows = session.scalars(stmt).all()

        grouped = _build_debug_writes(memories, call_rows)
        ordered = _sort_debug_writes(list(grouped["writes"].values()))[:limit]
        writes = [
            _debug_write_payload(
                write, grouped["calls_by_request"].get(write["request_id"], [])
            )
            for write in ordered
        ]

        return JSONResponse(
            content={
                "enabled": {
                    "source_messages": get_debug_source_messages_enabled(),
                    "llm_calls": get_debug_llm_calls_enabled(),
                },
                "filters": {"user_id": user_id, "limit": limit},
                "counts": {"writes": len(writes)},
                "writes": writes,
                "notes": WRITES_NOTES,
            }
        )
    except HTTPException:
        raise
    except Exception:
        logging.exception("debug writes failed")
        raise upstream_error()


@app.post("/debug/writes/export", summary="Export selected writes as one JSON")
def export_debug_writes(
    body: DebugWritesExportConfig,
    request: Request,
    _auth=Depends(verify_auth),
):
    """把勾选的写入导出成一个 JSON，附带每条写入的完整 LLM 调用记录（调试用）。

    非管理员只在结果里出现自己 scope 的内容；越权的 request_id 直接忽略，不报错、
    不泄露其是否存在。导出失败会明确报错，不返回半截数据。
    """
    scope = enforce_memory_scope(request, _auth)
    request_ids = list(dict.fromkeys(body.request_ids))

    try:
        memories = _debug_write_memories(scope, None)

        stmt = select(DebugLlmCall).where(DebugLlmCall.request_id.in_(request_ids))
        if scope is not None:
            # 与 list_debug_llm_calls 同一原则：非管理员不能读到他人的调用记录。
            stmt = stmt.where(DebugLlmCall.user_id == scope)
        stmt = stmt.order_by(DebugLlmCall.created_at.asc())
        with SessionLocal() as session:
            call_rows = session.scalars(stmt).all()

        grouped = _build_debug_writes(memories, call_rows)
        writes: List[Dict[str, Any]] = []
        memory_count = 0
        llm_call_count = 0
        for request_id in request_ids:
            write = grouped["writes"].get(request_id)
            if write is None:
                continue
            calls = grouped["calls_by_request"].get(request_id, [])
            payload = _debug_write_payload(
                write,
                calls,
                export=True,
                include_llm_calls=body.include_llm_calls,
            )
            writes.append(payload)
            memory_count += len(payload["memories"])
            llm_call_count += len(payload.get("llm_calls", []))

        return JSONResponse(
            content={
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "source": "mem0-console",
                "notes": WRITES_NOTES,
                "filters": {"request_ids": request_ids},
                "counts": {
                    "writes": len(writes),
                    "memories": memory_count,
                    "llm_calls": llm_call_count,
                },
                "writes": writes,
            }
        )
    except HTTPException:
        raise
    except Exception:
        logging.exception("debug writes export failed")
        raise upstream_error()


@app.post("/debug/llm-calls", summary="Enable or disable the LLM-call debug capture")
def set_debug_llm_calls(body: DebugLlmCallsConfig, _auth=Depends(require_admin)):
    """打开或关闭 LLM 调用调试记录（管理员）。

    默认关闭；开启后每次 LLM chat 调用会把 prompt 与原始返回写进独立的调试表，
    仅用于排查「记忆抽取为什么不对」，可能包含敏感内容。
    """
    return {"enabled": set_debug_llm_calls_enabled(bool(body.enabled))}


@app.delete("/debug/llm-calls", summary="Clear captured LLM calls")
def clear_debug_llm_calls(_auth=Depends(require_admin)):
    """清空调试用的 LLM 调用记录（管理员）。"""
    try:
        with SessionLocal() as session:
            result = session.execute(delete(DebugLlmCall))
            session.commit()
        return {"deleted": result.rowcount}
    except Exception:
        raise upstream_error()


class DefaultExpiryConfig(BaseModel):
    days: Optional[int] = Field(
        None,
        ge=1,
        le=3650,
        description="New memories expire this many days after creation. null/omit = never expire.",
    )


def _apply_default_expiry(params: Dict[str, Any]) -> None:
    """Stamp the configured default expiry onto a create call that omitted one.

    A per-call ``expiration_date`` always wins; a default of "never" (or none at
    all) leaves the memory without an expiry date, exactly like before this feature.
    """
    if params.get("expiration_date"):
        return
    days = get_default_expiry_days()
    if not days:
        return
    params["expiration_date"] = (date.today() + timedelta(days=days)).isoformat()


@app.get("/expiry-default", summary="Get the default memory expiry")
def get_expiry_default(_auth=Depends(verify_auth)):
    """The default time-to-live applied to new memories, in days (null = never)."""
    return {"days": get_default_expiry_days()}


@app.post("/expiry-default", summary="Set the default memory expiry")
def set_expiry_default(body: DefaultExpiryConfig, _auth=Depends(require_admin)):
    """Stored in the settings table and applied to every later create call.

    Pass ``days: null`` to clear the default so new memories never expire. ``days`` must
    be 1-3650; ``0`` is rejected with 422 rather than treated as "never expire".
    """
    return {"days": set_default_expiry_days(body.days)}


class CategoryCatalog(BaseModel):
    custom_categories: Optional[List[Dict[str, Any]]] = Field(
        None,
        description=(
            "Full replacement for the project catalog. Entries are "
            "[{\"name\": ..., \"description\": ...}] (or {\"name\": \"description\"} / bare names); "
            "an extra \"enabled\": false keeps the entry in the catalog but excludes it from classification."
        ),
    )
    custom_category_rules: Optional[List[str]] = Field(
        None, description="Ordered disambiguation rules injected into the categorization prompt."
    )


def _enabled_entries(catalog: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Catalog entries the classifier may use (``enabled: false`` ones are UI-only)."""
    return [entry for entry in catalog if not (isinstance(entry, dict) and entry.get("enabled") is False)]


def _catalog_payload(catalog: List[Any], rules: List[str]) -> Dict[str, Any]:
    names = [entry.get("name") for entry in catalog if isinstance(entry, dict) and entry.get("name")]
    disabled = [entry.get("name") for entry in catalog if isinstance(entry, dict) and entry.get("enabled") is False]
    return {
        "custom_categories": catalog,
        "custom_category_rules": rules,
        "names": names,
        "disabled": [name for name in disabled if name],
        "enabled_count": len([name for name in names if name not in disabled]),
    }


@app.get("/categories", summary="Get the active category catalog")
def get_categories(_auth=Depends(verify_auth)):
    """Self-hosted parity for the Platform's Custom Categories feature.

    Returns the catalog every `add` is categorized with (project level). A per-call
    `custom_categories` on POST /memories replaces it for that call only.
    """
    config = get_current_config()
    catalog = config.get("custom_categories") or []
    return _catalog_payload(catalog, config.get("custom_category_rules") or [])


@app.post("/categories", summary="Replace the project category catalog")
def set_categories(body: CategoryCatalog, _auth=Depends(require_admin)):
    """Replace the project catalog (Platform `project.update(custom_categories=...)` parity).

    Persisted to the settings table, so it survives restarts. Changing the catalog does not
    re-tag memories that already exist — tags are applied at ingestion time only.
    """
    from mem0.memory.categorization import normalize_catalog

    updates: Dict[str, Any] = {}
    if "custom_categories" in body.model_fields_set:
        try:
            normalized = normalize_catalog(body.custom_categories or [])
        except ValueError as e:
            raise _client_error(e)
        if body.custom_categories and not normalized:
            raise HTTPException(status_code=400, detail="No usable categories in the provided catalog.")
        # normalize_catalog drops everything but (name, description); carry the UI-only
        # "enabled" flag across so switching a category off survives the round trip.
        disabled = {
            str(entry["name"]).replace("\u3000", " ").strip()
            for entry in (body.custom_categories or [])
            if isinstance(entry, dict) and entry.get("name") and entry.get("enabled") is False
        }
        updates["custom_categories"] = [
            {"name": name, "description": description, **({"enabled": False} if name in disabled else {})}
            for name, description in normalized
        ]
    if "custom_category_rules" in body.model_fields_set:
        updates["custom_category_rules"] = [
            str(rule).strip() for rule in (body.custom_category_rules or []) if str(rule).strip()
        ]
    if not updates:
        raise HTTPException(
            status_code=400, detail="Provide custom_categories and/or custom_category_rules."
        )

    updated = update_config(updates)
    catalog = updated.get("custom_categories") or []
    return _catalog_payload(catalog, updated.get("custom_category_rules") or [])


class CategoryTestRequest(BaseModel):
    text: str = Field(description="A sample memory text to classify.")
    custom_categories: Optional[List[Dict[str, Any]]] = Field(
        None, description="Optional catalog override — test a draft catalog before saving it."
    )
    custom_category_rules: Optional[List[str]] = Field(
        None, description="Optional rules override, paired with custom_categories."
    )


@app.post("/categories/test", summary="Dry-run the classifier on a sample text")
def test_category(req: CategoryTestRequest, _auth=Depends(require_admin)):
    """Classify a sample WITHOUT writing anything: ranked candidates + reasons.

    Powers the dashboard's category tester. Uses the project catalog unless the request
    carries an override, so a draft catalog can be validated before it is saved.
    """
    from mem0.memory.categorization import explain_categorization

    config = get_current_config()
    catalog = req.custom_categories if req.custom_categories is not None else config.get("custom_categories")
    rules = (
        req.custom_category_rules
        if req.custom_category_rules is not None
        else config.get("custom_category_rules")
    )
    catalog = _enabled_entries(catalog or [])
    result = explain_categorization(get_memory_instance().llm, req.text, catalog, rules)
    result["catalog_size"] = len(catalog)
    return result


@app.get("/configure/providers", summary="List bundled LLM and embedder providers")
def list_bundled_providers(_auth=Depends(verify_auth)):
    return {"llm": list(BUNDLED_LLM_PROVIDERS), "embedder": list(BUNDLED_EMBEDDER_PROVIDERS)}


@app.post("/configure", summary="Configure Mem0")
def set_config(config: Dict[str, Any], _auth=Depends(require_admin)):
    """Set memory configuration. Requires admin role.

    A config that mem0 rejects (unknown provider/model) is a client error: update_config
    applies changes atomically, so a rejected config leaves the running state untouched.
    """
    _validate_bundled_providers(config)
    try:
        update_config(config)
    except ValueError as exc:  # pydantic.ValidationError subclasses ValueError
        raise _client_error(exc)
    except Exception as exc:
        logging.exception("Failed to apply configuration: %s", exc)
        raise upstream_error()
    return {"message": "Configuration set successfully"}


TEST_TARGETS = ("llm", "embedder", "reranker")


class ConfigureTestRequest(BaseModel):
    target: str = Field(..., description="Which model to test: llm | embedder | reranker.")
    config: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Optional 'llm'/'embedder'/'reranker' section to test instead of the live one "
            "({provider, config}). Missing fields fall back to the effective config, so a "
            "half-filled form (e.g. only a new API key) can be tested before saving."
        ),
    )


def _merge_section(base: Any, override: Any) -> Dict[str, Any]:
    """Deep-merge a partial section over the effective one (never drops untouched fields)."""
    merged = dict(base) if isinstance(base, dict) else {}
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_section(merged[key], value)
        else:
            merged[key] = value
    return merged


def _shorten(value: Any, limit: int = 120) -> str:
    text = "" if value is None else str(value).strip().replace("\n", " ")
    return text[:limit] + ("…" if len(text) > limit else "")


def _run_model_probe(target: str, provider: str, config: Dict[str, Any]) -> str:
    """Make one real call to the given model and describe what came back."""
    if target == "llm":
        from mem0.utils.factory import LlmFactory

        llm = LlmFactory.create(provider, config)
        reply = llm.generate_response(messages=[{"role": "user", "content": "ping"}])
        return f"模型回复：{_shorten(reply) or '(空)'}"

    if target == "embedder":
        from mem0.utils.factory import EmbedderFactory

        embedder = EmbedderFactory.create(provider, config, None)
        vector = embedder.embed("连通性测试", "search")
        return f"返回向量维度 {len(vector)}"

    from mem0.utils.factory import RerankerFactory

    reranker = RerankerFactory.create(provider, config)
    ranked = reranker.rerank(
        "今天天气怎么样",
        [{"memory": "今天晴，气温 22 度"}, {"memory": "用户偏好简洁的回复"}],
    )
    score = (ranked[0] if ranked else {}).get("rerank_score")
    return f"返回 {len(ranked)} 条，首位得分 {score}"


@app.post("/configure/test", summary="Test one of the configured models for real")
def test_config_model(req: ConfigureTestRequest, _auth=Depends(require_admin)):
    """用真实调用探测 LLM / 嵌入 / 重排是否可用。

    只读不写：不发记忆、不改配置，探测期间的模型调用不计入用量统计。
    """
    target = (req.target or "").strip().lower()
    if target not in TEST_TARGETS:
        raise HTTPException(status_code=400, detail=f"target must be one of {list(TEST_TARGETS)}")

    section = _merge_section(get_current_config().get(target), req.config)
    provider = str(section.get("provider") or "").strip()
    raw_config = section.get("config")
    config = dict(raw_config) if isinstance(raw_config, dict) else {}
    if not provider:
        raise HTTPException(status_code=400, detail=f"{target} 尚未配置提供商（provider）")

    result: Dict[str, Any] = {
        "target": target,
        "provider": provider,
        "model": str(config.get("model") or ""),
        "ok": False,
        "latency_ms": 0,
        "detail": "",
        "error": None,
    }

    suppress_usage_recording()
    started = time.perf_counter()
    try:
        result["detail"] = _run_model_probe(target, provider, config)
        result["ok"] = True
    except Exception as exc:
        logging.warning("configure test failed for %s: %s", target, exc)
        result["error"] = _shorten(exc, 400)
    finally:
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        resume_usage_recording()

    return result


@app.post("/generate-instructions", summary="Generate custom instructions from a use case")
def generate_instructions(req: GenerateInstructionsRequest, _auth=Depends(verify_auth)):
    """Generate custom instructions and a contextual test message tailored to a use case."""
    try:
        llm = get_memory_instance().llm
        prompt = (
            "You are configuring a memory system. Given the use case below, produce two things:\n"
            "1. INSTRUCTIONS: A short paragraph of custom instructions telling the memory extraction system "
            "what kinds of facts, preferences, and context to prioritize. Be specific to the use case.\n"
            "2. TEST_MESSAGE: A single realistic sentence a user in this use case would say, suitable for "
            "testing that the memory system works.\n\n"
            "Respond in exactly this format (no markdown, no extra text):\n"
            "INSTRUCTIONS: <your instructions>\n"
            f"TEST_MESSAGE: <your test message>\n\nUse case: {req.use_case}"
        )
        response = llm.generate_response([{"role": "user", "content": prompt}])
        instructions = response
        test_message = "I like to hike on weekends."
        if "INSTRUCTIONS:" in response and "TEST_MESSAGE:" in response:
            parts = response.split("TEST_MESSAGE:")
            instructions = parts[0].replace("INSTRUCTIONS:", "").strip()
            test_message = parts[1].strip()
        return {"custom_instructions": instructions, "test_message": test_message}
    except Exception:
        raise upstream_error()


def _authorize_memory_access(memory_id: str, request: Request, user) -> Any | None:
    """Confine non-admin callers to memories in their own memory_scope.

    Returns the fetched memory for a non-admin caller (so the caller can reuse it) and
    ``None`` for admins, whose behaviour is unchanged. A memory owned by somebody else
    answers 404, never 403 — existence must not leak across tenants.
    """
    scope = enforce_memory_scope(request, user)
    if scope is None:
        return None
    try:
        memory = get_memory_instance().get(memory_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Memory not found.")
    if memory is None or memory_user_id(memory) != scope:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return memory


@app.post("/memories", summary="Create memories")
def add_memory(memory_create: MemoryCreate, request: Request, _auth=Depends(verify_auth)):
    """Store new memories.

    Non-admin callers always write into their own ``memory_scope``: a client-supplied
    ``user_id`` is overwritten (agent_id/run_id are kept).
    """
    scope = enforce_memory_scope(request, _auth)
    if scope is not None:
        memory_create.user_id = scope  # overwrite, not merge: a tenant cannot add for another
    if not any([memory_create.user_id, memory_create.agent_id, memory_create.run_id]):
        raise HTTPException(status_code=400, detail="At least one identifier (user_id, agent_id, run_id) is required.")

    params = {
        k: v for k, v in memory_create.model_dump().items() if v is not None and k not in ("messages", "categories")
    }
    _apply_default_expiry(params)
    if params.get("metadata"):
        # 审核结论只能由 /memories/{id}/review 写入，客户端 metadata 不能自带。
        params["metadata"] = strip_review_metadata(params["metadata"])
    if params.get("custom_categories"):
        # A per-call catalog obeys the same disabled-flag rule as the project one.
        params["custom_categories"] = _enabled_entries(params["custom_categories"])
    if "categories" in memory_create.model_fields_set:
        if memory_create.infer is not False:
            raise HTTPException(status_code=400, detail="categories 仅用于手动录入：请同时传 infer=false。")
        if memory_create.custom_categories:
            raise HTTPException(
                status_code=400,
                detail="手动录入时 categories 与 custom_categories 不能同时提供。",
            )
        try:
            manual_categories = _normalize_manual_categories(memory_create.categories)
        except ValueError as e:
            raise _client_error(e)
        # categories 是 payload 顶层字段，SDK 的 add() 不接受这个 kwarg，所以走 metadata 合并；
        # 注意这里在 strip_review_metadata 之后，不能用它把分类一起剥掉。
        metadata = dict(params.get("metadata") or {})
        metadata["categories"] = manual_categories
        params["metadata"] = metadata
    messages_payload = [m.model_dump() for m in memory_create.messages]
    if get_debug_source_messages_enabled() and params.get("infer") is not False:
        debug_metadata = dict(params.get("metadata") or {})
        debug_metadata[DEBUG_SOURCE_KEY] = capture_source_messages(
            messages_payload,
            request_id=current_usage_context().get("request_id"),
        )
        params["metadata"] = debug_metadata
    set_usage_context(user_id=memory_create.user_id, operation="add")
    try:
        response = get_memory_instance().add(messages=messages_payload, **params)
        if response.get("results"):
            telemetry.log_dashboard_nudge_once(DASHBOARD_URL)
        return JSONResponse(content=response)
    except (ValueError, Mem0ValidationError) as e:
        raise _client_error(e)
    except Exception:
        raise upstream_error()


_RESERVED_PAYLOAD_KEYS = {
    "data",
    "user_id",
    "agent_id",
    "run_id",
    "hash",
    "created_at",
    "updated_at",
    "expiration_date",
    "categories",
}


def _serialize_memory(row: Any, *, include_source: bool = False) -> Dict[str, Any]:
    payload = getattr(row, "payload", None) or {}
    result = {
        "id": getattr(row, "id", None),
        "memory": payload.get("data"),
        "user_id": payload.get("user_id"),
        "agent_id": payload.get("agent_id"),
        "run_id": payload.get("run_id"),
        "hash": payload.get("hash"),
        "expiration_date": payload.get("expiration_date"),
        "categories": payload.get("categories") or [],
        "metadata": {k: v for k, v in payload.items() if k not in _RESERVED_PAYLOAD_KEYS},
        "created_at": payload.get("created_at"),
        "updated_at": payload.get("updated_at"),
    }
    if not include_source:
        return strip_debug_source(result)
    return result


def _list_all_memories(limit: int = ALL_MEMORIES_LIMIT, *, include_source: bool = False) -> Dict[str, Any]:
    results = get_memory_instance().vector_store.list(top_k=limit)
    rows = results[0] if results and isinstance(results, list) and isinstance(results[0], list) else results or []
    return {"results": [_serialize_memory(row, include_source=include_source) for row in rows]}


@app.get("/memories", summary="Get memories")
def get_all_memories(
    request: Request,
    user_id: Optional[str] = None,
    run_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    top_k: Optional[int] = Query(None, ge=0, le=ALL_MEMORIES_LIMIT),
    show_expired: bool = Query(False),
    include_source: bool = Query(False, description="Include the raw-message debug snapshot in each item."),
    _auth=Depends(verify_auth),
):
    """Retrieve stored memories. Lists all memories when no identifier is provided (admin only).

    Non-admin callers must pass ``user_id`` and it must equal their own ``memory_scope``;
    passing only ``agent_id``/``run_id`` is rejected because the scope must stay pinned to
    a single user.
    """
    try:
        scope = enforce_memory_scope(request, _auth)
        if scope is not None:
            if not any([user_id, run_id, agent_id]):
                raise HTTPException(status_code=403, detail="Admin role required to list all memories.")
            if user_id != scope:
                raise HTTPException(status_code=403, detail="You can only access memories in your own scope.")
        if not any([user_id, run_id, agent_id]):
            # Admin all-memory listing is intentionally raw; scoped get_all below applies expiry visibility.
            return _list_all_memories(
                limit=top_k if top_k is not None else ALL_MEMORIES_LIMIT,
                include_source=include_source,
            )
        filters = {
            k: v for k, v in {"user_id": user_id, "run_id": run_id, "agent_id": agent_id}.items() if v
        }
        params = {"filters": filters}
        if top_k is not None:
            params["top_k"] = top_k
        params["show_expired"] = show_expired
        results = get_memory_instance().get_all(**params)
        if not include_source and isinstance(results, dict):
            items = results.get("results")
            if isinstance(items, list):
                results = {**results, "results": [strip_debug_source(item) for item in items]}
        return results
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.get("/memories/{memory_id}", summary="Get a memory")
def get_memory(memory_id: str, request: Request, _auth=Depends(verify_auth)):
    """Retrieve a specific memory by ID."""
    memory = _authorize_memory_access(memory_id, request, _auth)
    if memory is not None:
        return memory
    try:
        return get_memory_instance().get(memory_id)
    except Exception:
        raise upstream_error()


@app.post("/search", summary="Search memories")
def search_memories(
    search_req: SearchRequest,
    request: Request,
    include_source: bool = Query(False, description="Include the raw-message debug snapshot in each item."),
    _auth=Depends(verify_auth),
):
    """Search for memories based on a query.

    Non-admin callers are forced to ``filters["user_id"] == memory_scope``; any client
    supplied ``user_id`` (in ``filters`` or the deprecated top-level field) is overwritten.
    """
    try:
        scope = enforce_memory_scope(request, _auth)
        filters = dict(search_req.filters or {})
        deprecated_keys = []
        for entity_key in ("user_id", "agent_id", "run_id"):
            entity_val = getattr(search_req, entity_key, None)
            if entity_val:
                filters[entity_key] = entity_val
                deprecated_keys.append(entity_key)
        if deprecated_keys:
            logging.warning(
                "Top-level %s in /search is deprecated. Use filters={%s} instead.",
                ", ".join(deprecated_keys),
                ", ".join(f'"{k}": "..."' for k in deprecated_keys),
            )
        if scope is not None:
            filters["user_id"] = scope
        set_usage_context(user_id=filters.get("user_id"), operation="search")
        params = {}
        if search_req.top_k is not None:
            params["top_k"] = search_req.top_k
        if search_req.threshold is not None:
            params["threshold"] = search_req.threshold
        if search_req.explain is not None:
            params["explain"] = search_req.explain
        if search_req.rerank is not None:
            params["rerank"] = search_req.rerank
        if search_req.show_expired is not None:
            params["show_expired"] = search_req.show_expired
        response = get_memory_instance().search(query=search_req.query, filters=filters, **params)
        # 已驳回的记忆等同软删除：控制台仍可查看/恢复，但 AI 检索不再召回。
        results = response.get("results") if isinstance(response, dict) else None
        if isinstance(results, list):
            response["results"] = [item for item in results if review_status_of(item) != REJECTED]
            if not include_source:
                response["results"] = [strip_debug_source(item) for item in response["results"]]
        return response
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception:
        raise upstream_error()


@app.put("/memories/{memory_id}", summary="Update a memory")
def update_memory(memory_id: str, updated_memory: MemoryUpdate, request: Request, _auth=Depends(verify_auth)):
    """Update an existing memory.

    ``categories`` is a top-level payload field (same level as ``data``), so a manual
    re-tag rides the existing metadata merge inside ``Memory.update`` — the caller's
    metadata, if any, is preserved. Non-admins may only touch memories in their scope.
    """
    _authorize_memory_access(memory_id, request, _auth)
    try:
        fields_set = getattr(updated_memory, "model_fields_set", getattr(updated_memory, "__fields_set__", set()))
        params: Dict[str, Any] = {"memory_id": memory_id}
        if "text" in fields_set:
            params["data"] = updated_memory.text
        if "metadata" in fields_set:
            params["metadata"] = strip_review_metadata(updated_memory.metadata)
        if "expiration_date" in fields_set:
            params["expiration_date"] = updated_memory.expiration_date
        if "categories" in fields_set:
            merged_metadata = dict(params.get("metadata") or {})
            merged_metadata["categories"] = _normalize_manual_categories(updated_memory.categories)
            params["metadata"] = merged_metadata
        return get_memory_instance().update(**params)
    except (ValueError, Mem0ValidationError) as e:
        raise _client_error(e)
    except Exception:
        raise upstream_error()


@app.post("/memories/{memory_id}/review", summary="Approve or reject a memory", response_model=MessageResponse)
def review_memory(memory_id: str, body: MemoryReviewRequest, _auth=Depends(require_admin)):
    """记录一条记忆的人工审核结论（管理员）。

    审核状态写在记忆 metadata 里：没有 ``review_status`` = 待审核，审核后变成
    ``approved`` / ``rejected``。这里不改正文、不动分类，也不影响嵌入向量。
    已驳回的记忆仍保留在库中，控制台可查看/恢复/彻底删除，但 ``POST /search`` 不再召回。
    """
    try:
        if body.action not in (APPROVE_ACTION, REJECT_ACTION):
            raise HTTPException(status_code=400, detail="action must be 'approve' or 'reject'.")
        memory = get_memory_instance().get(memory_id)
        if memory is None:
            raise HTTPException(status_code=404, detail="Memory not found.")
        patch = review_patch(body.action, getattr(_auth, "email", "") or "", body.note)
        get_memory_instance().update(memory_id=memory_id, metadata=patch)
    except HTTPException:
        raise
    except (ValueError, Mem0ValidationError) as e:
        raise _client_error(e)
    except Exception:
        raise upstream_error()
    return MessageResponse(
        message="Memory approved." if body.action == APPROVE_ACTION else "Memory rejected."
    )


@app.get("/memories/{memory_id}/history", summary="Get memory history")
def memory_history(memory_id: str, request: Request, _auth=Depends(verify_auth)):
    """Retrieve memory history. Non-admins may only read history in their scope."""
    _authorize_memory_access(memory_id, request, _auth)
    try:
        return get_memory_instance().history(memory_id=memory_id)
    except Exception:
        raise upstream_error()


@app.delete("/memories/{memory_id}", summary="Delete a memory", response_model=MessageResponse)
def delete_memory(memory_id: str, request: Request, _auth=Depends(verify_auth)):
    """Delete a specific memory by ID. Non-admins may only delete memories in their scope."""
    _authorize_memory_access(memory_id, request, _auth)
    try:
        get_memory_instance().delete(memory_id=memory_id)
        return MessageResponse(message="Memory deleted successfully")
    except (ValueError, Mem0ValidationError) as e:
        raise _client_error(e)
    except Exception:
        raise upstream_error()


@app.delete("/memories", summary="Delete all memories", response_model=MessageResponse)
def delete_all_memories(
    user_id: Optional[str] = None,
    run_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    _auth=Depends(require_admin),
):
    """Delete all memories for a given identifier. Requires admin role."""
    if not any([user_id, run_id, agent_id]):
        raise HTTPException(status_code=400, detail="At least one identifier is required.")
    try:
        params = {
            k: v for k, v in {"user_id": user_id, "run_id": run_id, "agent_id": agent_id}.items() if v
        }
        get_memory_instance().delete_all(**params)
        return MessageResponse(message="All relevant memories deleted")
    except Exception:
        raise upstream_error()


@app.post("/reset", summary="Reset all memories")
def reset_memory(_auth=Depends(require_admin)):
    """Completely reset stored memories. Requires admin role."""
    try:
        get_memory_instance().reset()
        return {"message": "All memories reset"}
    except Exception:
        raise upstream_error()


@app.get("/", summary="Redirect to the OpenAPI documentation", include_in_schema=False)
def home():
    """Redirect to the OpenAPI documentation."""
    return RedirectResponse(url="/docs")


USAGE_GROUPINGS = {"day", "month", "user", "operation", "model"}


@app.get("/usage/stats", summary="Token usage statistics")
def usage_stats(
    group_by: str = Query("day"),
    days: int = Query(30, ge=1, le=3650),
    model_type: Optional[str] = Query(None),
    _auth=Depends(require_admin),
):
    """按天/月/用户/操作/模型聚合记忆系统的 token 消耗（LLM、嵌入、重排）。

    Admin-only: the aggregate exposes user ids and org-wide usage. ``model_type`` applies
    to rows / totals / by_model alike so the three never disagree.
    """
    if group_by not in USAGE_GROUPINGS:
        raise HTTPException(status_code=400, detail=f"group_by must be one of {sorted(USAGE_GROUPINGS)}")

    from datetime import datetime, timedelta, timezone as _timezone

    from models import TokenUsage

    session = SessionLocal()
    try:
        # 按北京时间切分天/月，避免 UTC 造成跨日偏移
        local_time = func.timezone("Asia/Shanghai", TokenUsage.created_at)
        if group_by == "day":
            key_expr = func.to_char(local_time, "YYYY-MM-DD")
        elif group_by == "month":
            key_expr = func.to_char(local_time, "YYYY-MM")
        elif group_by == "user":
            key_expr = func.coalesce(TokenUsage.user_id, "(未标注)")
        elif group_by == "operation":
            key_expr = func.coalesce(func.nullif(TokenUsage.operation, ""), "(未标注)")
        else:
            key_expr = TokenUsage.model_type

        since = datetime.now(_timezone.utc) - timedelta(days=days)
        # One shared filter: totals / by_model must use exactly the same scope as rows,
        # otherwise filtering by model_type shows "single-model detail + all-model total".
        conditions = [TokenUsage.created_at >= since]
        if model_type:
            conditions.append(TokenUsage.model_type == model_type)

        grouped = select(
            key_expr.label("key"),
            TokenUsage.model_type.label("model_type"),
            func.coalesce(func.sum(TokenUsage.prompt_tokens), 0).label("prompt_tokens"),
            func.coalesce(func.sum(TokenUsage.completion_tokens), 0).label("completion_tokens"),
            func.coalesce(func.sum(TokenUsage.total_tokens), 0).label("total_tokens"),
            func.coalesce(func.sum(TokenUsage.cached_tokens), 0).label("prompt_cached_tokens"),
            func.count().label("calls"),
        ).where(*conditions)
        grouped = grouped.group_by(key_expr, TokenUsage.model_type).order_by(key_expr)
        rows = [dict(row._mapping) for row in session.execute(grouped)]

        totals_row = session.execute(
            select(
                func.coalesce(func.sum(TokenUsage.prompt_tokens), 0),
                func.coalesce(func.sum(TokenUsage.completion_tokens), 0),
                func.coalesce(func.sum(TokenUsage.total_tokens), 0),
                func.coalesce(func.sum(TokenUsage.cached_tokens), 0),
                func.count(),
            ).where(*conditions)
        ).one()

        by_model = [
            {
                "model_type": row.model_type,
                "model_name": row.model_name or "",
                "calls": int(row.calls),
                "prompt_tokens": int(row.prompt_tokens),
                "completion_tokens": int(row.completion_tokens),
                "total_tokens": int(row.total_tokens),
                "prompt_cached_tokens": int(row.prompt_cached_tokens),
            }
            for row in session.execute(
                select(
                    TokenUsage.model_type,
                    func.max(TokenUsage.model_name).label("model_name"),
                    func.count().label("calls"),
                    func.coalesce(func.sum(TokenUsage.prompt_tokens), 0).label("prompt_tokens"),
                    func.coalesce(func.sum(TokenUsage.completion_tokens), 0).label("completion_tokens"),
                    func.coalesce(func.sum(TokenUsage.total_tokens), 0).label("total_tokens"),
                    func.coalesce(func.sum(TokenUsage.cached_tokens), 0).label("prompt_cached_tokens"),
                )
                .where(*conditions)
                .group_by(TokenUsage.model_type)
                .order_by(func.sum(TokenUsage.total_tokens).desc())
            )
        ]
    finally:
        session.close()

    return {
        "group_by": group_by,
        "days": days,
        "rows": rows,
        "totals": {
            "prompt_tokens": int(totals_row[0]),
            "completion_tokens": int(totals_row[1]),
            "total_tokens": int(totals_row[2]),
            "prompt_cached_tokens": int(totals_row[3]),
            "calls": int(totals_row[4]),
        },
        "by_model": by_model,
    }
