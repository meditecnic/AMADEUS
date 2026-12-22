from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.db import (
    IdentityMode,
    Worldline,
    checkpoint_erased,
    normalize_identity_mode,
    normalize_worldline,
    validate_schema,
)
from app.services.memory import memory_service
from app.services.soul_engine import soul_engine
from app.services.diagnostics import diagnostic_runtime
from app.services.credentials import credential_store
from app.services.search import (
    LEGACY_PROVIDERS,
    SEARCH_CREDENTIAL_BY_PROVIDER,
    search_service,
)

if TYPE_CHECKING:
    from app.services.memory_v11.contracts import MemoryValidationError

router = APIRouter()

SearchKeyedLiteral = Literal["tinyfish", "exa", "tavily", "firecrawl"]
SearchOpenLiteral = Literal["tavily", "firecrawl"]
SearchPoolLiteral = Literal["tinyfish", "exa", "tavily", "firecrawl", "gemini_native"]


class SwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = "default"
    worldline: str


class SearchCredentialUpdate(BaseModel):
    """Write-only search credential update for one provider.

    Blank api_key preserves the existing secret (industry standard: never echo keys).
    """

    model_config = ConfigDict(extra="forbid")
    provider: SearchKeyedLiteral = "tavily"
    api_key: SecretStr = Field(default=SecretStr(""))


class SearchSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    order: list[SearchPoolLiteral] | None = None
    active_provider: SearchOpenLiteral | None = None
    keyless_fallback: bool | None = None
    deepseek_search_fallback: bool | None = None
    model_native_paid_fallback: bool | None = None


def _not_open() -> HTTPException:
    return HTTPException(status_code=501, detail={"code": "not_open"})


@router.get("/api/search/settings")
async def search_settings():
    return await search_service.snapshot()


@router.patch("/api/search/settings")
async def patch_search_settings(update: SearchSettingsUpdate):
    if update.model_native_paid_fallback:
        raise _not_open()
    if update.order is not None:
        first_open = next((item for item in update.order if item in LEGACY_PROVIDERS), None)
        if update.active_provider is not None and update.active_provider != first_open:
            raise HTTPException(status_code=422, detail="active_provider disagrees with order")
        try:
            search_service.set_order(list(update.order))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if update.active_provider is not None:
        search_service.promote(update.active_provider)
    if update.enabled is not None:
        search_service.set_enabled(update.enabled)
    if update.keyless_fallback is not None:
        search_service.set_keyless(update.keyless_fallback)
    if update.deepseek_search_fallback is not None:
        search_service.set_deepseek_search(update.deepseek_search_fallback)
    search_service.credentials_changed()
    return await search_service.snapshot()


@router.put("/api/search/credential")
async def save_search_credential(update: SearchCredentialUpdate):
    secret = update.api_key.get_secret_value().strip()
    if secret:
        credential_store.set(SEARCH_CREDENTIAL_BY_PROVIDER[update.provider], secret)
        if update.provider in LEGACY_PROVIDERS and not search_service.provider_configured(
                search_service.get_active_provider()):
            search_service.promote(update.provider)
        search_service.credentials_changed()
    return await _credential_result(update.provider)


@router.delete("/api/search/credential")
async def delete_search_credential(
    provider: SearchKeyedLiteral = Query("tavily"),
):
    credential_store.delete(SEARCH_CREDENTIAL_BY_PROVIDER[provider])
    if search_service.get_active_provider() == provider:
        for item in search_service.keyed_order():
            if item in LEGACY_PROVIDERS:
                search_service.promote(item)
                break
    search_service.credentials_changed()
    return await _credential_result(provider)


async def _credential_result(provider: str) -> dict:
    """The settings, with `provider` and `configured` about the service this request changed."""
    return {**await search_service.snapshot(), "provider": provider,
            "configured": search_service.provider_configured(provider)}


