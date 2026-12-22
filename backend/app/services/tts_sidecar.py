from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

import httpx

from app.db import get_data_root

VOICE_MODEL_FILE = "voice-pack/voice-model.json"


def _voice_model() -> tuple[str, str]:
    """The two weight files: named by the environment, or imported on the sound page."""
    gpt = os.getenv("SOVITS_GPT_WEIGHTS", "").strip()
    sovits = os.getenv("SOVITS_SOVITS_WEIGHTS", "").strip()
    if gpt or sovits:
        return gpt, sovits
    try:
        saved = json.loads((get_data_root() / VOICE_MODEL_FILE).read_text(encoding="utf-8"))
        return str(saved["gpt"]), str(saved["sovits"])
    except (OSError, ValueError, KeyError, TypeError):
        return "", ""


@dataclass(slots=True)
class SidecarState:
    status: str = "not_probed"
    url: str | None = None
    managed: bool = False
    error: str | None = None


class SidecarSupervisor:
    STARTUP_COOLDOWN_SECONDS = 60.0

    def __init__(self):
        self.state = SidecarState()
        self.process: asyncio.subprocess.Process | None = None
        self._weights_ready_url: str | None = None
        self._availability_lock = asyncio.Lock()
        self._last_start_failure: float | None = None
        self._warmup_task: asyncio.Task[SidecarState] | None = None

    @staticmethod
    def _command_args(command: str, port: int) -> list[str]:
        return [part.replace("{port}", str(port)) for part in shlex.split(command)]

    @staticmethod
    def _weight_load_succeeded(response: httpx.Response) -> bool:
        if response.status_code != 200:
            return False
        try:
            return response.json().get("message") == "success"
        except (ValueError, AttributeError, TypeError):
            return False

    async def _load_configured_weights(self, url: str) -> bool:
        gpt_weights, sovits_weights = _voice_model()
        if not gpt_weights and not sovits_weights:
            return True
        if not gpt_weights or not sovits_weights:
            return False
        if self._weights_ready_url == url:
            return True
        try:
            async with httpx.AsyncClient(timeout=180.0, trust_env=False) as client:
                gpt_response = await client.get(
                    f"{url}/set_gpt_weights",
                    params={"weights_path": gpt_weights},
                )
                if not self._weight_load_succeeded(gpt_response):
                    return False
                sovits_response = await client.get(
                    f"{url}/set_sovits_weights",
                    params={"weights_path": sovits_weights},
                )
                if not self._weight_load_succeeded(sovits_response):
                    return False
        except Exception:
            return False
        self._weights_ready_url = url
        return True

    def start_background_warmup(
        self,
        on_ready: Callable[[SidecarState], None] | None = None,
    ) -> asyncio.Task[SidecarState]:
        """Start or reuse the shared startup sidecar warmup task."""
        existing = self._warmup_task
        if (
            existing is not None
            and not existing.done()
            and existing.get_loop() is asyncio.get_running_loop()
        ):
            return existing

        async def _run() -> SidecarState:
            try:
                state = await self.ensure_available()
                if on_ready is not None:
                    on_ready(state)
                return state
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger(__name__).debug("Background TTS sidecar probe failed", exc_info=True)
                return self.state
            finally:
                if self._warmup_task is task:
                    self._warmup_task = None

        task = asyncio.create_task(_run())
        self._warmup_task = task
        return task

    async def wait_for_warmup(self) -> SidecarState:
        """Await an in-flight startup warmup without starting a new probe.

        Uses ``asyncio.shield`` so cancelling a TTS caller does not cancel the
        shared warmup task.
        """
        task = self._warmup_task
        if (
            task is not None
            and not task.done()
            and task.get_loop() is asyncio.get_running_loop()
        ):
            await asyncio.shield(task)
        return self.state

    async def ensure_available(self) -> SidecarState:
        async with self._availability_lock:
            if self.state.status == "ready":
                return self.state
            return await self._ensure_available()

    async def _ensure_available(self) -> SidecarState:
        command = os.getenv("SOVITS_SIDECAR_COMMAND", "").strip()
        working_directory = os.getenv("SOVITS_SIDECAR_CWD", "").strip() or None
        ports = range(9880, 9891) if command else (9880,)
        in_cooldown = (
            self._last_start_failure is not None
            and monotonic() - self._last_start_failure < self.STARTUP_COOLDOWN_SECONDS
        )
        started_process = False
        for port in ports:
            url = f"http://127.0.0.1:{port}"
            if await self._compatible(url):
                if not await self._load_configured_weights(url):
                    if started_process:
                        self._last_start_failure = monotonic()
                    self.state = SidecarState(
                        "degraded", url, False, "configured GPT-SoVITS weights failed to load"
                    )
                    return self.state
                self.state = SidecarState("ready", url, False, None)
                self._last_start_failure = None
                return self.state
            if port == 9880 and await self._occupied(url):
                continue
            if not command or in_cooldown:
                continue
            env = dict(os.environ, SOVITS_PORT=str(port), PYTHONIOENCODING="utf-8")
            creationflags = 0x08000000 if os.name == "nt" else 0
            self.process = await asyncio.create_subprocess_exec(
                *self._command_args(command, port),
                env=env,
                cwd=working_directory,
                creationflags=creationflags,
            )
            started_process = True
            # Cold CUDA/model initialization can take well over 30 seconds on
            # this V2Pro build. Keep the probe bounded, but allow two minutes
            # before terminating a still-running child.
            for _ in range(480):
                await asyncio.sleep(0.25)
                if self.process.returncode is not None:
                    break
                if await self._compatible(url):
                    if await self._load_configured_weights(url):
                        self.state = SidecarState("ready", url, True, None)
                        self._last_start_failure = None
                        return self.state
                    break
            if self.process.returncode is None:
                self.process.terminate()
                await self.process.wait()
        if started_process:
            self._last_start_failure = monotonic()
        self.state = SidecarState("degraded", None, False, "no compatible GPT-SoVITS endpoint on ports 9880-9890")
        return self.state

    def forget(self) -> None:
        """Look at the service again, and load the voice model into it again."""
        self.state = SidecarState()
        self._weights_ready_url = None

    async def check(self, url: str | None) -> str | None:
        """Why the voice service at `url` cannot be used, or None when it can."""
        await self.health()
        if url is None or url == self.state.url:
            if self.state.status == "ready":
                return None
            return "model_not_loaded" if self.state.url else "service_off"
        if not await self._compatible(url):
            return "service_off"
        return None if await self._load_configured_weights(url) else "model_not_loaded"

    async def _compatible(self, url: str) -> bool:
        try:
            # Local sidecar discovery must never inherit a system proxy.
            async with httpx.AsyncClient(timeout=0.6, trust_env=False) as client:
                response = await client.get(f"{url}/openapi.json")
                return response.status_code == 200 and "/tts" in response.text
        except Exception:
            return False

    async def _occupied(self, url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=0.4, trust_env=False) as client:
                await client.get(url)
            return True
        except httpx.HTTPStatusError:
            return True
        except Exception:
            return False

    async def health(self) -> dict[str, object]:
        # A user may start the external GPT-SoVITS API after Amadeus.  A
        # one-shot startup probe would otherwise leave the application
        # permanently marked as degraded until it is restarted.
        if (
            self.state.status == "ready"
            and self.state.url
            and not await self._compatible(self.state.url)
        ):
            self.state = SidecarState("not_probed", None, False, "sidecar stopped")
            self._weights_ready_url = None
        if self.state.status != "ready":
            await self.ensure_available()
        return {"ok": self.state.status == "ready", "status": self.state.status, "url": self.state.url, "managed": self.state.managed, "error": self.state.error}

    async def close(self) -> None:
        if self.process and self.process.returncode is None:
            self.process.terminate()
            await self.process.wait()


sidecar_supervisor = SidecarSupervisor()
