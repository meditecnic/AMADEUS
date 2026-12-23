from contextlib import asynccontextmanager
import asyncio
import logging
import os
import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from app.security.local_transport import HTTPOriginGuardMiddleware, LOCAL_ORIGINS, LocalAPITokenMiddleware, LOCAL_API_TOKEN
from pydantic import BaseModel, SecretStr
from typing import Optional
from app import config
from app.routers import asset_pack, asset_pack_manage, auth, capabilities, chat_ws, conversations, data, data_location, diagnostics, history, providers, saved_voices, system_api, voice_output, voice_ws
from app.services.chat_sessions import close_chat_sessions
from app.services.tts_queue import tts_manager
from app.services.tts_sidecar import sidecar_supervisor
from app.services.search import search_service
from app.services.provider_adapters import close_model_http_clients
from app.services.soul_engine import soul_engine
from app.services.diagnostics import diagnostic_runtime
from app.security.log_privacy import configure_logging
from app.security.data_availability import DataAvailabilityMiddleware
from app.services.data_relocation import RelocationMiddleware


configure_logging()

DIAGNOSTICS_SWEEP_INTERVAL_SECONDS = 24 * 60 * 60


async def _diagnostics_sweep_loop(stop: asyncio.Event | None = None) -> None:
    while stop is None or not stop.is_set():
        await asyncio.to_thread(diagnostic_runtime.sweep_best_effort)
        if stop is None:
            await asyncio.sleep(DIAGNOSTICS_SWEEP_INTERVAL_SECONDS)
        else:
            try:
                await asyncio.wait_for(stop.wait(), DIAGNOSTICS_SWEEP_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    from app.services.data_location import validate_startup
    validate_startup()
    from app.services import data_relocation
    data_relocation.reset()
    data_relocation.pause_background = data_relocation.resume_background = None
    if not LOCAL_API_TOKEN:
        logging.getLogger(__name__).warning(
            "Local HTTP and WebSocket authentication is disabled; use only for development."
        )
    print("--------------------------------------------------")
    print("Amadeus Backend starting...")
    from app.services.credentials import InMemoryCredentialStore, credential_store, scrub_dotenv_key
    from app.services.provider_runtime import deepseek_service

    if "PYTEST_CURRENT_TEST" not in os.environ:
        legacy_key = config.DEEPSEEK_API_KEY.strip()
        if legacy_key and credential_store.get("deepseek") is None:
            credential_store.set("deepseek", legacy_key)
        if legacy_key and not isinstance(credential_store, InMemoryCredentialStore):
            scrub_dotenv_key(config.env_path, "DEEPSEEK_API_KEY")
        os.environ.pop("DEEPSEEK_API_KEY", None)
        config.DEEPSEEK_API_KEY = ""
        deepseek_service.api_key = ""
    from app.services.data_startup import initialize
    from app.services.backups import weekly_backup_if_due
    from app.services.public_model_catalog import current_catalog
    catalog_load = asyncio.create_task(asyncio.to_thread(current_catalog))
    data_ready, had_databases = await initialize()
    if not data_ready:
        catalog_load.cancel()
        await asyncio.gather(catalog_load, return_exceptions=True)
        logging.getLogger(__name__).error("Data unavailable; recovery API remains available")
        try:
            yield
        finally:
            await close_model_http_clients()
        return
    from app.db import checkpoint_all_databases, get_data_root
    from app.services.conversation_erasure import cancel_settles, recover_erasures
    from app.services.attachments import sweep_orphans
    from app.services.conversation_slots import registry as conversation_slots
    from app.services.voice_cache import cleanup_orphan_voice_cache

    conversation_slots.clear()
    data_root = get_data_root()
    for worldline in ('steins_gate', 'beta'):
        if had_databases:
            await recover_erasures(worldline)
        if had_databases or (data_root / 'worldlines' / worldline / 'attachments').exists():
            await sweep_orphans(worldline)
    if had_databases:
        await checkpoint_all_databases()
    if had_databases or (data_root / 'voice_cache').exists():
        await cleanup_orphan_voice_cache()
    from app.services.provider_runtime import restore_custom_provider_configuration
    await catalog_load
    await restore_custom_provider_configuration()
    soul_engine.load_profiles()
    await asyncio.to_thread(diagnostic_runtime.start)
    print("[Database] SQLite initialized.")
    print(f"History Compress Threshold: {config.HISTORY_COMPRESS_TOKENS} tokens")
    
    # Defer TTS/search HTTP client creation and GPT-SoVITS loopback probing off the
    # startup critical path; clients initialize lazily on first use and the sidecar
    # probe warms up in the background immediately after the server becomes ready.
    print("[GPT-SoVITS] TTS will be attempted per request.")

    from app.services.memory_v11.jobs import (
        start_background_worker,
        stop_background_worker,
    )

    await start_background_worker()
    print("[MemoryV11] worker started")
    print("--------------------------------------------------")

    def _apply_discovered_sidecar_url(sidecar_state: object) -> None:
        discovered_url = getattr(sidecar_state, "url", None)
        if isinstance(discovered_url, str) and discovered_url:
            tts_manager.sovits_url = discovered_url

    sidecar_warmup = sidecar_supervisor.start_background_warmup(on_ready=_apply_discovered_sidecar_url)
    diagnostics_stop = asyncio.Event()
    diagnostics_sweep = asyncio.create_task(_diagnostics_sweep_loop(diagnostics_stop))
    weekly_backup_stop = threading.Event()
    weekly_backup = asyncio.create_task(asyncio.to_thread(weekly_backup_if_due, weekly_backup_stop)) if had_databases else None
    async def pause_data_writers():
        weekly_backup_stop.set()
        diagnostics_stop.set()
        if weekly_backup is not None:
            await weekly_backup
        await diagnostics_sweep
        await stop_background_worker()

    async def resume_data_writers():
        nonlocal diagnostics_sweep, diagnostics_stop, weekly_backup, weekly_backup_stop
        diagnostics_stop = asyncio.Event()
        diagnostics_sweep = asyncio.create_task(_diagnostics_sweep_loop(diagnostics_stop))
        weekly_backup_stop = threading.Event()
        weekly_backup = asyncio.create_task(asyncio.to_thread(weekly_backup_if_due, weekly_backup_stop)) if had_databases else None
        await start_background_worker()

    data_relocation.pause_background = pause_data_writers
    data_relocation.resume_background = resume_data_writers
    try:
        yield
    finally:
        try:
            data_relocation.pause_background = data_relocation.resume_background = None
            weekly_backup_stop.set()
            sidecar_warmup.cancel()
            cancel_settles()
            await close_chat_sessions()
            if weekly_backup is not None:
                await weekly_backup
            print("Amadeus Backend shutting down, cleaning resources...")
            diagnostics_sweep.cancel()
            await stop_background_worker()
            await asyncio.gather(sidecar_warmup, diagnostics_sweep, return_exceptions=True)
            await tts_manager.close_client()
            await search_service.close()
            await sidecar_supervisor.close()
            from app.services.memory import memory_service
            await memory_service.close()
            from app.services.conversations import conversation_service
            await conversation_service.close()
        finally:
            await close_model_http_clients()

app = FastAPI(title="Amadeus Backend", version="3.0.0", lifespan=lifespan)

allowed_origins = sorted(LOCAL_ORIGINS)

app.add_middleware(DataAvailabilityMiddleware)
app.add_middleware(RelocationMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])