@router.post("/api/worldline/switch")
async def switch_worldline(request: SwitchRequest):
    from app.routers.chat_ws import chat_session
    from app.services.foreground_flows import runtime_locked, settle_change
    from app.services.foreground_flows import switch_worldline as switch

    try:
        target = normalize_worldline(request.worldline)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    session = chat_session(request.session_id)
    try:
        async with runtime_locked(session):
            old, new, _runtime, _emotion = await switch(
                session, target, "history", {}, connection_id=None, bind=False,
            )
    except Exception as exc:
        raise HTTPException(status_code=409, detail={"code": "worldline_switch_failed"}) from exc
    await settle_change(session, old.generation, new.generation)
    return {"session_id": request.session_id, "worldline": new.worldline, "revision": new.generation,
            "cancelled_tasks": 0, "available": True}


@router.get("/api/worldline/current")
async def current_worldline(session_id: str = Query("default")):
    from app.routers.chat_ws import sessions
    from app.services.foreground import stored_foreground

    session = sessions.get(session_id)
    if session is not None and session.foreground.seeded:
        worldline, revision = session.worldline, session.generation
    else:
        worldline, revision = await stored_foreground(session_id)
    return {"session_id": session_id, "worldline": worldline, "revision": revision}


@router.get("/api/memory/status")
async def memory_status(
    session_id: str = Query(...),
    identity_mode: str = Query(...),
    worldline: str | None = Query(None),
):
    """v11 scoped job aggregates (S3a)."""
    session_id = _require_session_id(session_id)
    wl, mode = _validate_memory_scope(worldline, identity_mode)
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.repository import job_status_summary

    try:
        return await job_status_summary(
            session_id=session_id,
            worldline=wl,
            identity_mode=mode,
        )
    except MemoryValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/memory/jobs/{job_id}/retry")
async def retry_memory_job_endpoint(
    job_id: str,
    session_id: str = Query(...),
    worldline: str = Query("steins_gate"),
    identity_mode: str = Query(...),
):
    """Retry a failed v11 ingest job; requires full scope ownership match."""
    from app.services.memory_v11.jobs import retry_memory_job

    try:
        wl = normalize_worldline(worldline)
        mode = normalize_identity_mode(identity_mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        job = await retry_memory_job(
            job_id=job_id,
            session_id=session_id,
            worldline=wl,
            identity_mode=mode,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "job_not_found", "message": str(exc)},
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "scope_mismatch", "message": str(exc)},
        ) from exc
    return {
        "job_id": job["job_id"],
        "state": job["state"],
        "session_id": job["session_id"],
        "worldline": job.get("worldline", wl),
        "identity_mode": job["identity_mode"],
        "attempt_count": job.get("attempt_count", 0),
        "last_error_code": job.get("last_error_code"),
    }


