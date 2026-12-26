"""The one ChatGPT account whose plan the provider `chatgpt` uses: signing in, staying signed in, signing out.

The rest of the product sees a connection id where other providers have a key. The id says which sign-in a request
belongs to and stays the same while tokens come and go; the token itself is asked for right before a request leaves.
A request of an earlier sign-in is refused here, so it can never be paid by the account that came after it.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
import uuid
import webbrowser
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit

from app.db import get_data_root
from app.security.sealed_file import RecordInMemory, SealedFile, UnreadableRecord
from app.services import chatgpt_oauth as oauth
from app.services.chatgpt_oauth import RefreshDelayed, RefreshOver, SignInFailed, Tokens
from app.services.credentials import WINDOWS_CREDENTIAL_STORE_CONSTRUCTED, credential_store
from app.services.data_relocation import run_in_thread

logger = logging.getLogger(__name__)

PROVIDER_ID = "chatgpt"
SIGN_IN_TIMEOUT_SECONDS = 600
REFRESH_AHEAD_SECONDS = 300
REFRESH_RETRY_SECONDS = 30
_MAX_REQUEST_BYTES = 16384


class AlreadySignedIn(Exception):
    pass


class SignInOver(Exception):
    """There is no usable sign-in; the person has to do it again."""


class AccountChanged(Exception):
    """The request belongs to a sign-in that has ended."""


@dataclass(slots=True)
class _Record:
    """What is kept on the disk, sealed. The host and the client outlive a sign-out, the tokens do not."""

    host_id: str
    client_id: str | None = None
    subject: str | None = None
    email: str | None = None
    declined: bool = False
    connection: str | None = None
    since: str | None = None  # when this account took the place of another one
    tokens: Tokens | None = None
    leaving: dict[str, str] | None = None  # signed out here, not yet at OpenAI

    @classmethod
    def new(cls) -> _Record:
        return cls(host_id=f"urn:uuid:{uuid.uuid4()}")


@dataclass(slots=True, eq=False)
class _Waiting:
    attempt: oauth.Attempt
    answer: asyncio.Future[dict[str, str]]
    outcome: asyncio.Future[str | None]
    abandoned: threading.Event = field(default_factory=threading.Event)
    server: asyncio.Server | None = None
    task: asyncio.Task[None] | None = None


class ChatGPTAccount:
    def __init__(self, store: SealedFile | RecordInMemory) -> None:
        self._store = store
        self.current: str | None = None
        self._since: datetime | None = None
        self._problem: str | None = None
        self._waiting: _Waiting | None = None
        self._one_at_a_time = asyncio.Lock()
        self._reads: set[tuple[str, asyncio.Timeout, asyncio.AbstractEventLoop]] = set()
        # Renewed tokens that could not be stored. The old refresh token is spent, so these must not be lost.
        self._unsaved: tuple[str, Tokens] | None = None
        self._refresh_after = 0.0

    # The record. Every method with "locked" in its name expects the caller to hold the lock of the store.

    def _load_locked(self) -> _Record | None:
        raw = self._store.read()
        if raw is None:
            return None
        try:
            tokens = raw.pop("tokens")
            record = _Record(**raw, tokens=Tokens(**{**tokens, "scopes": tuple(tokens["scopes"])}) if tokens else None)
        except (KeyError, TypeError) as exc:
            raise UnreadableRecord(type(exc).__name__) from None
        if self._unsaved is not None and self._unsaved[0] == record.connection:
            record.tokens = self._unsaved[1]
        return record

    def _save_locked(self, record: _Record) -> None:
        self._store.write(asdict(record))
        self._unsaved = None

    def _load_or_new_locked(self) -> _Record:
        try:
            return self._load_locked() or _Record.new()
        except UnreadableRecord:
            return _Record.new()

    def _use(self, record: _Record | None) -> None:
        """What the product may use from here on. Answers that are still coming in for another sign-in stop."""
        connection = record.connection if record else None
        if record is not None and record.since is not None:
            self._since = datetime.fromisoformat(record.since)
        self.current = connection
        if connection is None:
            credential_store.delete(PROVIDER_ID)
        else:
            credential_store.set(PROVIDER_ID, connection)
        for owner, limit, loop in list(self._reads):
            if owner != connection:
                loop.call_soon_threadsafe(_expire, limit)

    # Requests

    def came_after(self, moment: str) -> bool:
        """Whether this account took the place of the one that work of that moment was meant for."""
        return self._since is not None and datetime.fromisoformat(moment) < self._since

    async def access_token(self, connection: str | None, *, rejected: str | None = None) -> str:
        """The token of this sign-in, renewed when it is about to end or was just `rejected`."""
        return await run_in_thread(self._access_token, connection, rejected)

    def _access_token(self, connection: str | None, rejected: str | None) -> str:
        with self._store.locked():
            try:
                record = self._load_locked()
            except UnreadableRecord:
                raise SignInOver from None
            if record is None or connection is None or record.connection != connection:
                self._use(record)
                raise AccountChanged
            tokens = record.tokens
            if tokens is None:
                raise SignInOver
            now = time.time()
            # A clock that was turned back says nothing about the age of the token.
            alive = tokens.saved_at - oauth.CLOCK_LEEWAY_SECONDS <= now < tokens.expires_at
            wanted = rejected == tokens.access or not alive or now >= tokens.expires_at - REFRESH_AHEAD_SECONDS
            too_early = alive and rejected is None and tokens.not_before is not None and now < tokens.not_before
            waiting = alive and rejected is None and time.monotonic() < self._refresh_after
            if not wanted or too_early or waiting:
                if self._unsaved is not None:
                    self._keep_locked(record)
                return tokens.access
            try:
                with oauth.http_client() as client:
                    record.tokens = oauth.refresh(client, record.client_id or "", tokens)
                    if oauth.PLAN_SCOPE not in record.tokens.scopes:
                        logger.warning("chatgpt sign-in no longer covers the plan")
                        oauth.revoke(client, record.client_id or "", record.tokens.refresh, waits=())
                        record.tokens, record.declined = None, True
            except RefreshOver as over:
                logger.warning("chatgpt sign-in ended")
                record.tokens = None
                if over.forget_client:
                    record.client_id = None
                self._unsaved = None
                self._save_locked(record)
                raise SignInOver from None
            except RefreshDelayed as delayed:
                logger.warning("chatgpt token not renewed (%s)", delayed)
                self._refresh_after = time.monotonic() + REFRESH_RETRY_SECONDS
                if alive and rejected is None:
                    return tokens.access
                if delayed.refused:
                    raise SignInOver from None
                raise
            if record.tokens is None:
                self._unsaved = None
                self._save_locked(record)
                raise SignInOver
            self._unsaved = (connection, record.tokens)
            self._keep_locked(record)
            return record.tokens.access

    def _keep_locked(self, record: _Record) -> None:
        try:
            self._save_locked(record)
        except OSError as exc:
            logger.error("chatgpt sign-in not stored (%s)", type(exc).__name__)

    @asynccontextmanager
    async def reading(self, connection: str | None):
        """Wait for something of this sign-in; when the sign-in ends first, that is over at once."""
        if connection is None or self.current != connection:
            raise AccountChanged
        try:
            async with asyncio.timeout(None) as limit:
                entry = (connection, limit, asyncio.get_running_loop())
                self._reads.add(entry)
                try:
                    yield
                finally:
                    self._reads.discard(entry)
        except TimeoutError:
            if self.current != connection:
                raise AccountChanged from None
            raise

    # Signing in and out

    async def status(self) -> dict[str, object]:
        return await run_in_thread(self._status)

    def _status(self) -> dict[str, object]:
        # Before the record, so that an attempt that ends meanwhile is looked at once more and not taken for none.
        waiting = self._waiting is not None
        problem = None if waiting else self._problem
        try:
            with self._store.locked():
                record = self._load_locked()
        except UnreadableRecord:
            record, problem = None, problem or "storage"
        if waiting:
            state = "waiting"
        elif record is None or record.connection is None:
            state = "signed_out"
        elif record.tokens is None:
            state, problem = "sign_in_again", problem or ("plan_not_allowed" if record.declined else "ended")
        else:
            state = "connected"
        return {
            "state": state,
            "email": record.email if record else None,
            "known": bool(record and record.client_id),
            "problem": problem,
        }

    async def sign_in(self, *, another: bool, then: Callable[[], Awaitable[None]]) -> None:
        """Open the browser and return; `then` runs once the account is connected."""
        async with self._one_at_a_time:
            await self._stop_waiting()
            try:
                host_id, client_id, ask_again = await run_in_thread(self._prepare, another)
                listener = _listener()
            except OSError as exc:
                logger.error("chatgpt sign-in not started (%s)", type(exc).__name__)
                self._problem = "storage"
                return
            loop = asyncio.get_running_loop()
            waiting = _Waiting(
                oauth.Attempt(host_id, listener.getsockname()[1], client_id, ask_again),
                loop.create_future(), loop.create_future(),
            )
            waiting.server = await asyncio.start_server(
                lambda reader, writer: _answer_browser(waiting, reader, writer), sock=listener, limit=_MAX_REQUEST_BYTES,
            )
            self._problem = None
            self._waiting = waiting
            waiting.task = asyncio.create_task(self._wait(waiting, then))

    def _prepare(self, another: bool) -> tuple[str, str | None, bool]:
        with self._store.locked():
            record = self._load_or_new_locked()
            if record.tokens is not None:
                raise AlreadySignedIn
            self._save_locked(record)  # OpenAI knows this computer by the host id, so it is kept before it is used.
            return record.host_id, None if another else record.client_id, record.declined and not another

    async def _wait(self, waiting: _Waiting, then: Callable[[], Awaitable[None]]) -> None:
        problem: str | None = None
        try:
            if not await asyncio.to_thread(webbrowser.open, waiting.attempt.url()):
                raise SignInFailed("browser")
            async with asyncio.timeout(SIGN_IN_TIMEOUT_SECONDS):
                answer = await waiting.answer
            client_id, code = waiting.attempt.grant(answer)
            await run_in_thread(self._complete, waiting, client_id, code)
            waiting.outcome.set_result(None)
            await then()
        except TimeoutError:
            problem = "timeout"
        except SignInFailed as failed:
            problem = failed.problem
        except Exception as exc:
            # Type only: the text could repeat what was sent or received.
            logger.error("chatgpt sign-in failed (%s)", type(exc).__name__)
            problem = None if waiting.outcome.done() else "storage" if isinstance(exc, OSError) else "rejected"
        finally:
            if not waiting.outcome.done():
                waiting.outcome.set_result(problem or "rejected")
            if waiting.server is not None:
                waiting.server.close()
            if self._waiting is waiting:
                self._problem = problem  # First: whoever sees no attempt any more also sees how it ended.
                self._waiting = None

    def _complete(self, waiting: _Waiting, client_id: str, code: str) -> None:
        attempt = waiting.attempt
        with oauth.http_client() as client:
            # First what can fail for reasons of its own: a code works only once.
            keys = oauth.signing_keys(client)
            tokens, id_token = oauth.exchange(client, attempt, client_id, code)
            try:
                who = oauth.verified_identity(
                    id_token, keys, client_id=client_id, nonce=attempt.nonce, access_token=tokens.access,
                )
                with self._store.locked():
                    self._accept_locked(waiting, client_id, who, tokens)
            except Exception:
                if tokens.refresh:
                    oauth.revoke(client, client_id, tokens.refresh, waits=())
                raise

    def _accept_locked(self, waiting: _Waiting, client_id: str, who: oauth.Identity, tokens: Tokens) -> None:
        record = self._load_or_new_locked()
        returning = waiting.attempt.client_id is not None
        if waiting.abandoned.is_set() or record.tokens is not None:
            raise SignInFailed("rejected")
        if returning and (record.client_id, record.subject) != (client_id, who.subject):
            raise SignInFailed("different_account")
        if record.subject is not None and (record.client_id, record.subject) != (client_id, who.subject):
            record.since = datetime.now(UTC).isoformat()
        record.client_id, record.subject, record.email = client_id, who.subject, who.email
        record.declined = oauth.PLAN_SCOPE not in tokens.scopes or not tokens.refresh
        if record.declined:
            if not returning:
                record.connection = None
            self._save_locked(record)
            self._use(record)
            raise SignInFailed("plan_not_allowed")
        if not returning or record.connection is None:
            record.connection = f"{PROVIDER_ID}-{uuid.uuid4()}"
        record.tokens = tokens
        self._save_locked(record)
        self._refresh_after = 0.0
        self._use(record)

    async def cancel_sign_in(self) -> None:
        async with self._one_at_a_time:
            await self._stop_waiting()
            self._problem = None

    async def _stop_waiting(self) -> None:
        waiting = self._waiting
        if waiting is None or waiting.task is None:
            return
        waiting.abandoned.set()
        waiting.task.cancel()
        await asyncio.gather(waiting.task, return_exceptions=True)
        if self._waiting is waiting:  # Cancelled before it ran.
            self._waiting = None
            if waiting.server is not None:
                waiting.server.close()

    async def sign_out(self) -> None:
        async with self._one_at_a_time:
            await self._stop_waiting()
            self._use(None)
            try:
                await run_in_thread(self._leave)
                self._problem = None if await run_in_thread(self.finish_leaving) else "not_revoked"
            except OSError as exc:
                logger.error("chatgpt sign-out not stored (%s)", type(exc).__name__)
                self._problem = "storage"

    def _leave(self) -> None:
        with self._store.locked():
            record = self._load_or_new_locked()
            if record.tokens is not None and record.client_id is not None:
                record.leaving = {"client_id": record.client_id, "refresh": record.tokens.refresh}
            record.connection = record.tokens = None
            self._save_locked(record)

    def finish_leaving(self) -> bool:
        """Tell OpenAI about a sign-out, also one that the app was closed in the middle of. Whether it confirmed."""
        with self._store.locked():
            leaving = self._load_or_new_locked().leaving
        if leaving is None:
            return True
        with oauth.http_client() as client:
            confirmed = oauth.revoke(client, leaving["client_id"], leaving["refresh"])
        with self._store.locked():
            record = self._load_or_new_locked()
            if record.leaving == leaving:
                record.leaving = None
                self._save_locked(record)
        return confirmed

    def restore(self) -> None:
        """At the start: the key slot follows the record, whatever the last run left there."""
        try:
            with self._store.locked():
                record = self._load_locked()
        except (UnreadableRecord, OSError) as exc:
            logger.error("chatgpt sign-in not read (%s)", type(exc).__name__)
            record = None
        self._use(record)

    def secrets(self) -> list[str]:
        """For the support archive, which must not repeat them."""
        try:
            with self._store.locked():
                record = self._load_locked()
        except (UnreadableRecord, OSError):
            return []
        if record is None:
            return []
        tokens = (record.tokens.access, record.tokens.refresh) if record.tokens else ()
        leaving = (record.leaving or {}).values()
        return [value for value in (*tokens, *leaving, record.email, record.subject, record.client_id) if value]


def _expire(limit: asyncio.Timeout) -> None:
    try:
        limit.reschedule(asyncio.get_running_loop().time())
    except RuntimeError:
        pass  # It ended by itself a moment ago.


def _listener() -> socket.socket:
    """A port on this computer that no other program can share or take over."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        listener.bind(("127.0.0.1", 0))
    except OSError:
        listener.close()
        raise
    return listener