# CORS is added last (outermost), preserving preflight and response headers.
app.add_middleware(LocalAPITokenMiddleware)
app.add_middleware(HTTPOriginGuardMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# Include WebSocket router
app.include_router(auth.router)
app.include_router(data.router)
app.include_router(data_location.router)
app.include_router(diagnostics.router)
app.include_router(chat_ws.router)
app.include_router(history.router)
app.include_router(system_api.router)
app.include_router(voice_ws.router)
app.include_router(providers.router)
app.include_router(conversations.router)
app.include_router(asset_pack.router)
app.include_router(asset_pack_manage.router)
app.include_router(capabilities.router)
app.include_router(voice_output.router)
app.include_router(saved_voices.router)

from app.security.prompt import SYSTEM_PROMPT_BASE as DEFAULT_SYSTEM_PROMPT

in_memory_settings = {
    'sovits_url': config.SOVITS_URL,
    'system_prompt': DEFAULT_SYSTEM_PROMPT,
    'remember_me': True,
    'enable_tts': True,
    'enable_bgm': True,
    'bgm_volume': 0.15
}

class SettingsUpdate(BaseModel):
    api_key: Optional[SecretStr] = None
    sovits_url: Optional[str] = None
    system_prompt: Optional[str] = None
    remember_me: Optional[bool] = None
    enable_tts: Optional[bool] = None
    enable_bgm: Optional[bool] = None
    bgm_volume: Optional[float] = None

@app.get("/api/settings")
async def get_settings():
    return in_memory_settings

@app.post("/api/settings")
async def update_settings(settings: SettingsUpdate):
    update_data = settings.model_dump(exclude_unset=True)
    secret = update_data.pop("api_key", None)
    if secret is not None:
        from app.services.credentials import credential_store

        credential_store.set("deepseek", secret.get_secret_value())
    in_memory_settings.update(update_data)
    return {"status": "success"}

@app.get("/health")
async def health_check():
    return {"status": "ok"}
