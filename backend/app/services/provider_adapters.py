"""Provider adapters that preserve one canonical Persona message envelope."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import aclosing, asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Optional
from weakref import WeakKeyDictionary

import httpx

from app.security.prompt import compression_system_prompt
from app.services.model_catalog import is_commandcode, model_catalog
from app.services.model_usage import usage_call
from app.services.model_headers import model_headers
from app.services.model_response import visible_model_stream, visible_model_text
from app.services.provider_wire import chat_replay, chat_text, shape_chat_tools, with_reasoning_content
from app.services.llm_interface import LLMInterface, build_stream_messages, content_text, fold_tail_reminder
from app.services.reply_ending import MissingKeyError, ReplyCutOff, ReplyEnding, explain_refusal, require_whole


_META_API_BASE_URL = "https://api.meta.ai/v1"
_HTTP_CLIENT_TYPE = httpx.AsyncClient
_model_http_clients: dict[asyncio.AbstractEventLoop, WeakKeyDictionary[object, httpx.AsyncClient]] = {}


_plain_json_models: set[tuple[str, str]] = set()


async def post_completion(client, url: str, *, model: str, json: dict, **options) -> httpx.Response:
    """Retry only an explicit rejection of the JSON option, once per request."""
    config = json.get("generationConfig", json)
    field = next((k for k in ("response_format", "responseMimeType", "text") if k in config), None)
    key = (url, model)
    if field and key in _plain_json_models:
        config.pop(field)
        field = None
    response = await client.post(url, json=json, **options)
    if field and response.status_code in (400, 422):
        detail = response.text.lower()
        if any(term in detail for term in (
            "response_format", "json_object", "json mode", "json_mode", "text.format",
            "responsemimetype", "response_mime_type", "application/json",
        )):
            config.pop(field)
            response = await client.post(url, json=json, **options)
            if response.status_code == 200:
                _plain_json_models.add(key)
    return response


@asynccontextmanager
async def model_http_client(owner, client_type, *, timeout, transport=None):
    # Injected transports and evaluation wrappers own their request lifecycle.
    if client_type is not _HTTP_CLIENT_TYPE or transport is not None:
        options = {"transport": transport} if transport is not None else {}
        async with client_type(timeout=timeout, **options) as client:
            yield client, {}
        return

    loop = asyncio.get_running_loop()
    for previous in tuple(_model_http_clients):
        if previous.is_closed():
            # An HTTP pool must be closed on its owning loop.
            _model_http_clients.pop(previous, None)
    clients = _model_http_clients.setdefault(loop, WeakKeyDictionary())
    client = clients.get(owner)
    if client is None or client.is_closed:
        # Reuse connections without carrying cookies between credentials.
        client = client_type(cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())))
        clients[owner] = client
    yield client, {"timeout": timeout}


async def close_model_http_clients() -> None:
    clients = _model_http_clients.pop(asyncio.get_running_loop(), {})
    await asyncio.gather(*(client.aclose() for client in clients.values() if not client.is_closed))


def _adapter_client(adapter, read_timeout: float = 120.0):
    return model_http_client(
        adapter, httpx.AsyncClient, transport=adapter._transport,
        timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=10.0, pool=5.0),
    )


class ProviderRequestError(RuntimeError):
    """Upstream failure. Its text has no response body, prompt or credential; `ending` has the reason."""

    may_drop_tools = True  # A refusal that may be about the tools is answered with a request without them.
    waits = False  # What runs in the background keeps its place and is not a failure.

    def __init__(self, provider_id: str, status_code: int, body: str = "", key: str | None = None) -> None:
        status_code, self.ending = explain_refusal(status_code, body, key)
        super().__init__(f"{provider_id} request failed with status {status_code}")
        self.provider_id = provider_id
        self.status_code = status_code


# SSE comments keep HTTP reads alive, but do not advance a model request.
PROVIDER_STALL_TIMEOUT_SECONDS = 120.0


class ProviderStallError(RuntimeError):
    """A streaming provider sent no data lines within the progress budget."""

    ending = ReplyEnding("timeout")


async def iter_provider_lines(response: httpx.Response) -> AsyncIterator[str]:
    """Keep adapter parsing intact while bounding waits between SSE data lines."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + PROVIDER_STALL_TIMEOUT_SECONDS
    lines = response.aiter_lines()
    while True:
        try:
            async with asyncio.timeout_at(deadline):
                line = await anext(lines)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            raise ProviderStallError("upstream stream made no progress") from exc
        if line.startswith("data:") and line[5:].strip():
            deadline = loop.time() + PROVIDER_STALL_TIMEOUT_SECONDS
        yield line