_PAGE = (
    '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Amadeus</title>'
    '<body style="font:16px/1.8 system-ui;margin:20vh auto;max-width:28em;padding:0 1em">{}</body></html>'
)
_CONNECTED = _PAGE.format("<p>连上了。这一页可以关掉，回到 Amadeus 吧。</p>")
_NOT_CONNECTED = _PAGE.format("<p>没有连上。回到 Amadeus 看看是怎么回事。</p>")
_NOTHING_HERE = _PAGE.format("<p>这里没有内容。</p>")


async def _answer_browser(waiting: _Waiting, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Take the one answer that carries the state of this attempt. Anything else neither ends nor disturbs it."""
    status, page = "404 Not Found", _NOTHING_HERE
    try:
        async with asyncio.timeout(10):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
        answer = _callback(head, waiting.attempt.port)
        if answer is not None and waiting.attempt.is_answered_by(answer):
            if not waiting.answer.done():
                waiting.answer.set_result(answer)
            problem = await asyncio.shield(waiting.outcome)
            status, page = ("200 OK", _CONNECTED) if problem is None else ("400 Bad Request", _NOT_CONNECTED)
    except (TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        pass
    body = page.encode()
    try:
        writer.write((
            f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\n"
            "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'\r\n"
            "Connection: close\r\n\r\n"
        ).encode() + body)
        await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


def _callback(head: str, port: int) -> dict[str, str] | None:
    """The parameters of a request to the callback, or None for any other request."""
    request, *lines = head.split("\r\n")
    method, target, _version = request.split(" ")
    hosts = [line.partition(":")[2].strip() for line in lines if line.lower().startswith("host:")]
    address = urlsplit(target)
    if method != "GET" or hosts != [f"127.0.0.1:{port}"] or address.path != oauth.CALLBACK_PATH:
        return None
    pairs = parse_qsl(address.query, keep_blank_values=True, max_num_fields=20)
    answer = dict(pairs)
    return answer if len(answer) == len(pairs) else None


chatgpt_account = ChatGPTAccount(
    SealedFile(lambda: get_data_root() / "auth" / "chatgpt.bin")
    if WINDOWS_CREDENTIAL_STORE_CONSTRUCTED else RecordInMemory()
)
