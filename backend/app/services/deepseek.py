from collections.abc import Mapping
import json
import httpx
from typing import Any, Optional
from app import config
from app.services.llm_interface import LLMInterface, build_stream_messages, content_text
from app.services.model_catalog import model_catalog
from app.services.model_usage import usage_call
from app.services.model_headers import model_headers
from app.services.model_response import visible_model_text
from app.services.persona_bible import persona_bible
from app.services.provider_wire import chat_replay, chat_text, shape_chat_tools, with_reasoning_content
from app.services.provider_adapters import (
    ProviderRequestError,
    apply_thinking_and_effort,
    iter_provider_lines,
    model_http_client,
    post_completion,
)
from app.services.reply_ending import MissingKeyError, require_whole


class DeepSeekTranslationError(RuntimeError):
    """Translation request failure with a retry-relevant HTTP status only."""

    def __init__(self, status_code: int | None = None) -> None:
        super().__init__("translation_unavailable")
        self.status_code = status_code


def build_chat_payload(
    *,
    model: str,
    messages: list[dict],
    temperature: float | None,
    tools: Optional[list],
    tool_choice,
    reasoning_effort: Optional[str],
    max_output_tokens: Optional[int] = None,
) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": temperature if temperature is not None else 0.75,
    }
    if max_output_tokens is not None:
        payload["max_tokens"] = max_output_tokens

    effort = model_catalog.normalize_control("deepseek", model, reasoning_effort)
    if effort is not None:
        apply_thinking_and_effort(payload, effort)
    if tools is not None and model_catalog.supports_tools("deepseek", model):
        payload["tools"] = shape_chat_tools(tools, "deepseek")
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if effort != "disabled":
            payload["messages"] = with_reasoning_content(messages)

    return payload