@router.get("/api/memory/facts")
async def memory_facts_ledger(
    session_id: str = Query(...),
    identity_mode: str = Query(...),
    worldline: str | None = Query(None),
    query: str | None = Query(None),
    topic_id: str | None = Query(None),
    pinned_only: bool = Query(False),
    created_from: str | None = Query(None),
    created_to: str | None = Query(None),
    limit: str | None = Query(None),
    offset: str | None = Query(None),
):
    """v11 scoped active stable facts (S3a) with bounded offset pagination (S3F-2B)."""
    session_id = _require_session_id(session_id)
    wl, mode = _validate_memory_scope(worldline, identity_mode)
    parsed_from = _parse_created_time("created_from", created_from)
    parsed_to = _parse_created_time("created_to", created_to)
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.repository import list_active_stable_facts_page

    try:
        lim = _parse_pagination_param("limit", limit, 20, 1, 100)
        off = _parse_pagination_param("offset", offset, 0, 0, None)
        page = await list_active_stable_facts_page(
            session_id=session_id,
            worldline=wl,
            identity_mode=mode,
            query=query,
            topic_id=topic_id,
            pinned_only=pinned_only,
            created_from=parsed_from,
            created_to=parsed_to,
            limit=lim,
            offset=off,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except MemoryValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    facts = list(page["facts"])
    total = int(page["total"])
    from app.services.memory_v11.recall import MemoryScope
    from app.services.memory_v11.resident import load_resident_fact_ids

    from app.services.prompt_compiler import RESIDENT_MAX_FACTS, prompt_compiler

    resident_ids = await load_resident_fact_ids(MemoryScope(session_id, wl, mode))
    for fact in facts:
        fact["resident"] = str(fact["fact_id"]) in resident_ids
    return {
        "facts": facts,
        "resident_count": len(resident_ids),
        "resident_limit": RESIDENT_MAX_FACTS,
        "resident_token_limit": prompt_compiler.BUDGETS["core"],
        "scope": {
            "session_id": session_id,
            "worldline": wl,
            "identity_mode": mode,
        },
        "pagination": {
            "limit": lim,
            "offset": off,
            "total": total,
            "has_more": off + len(facts) < total,
        },
    }


# Caller-input validation codes (everything else is server/indexing side and
# must never be reported as user validation).
_USER_VALIDATION_CODES = frozenset(
    {
        "empty_session_id",
        "empty_fact_id",
        "empty_display_text",
        "missing_expected_version",
        "invalid_expected_version",
        "missing_display_label",
        "invalid_display_label",
        "empty_display_label",
        "invalid_is_pinned",
        "invalid_topic_id",
        "empty_topic_id",
    }
)


def _memory_error_response(exc: MemoryValidationError) -> HTTPException:
    code = exc.code
    if code in {
        "fact_not_found",
        "topic_not_found",
        "diary_not_found",
        "experience_not_found",
        "observation_not_found",
    }:
        return HTTPException(
            status_code=404, detail={"code": code, "message": str(exc)}
        )
    if code in {
        "expected_version_mismatch",
        "pin_limit_reached",
        "topic_label_conflict",
        "topic_not_empty",
        "experience_delete_pending",
        "observation_not_ignorable",
    }:
        return HTTPException(
            status_code=409, detail={"code": code, "message": str(exc)}
        )
    if code in _USER_VALIDATION_CODES:
        return HTTPException(
            status_code=422, detail={"code": code, "message": str(exc)}
        )
    # Indexing/server failures: stable non-2xx, no raw internals or provider
    # bodies in the response.
    return HTTPException(
        status_code=500,
        detail={"code": code, "message": "memory operation failed"},
    )


def _validate_memory_scope(
    worldline: str | None, identity_mode: str | None
) -> tuple[Worldline, IdentityMode]:
    """Canonical 422 envelopes for scope normalization (never bare strings).

    The v11 lifecycle/presentation/topic routes require EXPLICIT scope:
    blank/missing worldline or identity is a caller error, never a silent
    default.
    """
    if worldline is None or str(worldline).strip() == "":
        raise HTTPException(
            status_code=422,
            detail={"code": "missing_worldline", "message": "worldline is required"},
        )
    try:
        wl = normalize_worldline(worldline)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_worldline", "message": "invalid worldline"},
        ) from None
    if identity_mode is None or str(identity_mode).strip() == "":
        raise HTTPException(
            status_code=422,
            detail={"code": "missing_identity_mode", "message": "identity_mode is required"},
        )
    try:
        mode = normalize_identity_mode(identity_mode)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_identity_mode", "message": "invalid identity_mode"},
        ) from None
    return wl, mode


def _require_session_id(session_id: str | None) -> str:
    sid = (session_id or "").strip()
    if not sid:
        raise HTTPException(
            status_code=422,
            detail={"code": "empty_session_id", "message": "session_id is required"},
        )
    return sid