def apply_thinking_and_effort(payload: dict[str, Any], effort: str) -> None:
    enabled = effort != "disabled"
    payload["thinking"] = {"type": "enabled" if enabled else "disabled"}
    if enabled and effort != "enabled":
        payload["reasoning_effort"] = effort
        payload.pop("temperature", None)


def _openai_text_models(rows: list, *, chat_completions: bool = False) -> list[dict[str, Any]]:
    # OpenAI's /models also includes products served by other endpoints.
    other_endpoints = (
        "text-embedding-", "whisper-", "tts-", "dall-e-", "omni-moderation-",
        "text-moderation-", "chatgpt-image-", "sora-", "babbage-", "davinci-",
    )
    other_modalities = ("-image-", "-audio", "-realtime", "-transcribe", "-tts", "-live-")
    models = []
    for row in rows:
        model_id = row.get("id") if isinstance(row, dict) else None
        if not isinstance(model_id, str):
            continue
        if model_id.startswith(other_endpoints) or any(part in model_id for part in other_modalities):
            continue
        if chat_completions and model_id.endswith("-healthcare"):
            continue
        models.append(row)
    return models


class OpenAICompatibleAdapter(LLMInterface):
    def __init__(
        self,
        *,
        provider_id: str,
        base_url: str,
        default_model: str,
        message_builder: Callable[..., list[dict]],
        credential_required: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.provider_id = provider_id
        # DeepSeek's published V4.1 encoding renders a system message where it stands.
        self.reads_notes_in_place = provider_id == "deepseek"
        self.base_url = base_url.rstrip("/")
        self.model = default_model
        self._message_builder = message_builder
        self.credential_required = credential_required
        self._transport = transport

    def _headers(self, api_key: str | None) -> dict[str, str]:
        if self.credential_required and not api_key:
            raise MissingKeyError("provider credential is not configured")
        headers = {**model_headers(self.base_url), "Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _apply_thinking(
        self, payload: dict[str, Any], reasoning_effort: str | None, *, auxiliary: bool = False
    ) -> None:
        model = payload["model"]
        meta = model_catalog.metadata_for(self.provider_id, model, self.base_url)
        provider = "commandcode" if is_commandcode(self.base_url) else meta.provider if meta else self.provider_id
        control = model_catalog.control_for(self.provider_id, model, self.base_url)
        if not model_catalog.supports_tools(self.provider_id, model, self.base_url):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
        if "tools" in payload:
            family = "kimi" if provider.startswith(("moonshotai", "kimi-code-plan")) else provider
            payload["tools"] = shape_chat_tools(payload["tools"], family)
            selection = payload.get("tool_choice")
            choice = "tool" if isinstance(selection, dict) else selection
            if meta and meta.tool_choices and choice not in meta.tool_choices:
                payload.pop("tool_choice", None)
            if provider.startswith(("zai", "zhipuai")) and model.startswith(("glm-5.3", "glm-5.4")) and payload.get("stream"):
                payload["tool_stream"] = True
        if meta and meta.temperature is False:
            payload.pop("temperature", None)
        if meta and provider.startswith("minimax") and meta.reasoning_field == "reasoning_content":
            # The official MiniMax Chat API can return M3 reasoning in the text field.
            payload["reasoning_split"] = True
        if control is None:
            return
        if auxiliary:
            effort = control.options[0][0]
        elif control.disable_with_tools and "tools" in payload:
            effort = control.normalize("disabled")
        else:
            effort = control.normalize(reasoning_effort)
        if provider == "deepseek" and "tools" in payload and effort != "disabled":
            payload["messages"] = with_reasoning_content(payload["messages"])
        if control.request_mode == "thinking_and_effort":
            apply_thinking_and_effort(payload, effort)
            if provider.startswith("minimax") and effort == "enabled":
                payload["thinking"]["type"] = "adaptive"
        elif provider == "openrouter":
            payload["reasoning"] = {"effort": effort}
        elif provider == "commandcode":
            if effort != "enabled":
                payload["reasoning_effort"] = "off" if effort == "disabled" else effort
        elif control.request_mode == "openai_reasoning_effort":
            payload["reasoning_effort"] = effort
            if effort != "none" and provider in {"openai", "xai"}:
                payload.pop("temperature", None)
            if provider == "xai":
                for name in ("stop", "frequency_penalty", "presence_penalty"):
                    payload.pop(name, None)

    @visible_model_stream
    async def get_chat_stream(
        self,
        active_history: list,
        memory_summary: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.75,
        tools: Optional[list] = None,
        tool_choice: Optional[str] = None,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        isolated: bool = False,
        max_output_tokens: Optional[int] = None,
    ):
        messages = build_stream_messages(
            self._message_builder,
            active_history,
            memory_summary,
            system_prompt,
            isolated=isolated,
        )
        if not self.reads_notes_in_place:
            # Other compatible backends may hoist or reject a system message
            # in the middle, so the reminder rides inside the last user message.
            messages = fold_tail_reminder(messages)
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
        }
        # Meta's Chat Completions sends a final usage chunk when requested.
        if self.base_url == _META_API_BASE_URL or model_catalog.supports_stream_usage(self.provider_id):
            payload["stream_options"] = {"include_usage": True}
        if max_output_tokens is not None:
            metadata = model_catalog.metadata_for(self.provider_id, payload["model"], self.base_url)
            limit_field = metadata.max_tokens_field if metadata else None
            if limit_field not in {"max_tokens", "max_completion_tokens"}:
                limit_field = "max_completion_tokens" if (
                    metadata and metadata.levels and self.base_url == "https://api.openai.com/v1"
                ) else "max_tokens"
            payload[limit_field] = max_output_tokens
        if tools is not None:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        self._apply_thinking(payload, reasoning_effort)

        async with usage_call(self.provider_id, model or self.model) as usage, _adapter_client(self) as (client, request_options):
            async with client.stream(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self._headers(api_key),
                json=payload,
                **request_options,
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise ProviderRequestError(self.provider_id, response.status_code, response.text, api_key)
                finish_reason = None
                async for line in iter_provider_lines(response):
                    usage.started = True
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        if data == "[DONE]":
                            finish_reason = finish_reason or "stop"
                            break
                        continue
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    usage.observe(chunk)
                    if chunk.get("error"):
                        raise ProviderRequestError(self.provider_id, response.status_code, data, api_key)
                    choices = chunk.get("choices", [])
                    if not choices:
                        continue
                    finish_reason = choices[0].get("finish_reason") or finish_reason
                    delta = choices[0].get("delta", {})
                    content = chat_text(delta.get("content")) or None
                    tool_calls = delta.get("tool_calls")
                    replay = chat_replay(delta)
                    if content or tool_calls or replay:
                        yield {"content": content, "tool_calls": tool_calls, **({"replay": replay} if replay else {})}
                if not isolated:
                    require_whole(finish_reason)

    async def _complete_text(
        self,
        messages: list[dict],
        *,
        api_key: str | None,
        model: str | None,
        temperature: float,
        response_format: dict[str, str] | None = None,
        reasoning_effort: str | None = None,
    ) -> str:
        effective_model = model or self.model
        payload: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            "temperature": temperature,
        }
        self._apply_thinking(payload, reasoning_effort, auxiliary=reasoning_effort is None)
        metadata = model_catalog.metadata_for(self.provider_id, effective_model, self.base_url)
        if response_format is not None and (metadata is None or metadata.structured_output is not False):
            payload["response_format"] = response_format
        async with usage_call(self.provider_id, effective_model) as usage, _adapter_client(self, 30.0) as (client, request_options):
            response = await post_completion(
                client,
                f"{self.base_url}/chat/completions", model=effective_model,
                headers=self._headers(api_key),
                json=payload,
                **request_options,
            )
            usage.started = response.status_code == 200
            usage.observe(response.json() if response.status_code == 200 else {})
        if response.status_code != 200:
            raise ProviderRequestError(self.provider_id, response.status_code)
        data = response.json()
        return visible_model_text(chat_text(data["choices"][0]["message"].get("content")))

    async def complete_json(
        self,
        messages: list[dict],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.1,
        *,
        reasoning_effort: str | None = None,
    ) -> dict:
        raw = await self._complete_text(
            messages,
            api_key=api_key,
            model=model,
            temperature=temperature,
            response_format={"type": "json_object"},
            reasoning_effort=reasoning_effort,
        )
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("provider structured output was not a JSON object")
        return parsed

    async def translate_to_zh(
        self,
        text: str,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        if not text.strip():
            return ""
        # Q87 Slice B PROMPT-ENVELOPE: shared system+user (see _translation_messages).
        return await self._complete_text(
            _translation_messages(text, context=context),
            api_key=api_key,
            model=model,
            temperature=0.3,
        )

    async def translate_batch_to_zh(
        self,
        items: list[tuple[int, str, Optional[str]]],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> dict[int, str]:
        valid = [(item_id, text, emotion) for item_id, text, emotion in items if text.strip()]
        if not valid:
            return {}
        raw = await self._complete_text(
            _batch_translation_messages(valid, context=context),
            api_key=api_key,
            model=model,
            temperature=0.3,
        )
        return _parse_batch_translation(raw, [item_id for item_id, _, _ in valid])

    async def compress_history(
        self,
        history: list,
        api_key: Optional[str] = None,
        old_summary: str = "",
        model: Optional[str] = None,
        identity_mode: str = "okabe",
    ) -> str:
        conversation = "\n".join(
            f"{'ユーザー' if message['role'] == 'user' else '紅莉栖'}: {content_text(message.get('content'))}"
            for message in history
        )
        prompt = ""
        if old_summary:
            prompt += f"【これまでの作業コンテキスト】\n{old_summary}\n\n"
        prompt += f"【追加の会話履歴】\n{conversation}"
        system = compression_system_prompt(identity_mode)
        return await self._complete_text(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            api_key=api_key,
            model=model,
            temperature=0.3,
        )

    async def list_models(
        self,
        api_key: Optional[str] = None,
    ) -> list[str | dict[str, Any]]:
        async with _adapter_client(self, 20.0) as (client, request_options):
            response = await client.get(
                f"{self.base_url}/models",
                headers=self._headers(api_key),
                **request_options,
            )
        if response.status_code != 200:
            raise ProviderRequestError(self.provider_id, response.status_code)
        payload = response.json()
        rows = payload.get("data", []) if isinstance(payload, dict) else []
        if self.base_url == "https://api.openai.com/v1":
            rows = _openai_text_models(rows, chat_completions=True)
        non_chat_prefixes = (
            ("muse-image-", "muse-voice-transcribe-", "sam-") if self.base_url == _META_API_BASE_URL else ()
        )
        return [
            row for row in rows
            if isinstance(row, dict) and isinstance(row.get("id"), str)
            and not row["id"].startswith(non_chat_prefixes)
            and model_catalog.is_chat_model(self.provider_id, row["id"], self.base_url)
        ]


def _translation_messages(
    text: str,
    context: Optional[Mapping[str, Any]] = None,
) -> list[dict]:
    from app.domain.subtitle_glossary_prompt import build_translation_messages

    return build_translation_messages(text, context=context)


def _batch_translation_messages(
    items: list[tuple[int, str, Optional[str]]],
    context: Optional[Mapping[str, Any]] = None,
) -> list[dict]:
    from app.domain.subtitle_glossary_prompt import build_batch_translation_messages

    return build_batch_translation_messages(items, context=context)


def _parse_batch_translation(raw: str, expected_ids: list[int]) -> dict[int, str]:
    from app.domain.subtitle_glossary_prompt import parse_batch_translation_response

    return parse_batch_translation_response(raw, expected_ids)


def _compression_messages(
    history: list, old_summary: str, identity_mode: str = "okabe"
) -> list[dict]:
    conversation = "\n".join(
        f"{'ユーザー' if message['role'] == 'user' else '紅莉栖'}: {content_text(message.get('content'))}"
        for message in history
    )
    prompt = ""
    if old_summary:
        prompt += f"【これまでの作業コンテキスト】\n{old_summary}\n\n"
    prompt += f"【追加の会話履歴】\n{conversation}"
    return [
        {
            "role": "system",
            "content": compression_system_prompt(identity_mode),
        },
        {"role": "user", "content": prompt},
    ]


def _json_object(raw: str) -> dict:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("provider structured output was not a JSON object")
    return parsed


class OpenAIResponsesAdapter(LLMInterface):
    provider_id = "openai"
    base_url = "https://api.openai.com/v1"
    model = "gpt-6-luna"

    def __init__(
        self,
        *,
        message_builder: Callable[..., list[dict]],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._message_builder = message_builder
        self._transport = transport

    @staticmethod
    def _headers(api_key: str | None) -> dict[str, str]:
        if not api_key:
            raise MissingKeyError("OpenAI credential is not configured")
        return {
            **model_headers(),
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _split_instructions(messages: list[dict]) -> tuple[str, list[dict]]:
        instructions = "\n\n".join(
            str(message.get("content", ""))
            for message in messages
            if message.get("role") == "system"
        )
        inputs: list[dict] = []
        for message in messages:
            if message.get("role") == "system":
                continue
            if message.get("response_items"):
                inputs.extend(message["response_items"])
                continue
            raw_content = message.get("content")
            if message.get("role") == "tool":
                inputs.append({
                    "type": "function_call_output", "call_id": message["tool_call_id"], "output": str(raw_content or ""),
                })
            elif isinstance(raw_content, list):
                converted_parts = []
                for part in raw_content:
                    if not isinstance(part, dict):
                        continue
                    part_type = part.get("type")
                    if part_type == "text":
                        converted_parts.append({"type": "input_text", "text": str(part.get("text") or "")})
                    elif part_type == "image_url":
                        url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url")
                        if isinstance(url, str) and url:
                            converted_parts.append({"type": "input_image", "image_url": url})
                    else:
                        converted_parts.append(part)
                inputs.append({**message, "content": converted_parts})
            else:
                inputs.append(message)
        return instructions, inputs

    @staticmethod
    def _tools(tools: list | None) -> list[dict] | None:
        if tools is None:
            return None
        converted = []
        for tool in tools:
            function = tool.get("function", {})
            converted.append(
                {
                    "type": "function",
                    "name": function.get("name"),
                    "description": function.get("description", ""),
                    "parameters": function.get("parameters", {"type": "object"}),
                }
            )
        return converted

    async def get_chat_stream(
        self,
        active_history: list,
        memory_summary: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        tools: Optional[list] = None,
        tool_choice: Optional[str] = None,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        isolated: bool = False,
        max_output_tokens: Optional[int] = None,
    ):
        messages = build_stream_messages(
            self._message_builder,
            active_history,
            memory_summary,
            system_prompt,
            isolated=isolated,
        )
        # _split_instructions moves every system message into instructions.
        instructions, inputs = self._split_instructions(fold_tail_reminder(messages))
        payload: dict[str, Any] = {
            "model": model or self.model,
            "instructions": instructions,
            "input": inputs,
            "stream": True,
        }
        if max_output_tokens is not None:
            payload["max_output_tokens"] = max_output_tokens
        if tools is not None and model_catalog.supports_tools(self.provider_id, payload["model"]):
            payload["tools"] = self._tools(tools)
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        effort = model_catalog.normalize_control(self.provider_id, payload["model"], reasoning_effort)
        if effort is not None:
            payload["reasoning"] = {"effort": effort}

        async with aclosing(self._reply(payload, api_key, whole=not isolated)) as chunks:
            async for chunk in chunks:
                yield chunk

    @asynccontextmanager
    async def _open(self, payload: dict[str, Any], api_key: str | None):
        """Send one streamed request; what it gives is an answer that began well."""
        async with _adapter_client(self) as (client, request_options):
            async with client.stream(
                "POST", f"{self.base_url}/responses", headers=self._headers(api_key), json=payload, **request_options,
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise self._refused(response, response.text, api_key)
                yield response

    def _refused(self, response: httpx.Response, body: str, api_key: str | None) -> ProviderRequestError:
        return ProviderRequestError(self.provider_id, response.status_code, body, api_key)

    def _lines(self, response: httpx.Response, api_key: str | None) -> AsyncIterator[str]:
        return iter_provider_lines(response)

    async def _reply(self, payload: dict[str, Any], api_key: str | None, *, whole: bool):
        async with usage_call(self.provider_id, payload["model"]) as usage:
            async with self._open(payload, api_key) as response:
                finish_reason = None
                async for line in self._lines(response, api_key):
                    usage.started = True
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        finish_reason = finish_reason or "stop"
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    usage.observe(event.get("response", {}))
                    event_type = event.get("type")
                    if event_type in {"response.failed", "error"}:
                        # The failed response repeats the request; only its error is about the failure.
                        error = (event.get("response") or event).get("error") or event
                        raise self._refused(response, json.dumps(error), api_key)
                    if event_type == "response.completed":
                        finish_reason = "stop"
                    elif event_type == "response.incomplete":
                        details = event.get("response", {}).get("incomplete_details") or {}
                        finish_reason = details.get("reason") or "error"
                    elif event_type == "response.output_text.delta" and event.get("delta"):
                        yield {"content": event["delta"], "tool_calls": None}
                    elif event_type == "response.output_item.done" and event.get("item"):
                        yield {"content": None, "tool_calls": None, "replay": {"response_items": [event["item"]]}}
                    elif event_type == "response.output_item.added":
                        item = event.get("item", {})
                        if item.get("type") == "function_call":
                            yield {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "index": event.get("output_index", 0),
                                        "id": item.get("call_id") or item.get("id"),
                                        "call_id": item.get("call_id"),
                                        "item_id": item.get("id"),
                                        "type": "function",
                                        "function": {
                                            "name": item.get("name"),
                                            "arguments": item.get("arguments", ""),
                                        },
                                    }
                                ],
                            }
                    elif event_type == "response.function_call_arguments.delta":
                        yield {
                            "content": None,
                            "tool_calls": [
                                {
                                    "index": event.get("output_index", 0),
                                    "id": event.get("call_id") or event.get("item_id"),
                                    "call_id": event.get("call_id"),
                                    "item_id": event.get("item_id"),
                                    "type": "function",
                                    "function": {
                                        "name": None,
                                        "arguments": event.get("delta", ""),
                                    },
                                }
                            ],
                        }
                if whole:
                    require_whole(finish_reason)

    @staticmethod
    def _output_text(payload: dict) -> str:
        direct = payload.get("output_text")
        if isinstance(direct, str):
            return direct
        parts = []
        for item in payload.get("output", []):
            if item.get("type") == "reasoning":
                continue
            for content in item.get("content", []):
                text = content.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)

    def _text_request(
        self, messages: list[dict], *, model: str | None, json_mode: bool, reasoning_effort: str | None,
    ) -> dict[str, Any]:
        instructions, inputs = self._split_instructions(messages)
        payload: dict[str, Any] = {
            "model": model or self.model,
            "instructions": instructions,
            "input": inputs,
        }
        control = model_catalog.control_for(self.provider_id, payload["model"])
        if control is not None:
            payload["reasoning"] = {"effort": control.normalize(reasoning_effort or "none")}
        if json_mode:
            payload["text"] = {"format": {"type": "json_object"}}
        return payload

    async def _complete_text(
        self,
        messages: list[dict],
        *,
        api_key: str | None,
        model: str | None,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> str:
        payload = self._text_request(messages, model=model, json_mode=json_mode, reasoning_effort=reasoning_effort)
        effective_model = payload["model"]
        async with usage_call(self.provider_id, effective_model) as usage, _adapter_client(self, 30.0) as (client, request_options):
            response = await post_completion(
                client,
                f"{self.base_url}/responses", model=effective_model,
                headers=self._headers(api_key),
                json=payload,
                **request_options,
            )
            usage.started = response.status_code == 200
            usage.observe(response.json() if response.status_code == 200 else {})
        if response.status_code != 200:
            raise ProviderRequestError(self.provider_id, response.status_code)
        return visible_model_text(self._output_text(response.json()))

    async def complete_json(
        self,
        messages: list[dict],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.1,
        *,
        reasoning_effort: str | None = None,
    ) -> dict:
        return _json_object(
            await self._complete_text(
                messages,
                api_key=api_key,
                model=model,
                json_mode=True,
                reasoning_effort=reasoning_effort,
            )
        )

    async def translate_to_zh(
        self,
        text: str,
        api_key=None,
        model=None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        if not text.strip():
            return ""
        return await self._complete_text(
            _translation_messages(text, context=context), api_key=api_key, model=model
        )

    async def translate_batch_to_zh(
        self,
        items: list[tuple[int, str, Optional[str]]],
        api_key=None,
        model=None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> dict[int, str]:
        valid = [(item_id, text, emotion) for item_id, text, emotion in items if text.strip()]
        if not valid:
            return {}
        raw = await self._complete_text(
            _batch_translation_messages(valid, context=context), api_key=api_key, model=model
        )
        return _parse_batch_translation(raw, [item_id for item_id, _, _ in valid])

    async def compress_history(
        self,
        history: list,
        api_key=None,
        old_summary="",
        model=None,
        identity_mode: str = "okabe",
    ) -> str:
        return await self._complete_text(
            _compression_messages(history, old_summary, identity_mode),
            api_key=api_key,
            model=model,
        )

    async def list_models(
        self,
        api_key: Optional[str] = None,
    ) -> list[str | dict[str, Any]]:
        async with _adapter_client(self, 20.0) as (client, request_options):
            response = await client.get(
                f"{self.base_url}/models",
                headers=self._headers(api_key),
                **request_options,
            )
        if response.status_code != 200:
            raise ProviderRequestError(self.provider_id, response.status_code)
        return [
            row for row in _openai_text_models(response.json().get("data", []))
            if model_catalog.is_chat_model(self.provider_id, row["id"])
        ]


class GeminiAdapter(LLMInterface):
    provider_id = "gemini"
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    model = "gemini-4-hydrogen"

    def __init__(
        self,
        *,
        message_builder: Callable[..., list[dict]],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._message_builder = message_builder
        self._transport = transport

    @staticmethod
    def _headers(api_key: str | None) -> dict[str, str]:
        if not api_key:
            raise MissingKeyError("Gemini credential is not configured")
        return {**model_headers(), "x-goog-api-key": api_key, "Content-Type": "application/json"}

    @staticmethod
    def _contents(messages: list[dict]) -> tuple[dict, list[dict]]:
        system_parts = []
        contents = []
        for message in messages:
            role = message.get("role")
            raw_content = message.get("content", "")
            if role == "system":
                system_parts.append(str(raw_content))
                continue
            if role == "tool":
                response = {"name": message["name"], "response": {"result": str(raw_content or "")}}
                if not str(message["tool_call_id"]).startswith("gemini-"):
                    response["id"] = message["tool_call_id"]
                part = {"functionResponse": response}
                # Results of calls made together answer them in one message.
                if contents and "functionResponse" in contents[-1]["parts"][-1]:
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
                continue
            if message.get("gemini_parts"):
                parts = message["gemini_parts"]
            elif isinstance(raw_content, list):
                parts = []
                for part in raw_content:
                    if not isinstance(part, dict):
                        continue
                    part_type = part.get("type")
                    if part_type == "text":
                        parts.append({"text": str(part.get("text") or "")})
                    elif part_type == "image_url":
                        url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("image_url")
                        if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
                            header, b64 = url[5:].split(";base64,", 1)
                            parts.append({"inlineData": {"mimeType": header, "data": b64}})
                if not parts:
                    parts.append({"text": ""})
            else:
                parts = [{"text": str(raw_content)}]
            contents.append(
                {
                    "role": "model" if role == "assistant" else "user",
                    "parts": parts,
                }
            )
        return {"parts": [{"text": "\n\n".join(system_parts)}]}, contents

    @staticmethod
    def _tools(tools: list | None) -> list[dict] | None:
        if tools is None:
            return None
        declarations = []
        for tool in tools:
            function = tool.get("function", {})
            declarations.append(
                {
                    "name": function.get("name"),
                    "description": function.get("description", ""),
                    # `parameters` takes an OpenAPI subset that refuses additionalProperties.
                    "parametersJsonSchema": function.get("parameters", {"type": "object"}),
                }
            )
        return [{"functionDeclarations": declarations}]

    @staticmethod
    def _thinking_config(effort: str) -> dict[str, int | str]:
        # magpie internal/gateway/gemini.go @ 639629c: budgets and levels use separate fields.
        if effort in {"enabled", "disabled"}:
            return {"thinkingBudget": 0 if effort == "disabled" else -1}
        return {"thinkingLevel": effort}

    async def get_chat_stream(
        self,
        active_history: list,
        memory_summary: Optional[str] = None,
        api_key: Optional[str] = None,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        tools: Optional[list] = None,
        tool_choice: Optional[str] = None,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        isolated: bool = False,
        max_output_tokens: Optional[int] = None,
    ):
        messages = build_stream_messages(
            self._message_builder,
            active_history,
            memory_summary,
            system_prompt,
            isolated=isolated,
        )
        # _contents moves every system message into systemInstruction.
        system_instruction, contents = self._contents(fold_tail_reminder(messages))
        effective_model = model_catalog.request_id(self.provider_id, model or self.model)
        payload: dict[str, Any] = {
            "systemInstruction": system_instruction,
            "contents": contents,
            "generationConfig": {},
        }
        if max_output_tokens is not None:
            payload["generationConfig"]["maxOutputTokens"] = max_output_tokens
        effort = model_catalog.normalize_control(self.provider_id, effective_model, reasoning_effort)
        if effort is not None:
            payload["generationConfig"]["thinkingConfig"] = self._thinking_config(effort)
        if tools is not None and model_catalog.supports_tools(self.provider_id, effective_model):
            payload["tools"] = self._tools(tools)
            if tool_choice == "none":
                payload["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
        async with usage_call(self.provider_id, effective_model) as usage, _adapter_client(self) as (client, request_options):
            async with client.stream(
                "POST",
                f"{self.base_url}/models/{effective_model}:streamGenerateContent",
                params={"alt": "sse"},
                headers=self._headers(api_key),
                json=payload,
                **request_options,
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise ProviderRequestError(self.provider_id, response.status_code, response.text, api_key)
                event_seq = 0
                finish_reason = None
                async for line in iter_provider_lines(response):
                    usage.started = True
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    usage.observe(event)
                    if event.get("error"):
                        raise ProviderRequestError(
                            self.provider_id, response.status_code, line[5:].strip(), api_key,
                        )
                    if (event.get("promptFeedback") or {}).get("blockReason"):
                        raise ReplyCutOff(ReplyEnding("refused"))
                    candidates = event.get("candidates", [])
                    if not candidates:
                        continue
                    finish_reason = candidates[0].get("finishReason") or finish_reason
                    from app.services.turn_events import coalesce_gemini_parts

                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts:
                        chunk = coalesce_gemini_parts(parts, stream_seq=event_seq)
                        event_seq += 1
                        yield {**chunk, "replay": {"gemini_parts": parts}}
                if not isolated:
                    require_whole(finish_reason)

    @staticmethod
    def _response_text(payload: dict) -> str:
        parts = payload.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        return "".join(
            part.get("text", "") for part in parts if isinstance(part, dict) and not part.get("thought")
        )

    async def _complete_text(
        self,
        messages: list[dict],
        *,
        api_key: str | None,
        model: str | None,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> str:
        effective_model = model_catalog.request_id(self.provider_id, model or self.model)
        system_instruction, contents = self._contents(messages)
        config: dict[str, Any] = {}
        control = model_catalog.control_for(self.provider_id, effective_model)
        if control is not None:
            effort = control.normalize(reasoning_effort) if reasoning_effort else control.options[0][0]
            config["thinkingConfig"] = self._thinking_config(effort)
        if json_mode:
            config["responseMimeType"] = "application/json"
        async with usage_call(self.provider_id, effective_model) as usage, _adapter_client(self, 30.0) as (client, request_options):
            response = await post_completion(
                client,
                f"{self.base_url}/models/{effective_model}:generateContent", model=effective_model,
                headers=self._headers(api_key),
                json={
                    "systemInstruction": system_instruction,
                    "contents": contents,
                    "generationConfig": config,
                },
                **request_options,
            )
            usage.started = response.status_code == 200
            usage.observe(response.json() if response.status_code == 200 else {})
        if response.status_code != 200:
            raise ProviderRequestError(self.provider_id, response.status_code)
        return visible_model_text(self._response_text(response.json()))

    async def complete_json(
        self,
        messages: list[dict],
        api_key=None,
        model=None,
        temperature=0.1,
        *,
        reasoning_effort: str | None = None,
    ) -> dict:
        return _json_object(
            await self._complete_text(
                messages,
                api_key=api_key,
                model=model,
                json_mode=True,
                reasoning_effort=reasoning_effort,
            )
        )

    async def translate_to_zh(
        self,
        text: str,
        api_key=None,
        model=None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        if not text.strip():
            return ""
        return await self._complete_text(
            _translation_messages(text, context=context), api_key=api_key, model=model
        )

    async def translate_batch_to_zh(
        self,
        items: list[tuple[int, str, Optional[str]]],
        api_key=None,
        model=None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> dict[int, str]:
        valid = [(item_id, text, emotion) for item_id, text, emotion in items if text.strip()]
        if not valid:
            return {}
        raw = await self._complete_text(
            _batch_translation_messages(valid, context=context), api_key=api_key, model=model
        )
        return _parse_batch_translation(raw, [item_id for item_id, _, _ in valid])

    async def compress_history(
        self,
        history: list,
        api_key=None,
        old_summary="",
        model=None,
        identity_mode: str = "okabe",
    ) -> str:
        return await self._complete_text(
            _compression_messages(history, old_summary, identity_mode),
            api_key=api_key,
            model=model,
        )

    async def list_models(
        self,
        api_key: Optional[str] = None,
    ) -> list[str | dict[str, Any]]:
        models = []
        seen_tokens: set[str] = set()
        params = {}
        headers = self._headers(api_key)
        async with asyncio.timeout(20.0), _adapter_client(self, 20.0) as (client, request_options):
            while True:
                response = await client.get(
                    f"{self.base_url}/models", headers=headers, params=params, **request_options,
                )
                if response.status_code != 200:
                    raise ProviderRequestError(self.provider_id, response.status_code)
                page = response.json()
                for row in page.get("models", []):
                    if not isinstance(row, dict):
                        continue
                    name = row.get("name")
                    methods = row.get("supportedGenerationMethods", [])
                    if not isinstance(name, str) or not isinstance(methods, list) or "generateContent" not in methods:
                        continue
                    model_id = name.removeprefix("models/")
                    if model_catalog.is_chat_model(self.provider_id, model_id):
                        models.append({
                            "id": model_id,
                            "display_name": row.get("displayName"),
                            "context_window": row.get("inputTokenLimit"),
                            "max_output_tokens": row.get("outputTokenLimit"),
                            "supported_generation_methods": methods,
                        })
                token = page.get("nextPageToken")
                if not token:
                    break
                if not isinstance(token, str) or token in seen_tokens:
                    raise ValueError("invalid Gemini model page token")
                seen_tokens.add(token)
                params = {"pageToken": token}
        return models