class DeepSeekService(LLMInterface):
    reads_notes_in_place = True

    def __init__(self):
        self.api_key = ""
        self.model = config.DEEPSEEK_MODEL  # defaults to catalog preferred request ID
        self.base_url = "https://api.deepseek.com"

        self._system_prompt = self._load_system_prompt()

    def _load_system_prompt(self) -> str:
        from app.security.prompt import SYSTEM_PROMPT_BASE

        return SYSTEM_PROMPT_BASE

    def _load_anchor_clause(self, identity_mode: str = "okabe") -> str:
        # Default okabe for legacy; chat path usually already has full Bible in system_prompt.
        return persona_bible.render_provider_anchor(identity_mode)

    def get_anchored_system_prompt(
        self,
        base_prompt: Optional[str] = None,
        identity_mode: str = "okabe",
    ) -> str:
        prompt = base_prompt if base_prompt is not None else self._system_prompt
        if "【わたしについて】" in prompt and "[EMO:" in prompt:
            return prompt.strip()
        if "PERSONA BIBLE v1 (canonical runtime persona)" in prompt:
            # Full Bible already carries mode rules from compile; output contract only.
            anchor = persona_bible.render_output_anchor()
        else:
            # S3c: product default base (_system_prompt / SYSTEM_PROMPT_BASE) is okabe
            # text; re-resolve by mode so self does not get okabe frame + self anchor.
            # Custom bases are left unchanged (resolve_system_prompt_base contract).
            from app.security.prompt import resolve_system_prompt_base

            prompt = resolve_system_prompt_base(prompt, identity_mode)
            anchor = self._load_anchor_clause(identity_mode)
        return prompt.strip() + "\n" + anchor.strip()

    def build_persona_messages(
        self,
        active_history: list,
        memory_summary: Optional[str] = None,
        system_prompt: Optional[str] = None,
        identity_mode: str = "okabe",
    ) -> list[dict]:
        """Build the canonical persona/history envelope shared by all providers.

        Tone examples live inside the compiled system prompt; the real history
        follows exactly once.
        """
        messages = [
            {
                "role": "system",
                "content": self.get_anchored_system_prompt(
                    system_prompt, identity_mode=identity_mode
                ),
            }
        ]
        if memory_summary:
            messages.append(
                {
                    "role": "system",
                    "content": f"これまでの会話の記憶要約：{memory_summary}",
                }
            )
        messages.extend(active_history)
        return messages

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
        """
        Assemble messages and yield chunks from DeepSeek Chat Completion API.
        """
        effective_api_key = api_key or self.api_key
        if not effective_api_key:
            raise MissingKeyError("DEEPSEEK_API_KEY is not configured.")

        messages = build_stream_messages(
            self.build_persona_messages,
            active_history,
            memory_summary,
            system_prompt,
            isolated=isolated,
        )
        
        headers = {
            **model_headers(),
            "Authorization": f"Bearer {effective_api_key}",
            "Content-Type": "application/json"
        }
        
        effective_model = model or self.model
        payload = build_chat_payload(
            model=effective_model,
            messages=messages,
            temperature=temperature,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
            max_output_tokens=max_output_tokens,
        )
        
        sys_content = messages[0]["content"] if messages else ""
        has_emo = "[EMO:" in sys_content
        print(
            "[DeepSeek] request prepared "
            f"messages={len(messages)} tools={tools is not None} "
            f"emotion_contract={has_emo} system_chars={len(sys_content)}",
            flush=True,
        )
        
        timeout = httpx.Timeout(connect=15.0, read=120.0, write=10.0, pool=5.0)
        async with usage_call("deepseek", model or self.model) as usage, model_http_client(
            self, httpx.AsyncClient, timeout=timeout,
        ) as (client, request_options):
            async with client.stream(
                "POST", f"{self.base_url}/chat/completions", json=payload, headers=headers,
                **request_options,
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise ProviderRequestError("deepseek", response.status_code, response.text, effective_api_key)

                finish_reason = None
                async for line in iter_provider_lines(response):
                    usage.started = True
                    if not line:
                        continue
                    if line.startswith("data: "):
                        data_str = line[6:]
                        if data_str.strip() == "[DONE]":
                            finish_reason = finish_reason or "stop"
                            break
                        try:
                            chunk_data = json.loads(data_str)
                            usage.observe(chunk_data)
                            if chunk_data.get("error"):
                                raise ProviderRequestError(
                                    "deepseek", response.status_code, data_str, effective_api_key,
                                )
                            if "choices" in chunk_data and len(chunk_data["choices"]) > 0:
                                finish_reason = chunk_data["choices"][0].get("finish_reason") or finish_reason
                                delta = chunk_data["choices"][0].get("delta", {})
                                content = chat_text(delta.get("content")) or None
                                tool_calls = delta.get("tool_calls")
                                replay = chat_replay(delta)
                                if content or tool_calls or replay:
                                    yield {"content": content, "tool_calls": tool_calls, **({"replay": replay} if replay else {})}
                        except json.JSONDecodeError:
                            continue
                if not isolated:
                    require_whole(finish_reason)

    async def compress_history(
        self,
        history: list,
        api_key: Optional[str] = None,
        old_summary: str = "",
        model: Optional[str] = None,
        identity_mode: str = "okabe",
    ) -> str:
        """
        Asynchronously call DeepSeek to compress older history into ONE compact
        Japanese working-continuity line (D38 short-term contract).
        """
        effective_api_key = api_key or self.api_key
        if not effective_api_key:
            print("[DeepSeek] API Key not configured; skipping history compression.")
            return ""

        from app.security.prompt import compression_system_prompt

        conversation_text = ""
        for msg in history:
            role = "ユーザー" if msg["role"] == "user" else "紅莉栖"
            conversation_text += f"{role}: {content_text(msg.get('content'))}\n"

        system_prompt = compression_system_prompt(identity_mode)

        prompt = ""
        if old_summary:
            prompt += f"【これまでの作業コンテキスト】\n{old_summary}\n\n"
        prompt += f"【追加の会話履歴】\n{conversation_text}"
        
        headers = {
            **model_headers(),
            "Authorization": f"Bearer {effective_api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.3
        }
        if model_catalog.control_for("deepseek", payload["model"]) is not None:
            apply_thinking_and_effort(payload, "disabled")
        
        async with usage_call("deepseek", model or self.model) as usage, model_http_client(
            self, httpx.AsyncClient, timeout=60.0,
        ) as (client, request_options):
            try:
                response = await client.post(
                    f"{self.base_url}/chat/completions", json=payload, headers=headers, **request_options,
                )
                usage.started = response.status_code == 200
                response.raise_for_status()
                result = response.json()
                usage.observe(result)
                return visible_model_text(result["choices"][0]["message"]["content"])
            except Exception as e:
                print(f"[DeepSeek] Failed to compress history: {type(e).__name__}")
                return ""

    async def _post_translation_messages(
        self,
        messages: list[dict[str, str]],
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ) -> str:
        effective_api_key = api_key or self.api_key
        if not effective_api_key:
            print("[DeepSeek] API Key not configured; skipping translation.", flush=True)
            return ""
        headers = {
            **model_headers(),
            "Authorization": f"Bearer {effective_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": 0.3,
        }
        if model_catalog.control_for("deepseek", payload["model"]) is not None:
            apply_thinking_and_effort(payload, "disabled")

        async with usage_call("deepseek", model or self.model) as usage, model_http_client(
            self, httpx.AsyncClient, timeout=15.0,
        ) as (client, request_options):
            try:
                response = await client.post(
                    f"{self.base_url}/chat/completions", json=payload, headers=headers, **request_options,
                )
                usage.started = response.status_code == 200
                response.raise_for_status()
                result = response.json()
                usage.observe(result)
                return visible_model_text(result["choices"][0]["message"]["content"])
            except (httpx.TimeoutException, httpx.NetworkError) as e:
                print(f"[DeepSeek] Translation failed: {type(e).__name__}", flush=True)
                raise ConnectionError("translation_unavailable") from e
            except httpx.HTTPStatusError as e:
                print(f"[DeepSeek] Translation failed: {type(e).__name__}", flush=True)
                raise DeepSeekTranslationError(e.response.status_code) from e
            except Exception as e:
                print(f"[DeepSeek] Translation failed: {type(e).__name__}", flush=True)
                raise RuntimeError("translation_unavailable") from e

    async def translate_to_zh(
        self,
        text: str,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """
        Translate Japanese response (without emo tag) to Chinese.
        """
        if not text.strip():
            return ""

        from app.domain.subtitle_glossary_prompt import build_translation_messages

        # Q87 Slice B PROMPT-ENVELOPE: system (guards+glossary) + user (<source>).
        messages = build_translation_messages(text, context=context)
        return await self._post_translation_messages(messages, api_key=api_key, model=model)

    async def translate_batch_to_zh(
        self,
        items: list[tuple[int, str, Optional[str]]],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> dict[int, str]:
        """Translate multiple Japanese segments in one completion."""
        valid = [(item_id, text, emotion) for item_id, text, emotion in items if text.strip()]
        if not valid:
            return {}

        from app.domain.subtitle_glossary_prompt import (
            build_batch_translation_messages,
            parse_batch_translation_response,
        )

        messages = build_batch_translation_messages(valid, context=context)
        raw = await self._post_translation_messages(messages, api_key=api_key, model=model)
        return parse_batch_translation_response(raw, [item_id for item_id, _, _ in valid])

    async def complete_json(
        self,
        messages: list[dict],
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.1,
        *,
        reasoning_effort: Optional[str] = None,
    ) -> dict:
        effective_api_key = api_key or self.api_key
        if not effective_api_key:
            raise ValueError("DeepSeek credential is not configured")
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if reasoning_effort is None:
            effort = "disabled" if model_catalog.control_for("deepseek", payload["model"]) else None
        else:
            effort = model_catalog.normalize_control("deepseek", payload["model"], reasoning_effort)
        if effort is not None:
            apply_thinking_and_effort(payload, effort)
        headers = {
            **model_headers(),
            "Authorization": f"Bearer {effective_api_key}",
            "Content-Type": "application/json",
        }
        async with usage_call("deepseek", model or self.model) as usage, model_http_client(
            self, httpx.AsyncClient, timeout=30.0,
        ) as (client, request_options):
            response = await post_completion(
                client, f"{self.base_url}/chat/completions", model=payload["model"],
                headers=headers,
                json=payload,
                **request_options,
            )
            usage.started = response.status_code == 200
            response.raise_for_status()
            result = response.json()
            usage.observe(result)
            raw = visible_model_text(result["choices"][0]["message"]["content"])
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0]
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("provider structured output was not a JSON object")
        return result

    async def list_models(
        self,
        api_key: Optional[str] = None,
    ) -> list[str | dict]:
        effective_api_key = api_key or self.api_key
        if not effective_api_key:
            raise ValueError("DeepSeek credential is not configured")
        headers = {**model_headers(), "Authorization": f"Bearer {effective_api_key}"}
        async with model_http_client(
            self, httpx.AsyncClient, timeout=httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
        ) as (client, request_options):
            response = await client.get(f"{self.base_url}/models", headers=headers, **request_options)
        if response.status_code != 200:
            raise ProviderRequestError("deepseek", response.status_code)
        payload = response.json()
        rows = payload.get("data", []) if isinstance(payload, dict) else []
        return [
            row
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        ]