def _body_error(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": code, "message": message})


def _parse_created_time(name: str, raw: str | None):
    from app.services.memory_v11.projection import ProjectionError, _parse_rfc3339

    if raw is None:
        return None
    try:
        return _parse_rfc3339(raw, name)
    except ProjectionError as exc:
        raise _body_error(exc.code, str(exc)) from exc


def _parse_pagination_param(
    name: str,
    raw: str | None,
    default: int,
    minimum: int,
    maximum: int | None,
) -> int:
    """Deterministic local paging parse → stable invalid_<name> envelope."""
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        raise _body_error(f"invalid_{name}", f"{name} must be an integer") from None
    if value < minimum:
        raise _body_error(f"invalid_{name}", f"{name} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise _body_error(f"invalid_{name}", f"{name} must be <= {maximum}")
    return value


@router.patch("/api/memory/facts/{fact_id}")
async def patch_memory_fact(
    fact_id: str,
    request: Request,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 user edit (plan §7.1): new ``user_edit`` version on the same fact.

    Full explicit scope; stale expected_version → 409; no provider/LLM call
    (deterministic canonical semantic payload in this slice). Body parsing is
    local so every caller-validation failure returns the stable detail.code
    envelope instead of FastAPI's raw validation array.
    """
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.facts import user_edit_fact

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)

    try:
        raw = await request.json()
    except Exception:
        raise _body_error(
            "invalid_json_body", "request body must be valid JSON"
        ) from None
    if not isinstance(raw, dict):
        raise _body_error(
            "invalid_request_body", "request body must be a JSON object"
        ) from None
    extras = sorted(set(raw) - {"display_text", "expected_version"})
    if extras:
        raise _body_error(
            "extra_fields_forbidden", "unknown body fields are forbidden"
        )
    if "display_text" not in raw:
        raise _body_error("missing_display_text", "display_text is required")
    display_text = raw["display_text"]
    if not isinstance(display_text, str):
        raise _body_error("invalid_display_text", "display_text must be a string")
    text = display_text.strip()
    if not text:
        raise _body_error("empty_display_text", "display_text is required")
    if "expected_version" not in raw:
        raise _body_error("missing_expected_version", "expected_version is required")
    expected_version = raw["expected_version"]
    if isinstance(expected_version, bool) or not isinstance(expected_version, int):
        raise _body_error(
            "invalid_expected_version", "expected_version must be a positive int"
        )
    if expected_version <= 0:
        raise _body_error(
            "invalid_expected_version", "expected_version must be a positive int"
        )

    try:
        return await user_edit_fact(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            fact_id=fact_id,
            display_text=text,
            expected_version=expected_version,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.delete("/api/memory/facts/{fact_id}")
async def delete_memory_fact(
    fact_id: str,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
    expected_version: str | None = Query(None),
):
    """v11 delete (plan §7.2): tombstone + content erasure, idempotent repeat.

    expected_version is read as a raw string so malformed values map to the
    stable detail.code envelope instead of FastAPI's validation array.
    """
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.facts import delete_fact

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)

    raw_version = (expected_version or "").strip()
    if not raw_version:
        raise _body_error("missing_expected_version", "expected_version is required")
    try:
        version = int(raw_version)
    except ValueError:
        raise _body_error(
            "invalid_expected_version", "expected_version must be a positive int"
        ) from None
    if version <= 0:
        raise _body_error(
            "invalid_expected_version", "expected_version must be a positive int"
        )

    try:
        result = await delete_fact(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            fact_id=fact_id,
            expected_version=version,
        )
        from app.services.session_manager import clear_working_summaries
        await clear_working_summaries(sid, wl, mode)
        await checkpoint_erased(wl, "memory")
        return result
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/api/memory/facts/{fact_id}/details")
async def memory_fact_details(
    fact_id: str,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 details (plan §8.2): active-fact version history + minimal provenance."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.facts import fact_details

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)

    try:
        return await fact_details(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            fact_id=fact_id,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.patch("/api/memory/facts/{fact_id}/presentation")
async def patch_memory_fact_presentation(
    fact_id: str,
    request: Request,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 presentation (plan §7.3/§8.2): is_pinned + topic_id only, local."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.facts import _UNSET, update_fact_presentation

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)

    try:
        raw = await request.json()
    except Exception:
        raise _body_error(
            "invalid_json_body", "request body must be valid JSON"
        ) from None
    if not isinstance(raw, dict):
        raise _body_error(
            "invalid_request_body", "request body must be a JSON object"
        ) from None
    extras = sorted(set(raw) - {"is_pinned", "topic_id"})
    if extras:
        raise _body_error("extra_fields_forbidden", "unknown body fields are forbidden")
    if not raw:
        raise _body_error(
            "missing_presentation_fields", "at least one presentation field is required"
        )

    is_pinned: bool | None = None
    if "is_pinned" in raw:
        if not isinstance(raw["is_pinned"], bool):
            raise _body_error("invalid_is_pinned", "is_pinned must be a boolean")
        is_pinned = raw["is_pinned"]
    topic_id: str | None | object = _UNSET  # sentinel: field omitted
    if "topic_id" in raw:
        target = raw["topic_id"]
        if target is not None:
            if not isinstance(target, str):
                raise _body_error(
                    "invalid_topic_id", "topic_id must be a string or null"
                )
            if not str(target).strip():
                raise _body_error(
                    "invalid_topic_id", "topic_id must be a non-empty string or null"
                )
        topic_id = target

    try:
        result = await update_fact_presentation(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            fact_id=fact_id,
            is_pinned=is_pinned,
            topic_id=topic_id,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None
    return result


@router.get("/api/memory/chart")
async def memory_chart(
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    from app.services.memory_v11.chart import ChartError, build_chart
    from app.services.memory_v11.recall import MemoryScope

    sid = _require_session_id(session_id)
    wl, mode = _validate_memory_scope(worldline, identity_mode)
    try:
        return await build_chart(MemoryScope(sid, wl, mode))
    except ChartError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={"code": "chart_failed", "message": "chart failed"},
        ) from None


@router.get("/api/memory/graph/projection")
async def memory_graph_projection(request: Request):
    """Canonical Constellation Overview projection (S4-MEMORY-SPINE / G61)."""
    from app.services.memory_v11.projection import (
        ProjectionError,
        parse_projection_request,
        project_overview,
    )

    raw: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        raw.setdefault(key, []).append(value)
    try:
        criteria = parse_projection_request(raw)
        return await project_overview(criteria)
    except ProjectionError as exc:
        status = 422
        if exc.code == "projection_failed":
            status = 500
        if exc.code == "projection_unavailable":
            status = 503
        raise HTTPException(
            status_code=status,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={"code": "projection_failed", "message": "projection failed"},
        ) from None


@router.get("/api/memory/topics")
async def list_memory_topics(
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 topics list (plan §8.3): scoped, active-fact counts, local only."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.topics import list_topics

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    try:
        return await list_topics(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


def _memory_scope_params(
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
) -> dict[str, str]:
    wl, mode = _validate_memory_scope(worldline, identity_mode)
    return {"session_id": _require_session_id(session_id), "worldline": wl, "identity_mode": mode}


async def _topic_display_label(request: Request) -> str:
    try:
        raw = await request.json()
    except Exception:
        raise _body_error(
            "invalid_json_body", "request body must be valid JSON"
        ) from None
    if not isinstance(raw, dict):
        raise _body_error(
            "invalid_request_body", "request body must be a JSON object"
        ) from None
    extras = sorted(set(raw) - {"display_label"})
    if extras:
        raise _body_error("extra_fields_forbidden", "unknown body fields are forbidden")
    if "display_label" not in raw:
        raise _body_error("missing_display_label", "display_label is required")
    if not isinstance(raw["display_label"], str):
        raise _body_error("invalid_display_label", "display_label must be a string")
    return raw["display_label"]


@router.post("/api/memory/topics")
async def create_memory_topic(request: Request, scope: dict = Depends(_memory_scope_params)):
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.topics import create_topic

    display_label = await _topic_display_label(request)
    try:
        return {**await create_topic(**scope, display_label=display_label), "scope": scope}
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.delete("/api/memory/topics/{topic_id}", status_code=204)
async def delete_memory_topic(topic_id: str, scope: dict = Depends(_memory_scope_params)):
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.topics import delete_empty_topic

    try:
        await delete_empty_topic(**scope, topic_id=topic_id)
        await checkpoint_erased(scope["worldline"], "memory")
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/api/memory/diaries")
async def list_memory_diaries(scope: dict = Depends(_memory_scope_params)):
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.diaries import list_diaries

    try:
        return await list_diaries(**scope)
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.delete("/api/memory/diaries/{diary_id}", status_code=204)
async def delete_memory_diary(diary_id: str, scope: dict = Depends(_memory_scope_params)):
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.diaries import delete_diary

    try:
        await delete_diary(**scope, diary_id=diary_id)
        await checkpoint_erased(scope["worldline"], "memory")
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.patch("/api/memory/topics/{topic_id}")
async def patch_memory_topic(topic_id: str, request: Request, scope: dict = Depends(_memory_scope_params)):
    """Rename one topic in the selected memory scope."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.topics import rename_topic

    display_label = await _topic_display_label(request)
    try:
        return await rename_topic(
            **scope,
            topic_id=topic_id,
            display_label=display_label,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/api/memory/experiences")
async def list_memory_experiences(
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
    query: str | None = Query(None),
    pinned_only: bool = Query(False),
    created_from: str | None = Query(None),
    created_to: str | None = Query(None),
    limit: str | None = Query(None),
    offset: str | None = Query(None),
):
    """v11 experience browse (plan §8.3 / §10.2): active+expired history only.

    S4-ARCHIVE Gate 2 additive filters: literal ``query`` and ``pinned_only``
    with filter-then-page totals; ordering/admission otherwise unchanged.
    """
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.experiences import list_experiences

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    parsed_from = _parse_created_time("created_from", created_from)
    parsed_to = _parse_created_time("created_to", created_to)
    sid = _require_session_id(session_id)
    lim = _parse_pagination_param("limit", limit, 20, 1, 100)
    off = _parse_pagination_param("offset", offset, 0, 0, None)
    try:
        return await list_experiences(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            query=query,
            pinned_only=pinned_only,
            created_from=parsed_from,
            created_to=parsed_to,
            limit=lim,
            offset=off,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/api/memory/experiences/{experience_id}/details")
async def memory_experience_details(
    experience_id: str,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 experience details (plan §8.3): minimal provenance, local only."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.experiences import experience_details

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    try:
        return await experience_details(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            experience_id=experience_id,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.patch("/api/memory/experiences/{experience_id}/presentation")
async def patch_memory_experience_presentation(
    experience_id: str,
    request: Request,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """S4-ARCHIVE Gate 2: Experience presentation = ``is_pinned`` ONLY.

    No text editor, no version history, no other field: the body grammar is
    frozen to a single boolean so this seam can never grow into an edit
    surface without a new contract.
    """
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.experiences import update_experience_presentation

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)

    try:
        raw = await request.json()
    except Exception:
        raise _body_error(
            "invalid_json_body", "request body must be valid JSON"
        ) from None
    if not isinstance(raw, dict):
        raise _body_error(
            "invalid_request_body", "request body must be a JSON object"
        ) from None
    extras = sorted(set(raw) - {"is_pinned"})
    if extras:
        raise _body_error("extra_fields_forbidden", "unknown body fields are forbidden")
    if "is_pinned" not in raw:
        raise _body_error(
            "missing_presentation_fields", "is_pinned is required"
        )
    if not isinstance(raw["is_pinned"], bool):
        raise _body_error("invalid_is_pinned", "is_pinned must be a boolean")

    try:
        return await update_experience_presentation(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            experience_id=experience_id,
            is_pinned=raw["is_pinned"],
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.delete("/api/memory/experiences/{experience_id}")
async def delete_memory_experience(
    experience_id: str,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 experience delete (plan §8.3): real erasure, idempotent repeat."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.experiences import delete_experience

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    try:
        result = await delete_experience(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            experience_id=experience_id,
        )
        await checkpoint_erased(wl, "memory")
        return result
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/api/memory/observations")
async def list_memory_observations(
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
    limit: str | None = Query(None),
    offset: str | None = Query(None),
):
    """v11 observation diagnostics (plan §8.3): all statuses, local, bounded."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.observations import list_observations

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    lim = _parse_pagination_param("limit", limit, 20, 1, 100)
    off = _parse_pagination_param("offset", offset, 0, 0, None)
    try:
        return await list_observations(
            session_id=sid, worldline=wl, identity_mode=mode, limit=lim, offset=off
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.post("/api/memory/observations/{observation_id}/ignore")
async def ignore_memory_observation(
    observation_id: str,
    session_id: str | None = Query(None),
    worldline: str | None = Query(None),
    identity_mode: str | None = Query(None),
):
    """v11 observation ignore (plan §8.3): candidate → ignored, not promote."""
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.observations import ignore_observation

    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    try:
        return await ignore_observation(
            session_id=sid,
            worldline=wl,
            identity_mode=mode,
            observation_id=observation_id,
        )
    except MemoryValidationError as exc:
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "memory_operation_failed",
                "message": "memory operation failed",
            },
        ) from None


@router.get("/health/dependencies")
async def dependencies_health():
    from app.services.search import search_service
    from app.services.speech import speech_service
    from app.services.tts_sidecar import sidecar_supervisor
    schema = await validate_schema()
    soul = soul_engine.readiness()
    dependencies = {
        "database": schema,
        "soul": soul,
        "embedding": memory_service.embedder.readiness(),
        "search": await search_service.health(),
        "stt": speech_service.readiness(),
        "tts": await sidecar_supervisor.health(),
        "diagnostics": diagnostic_runtime.public_health(),
    }
    required_ok = bool(schema.get("ok") and soul.get("ok"))
    if not required_ok:
        status = "not_ready"
    elif (
        not dependencies["tts"].get("ok")
        or dependencies["diagnostics"]["state"] != "ready"
    ):
        status = "degraded"
    else:
        status = "ready"
    return {"status": status, "dependencies": dependencies}


@router.get("/api/worldlines/summary")
async def worldline_summary(session_id: str = Query(...)):
    from app.services.conversations import conversation_service

    sid = _require_session_id(session_id)
    result = {}
    for worldline in ("steins_gate", "beta"):
        conversations = await conversation_service.list_for_session(sid, worldline)
        memories = 0
        for mode in ("self", "okabe"):
            chart = await memory_chart(sid, worldline, mode)
            memories += chart["counts"]["facts"] + chart["counts"]["experiences"]
        result[worldline] = {
            "conversations": len(conversations), "memories": memories,
            "last_active_at": max((row["last_active_at"] for row in conversations
                                   if row.get("last_active_at")), default=None),
        }
    return result


@router.post("/api/memory/observations/{observation_id}/confirm")
async def confirm_memory_observation(observation_id: str, session_id: str | None = Query(None),
                                     worldline: str | None = Query(None), identity_mode: str | None = Query(None)):
    from app.services.memory_v11.contracts import MemoryValidationError
    from app.services.memory_v11.observations import confirm_observation
    wl, mode = _validate_memory_scope(worldline, identity_mode)
    sid = _require_session_id(session_id)
    try:
        return await confirm_observation(session_id=sid, worldline=wl, identity_mode=mode, observation_id=observation_id)
    except MemoryValidationError as exc:
        if exc.code == "embedding_not_ready":
            raise HTTPException(503, detail={"code": exc.code}) from exc
        if exc.code in {"observation_not_confirmable", "observation_state_conflict", "observation_changed"}:
            raise HTTPException(409, detail={"code": exc.code}) from exc
        raise _memory_error_response(exc) from exc
    except Exception:
        raise HTTPException(500, detail={"code": "memory_operation_failed"}) from None
