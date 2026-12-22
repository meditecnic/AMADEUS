import asyncio

from app.agent_tools import DRAW_SHEET_TOOL_NAME, RECALL_MEMORY_TOOL_NAME
from app.services import sheets
from app.services import turn_tool_orchestrator as orchestrator
from app.services.provider_adapters import ProviderRequestError
from app.services.turn_pipeline.attachments_context import (
    VISION_DEGRADED_NOTICE,
    build_attachment_history,
)
from app.services.web_outbound import WEB_TOOL_NAMES, LookupFailed, TurnOutbound

MAX_TOOL_ROUNDS = 6
CLOSING_RETRIES = 2
# What endpoints answer when a model or its host does not take tools.
_TOOLS_REFUSED = {400, 404, 422}


class TurnRequests:
    """One turn's requests to the model: it answers, or calls tools, sees what came back and goes on."""

    def __init__(self, turn, *, execute_tool_call, get_clean_text_stream, search_service):
        self.turn = turn
        self.provider = turn.turn_provider
        self.get_clean_text_stream = get_clean_text_stream
        self.search_service = search_service
        self.model_history = []
        self.called = []
        self.drawn = []
        self.tools = None
        self.turn_record = None
        self.outbound = TurnOutbound(execute_tool_call, person=[
            str(row.get("content") or "") for row in turn.active_history if row.get("role") == "user"
        ])

    async def send_status(self, **fields) -> None:
        await self.turn.send_queue.put((self.turn.epoch, {
            "type": "status", "dsk": "thinking", "state": "thinking", "tts": "idle", **fields,
        }))

    async def prepare(self):
        message_id = self.turn.user_message_id
        prepared_attachments = await build_attachment_history(
            self.turn.active_history,
            worldline=self.turn.turn_worldline,
            conversation_id=self.turn.conversation_id,
            provider_id=self.provider.provider_id,
            model_id=self.provider.model_id,
            base_url=getattr(self.provider.adapter, "base_url", None),
            fallback_deepseek_key=self.turn.turn_api_key if self.provider.provider_id == "deepseek" else None,
            current_user_message_id=int(message_id) if isinstance(message_id, int) and message_id > 0 else None,
            current_attachment_ids=self.turn.attachment_ids,
            on_ocr_start=lambda: self.send_status(**orchestrator.tool_status_payload("ocr")),
        )
        if prepared_attachments.vision_degraded:
            await self.send_status(notice=VISION_DEGRADED_NOTICE, reason="vision_degraded")
        self.model_history = prepared_attachments.history
        self.turn.current_image_ids = prepared_attachments.current_image_ids
        self.turn_record = orchestrator.TurnExecutionRecord(
            snapshot=orchestrator.snapshot_from_session(self.turn.session, self.provider),
            injected_fact_ids=getattr(self.turn.session, "turn_injected_fact_ids", ()),
        )
        self.turn.session.turn_execution = self.turn_record
        compiled = self.turn.compiled_prompt
        self.tools = orchestrator.turn_tools(
            self.provider,
            web=self.search_service.is_enabled(),
            recall=compiled is not None and not compiled.resident_complete,
        )

    async def generate(self):
        said, emotion, tagged = "", self.turn.session.last_assistant_emotion, False
        rounds = closing_rounds = 0
        while True:
            closing = rounds >= MAX_TOOL_ROUNDS or self.outbound.spent
            closing_rounds += closing
            text, emotion, calls, found, message = await self.ask(emotion, closing)
            said, tagged = said + text, tagged or found
            if not calls or closing_rounds > CLOSING_RETRIES:
                break
            if closing:
                # Some models cannot be told not to call: they hear that the limit is reached and answer then.
                self.outbound.close()
            self.called.append(message)
            self.called.extend(await self.run_calls(message["tool_calls"]))
            rounds += 1
            await self.send_status()
        return said, emotion, tagged

    async def ask(self, emotion, closing):
        try:
            return await self.stream(emotion, closing)
        except ProviderRequestError as exc:
            if self.tools is None or self.called or exc.status_code not in _TOOLS_REFUSED:
                raise
            self.tools = None
            reply = await self.stream(emotion, False)
            orchestrator.remember_without_tools(self.provider)
            return reply

    async def stream(self, emotion, closing):
        message = {}
        text, emotion, calls, found = await self.get_clean_text_stream(
            active_history=self.messages(),
            memory_summary="",
            session=self.turn.session,
            tools=self.tools,
            tool_choice="none" if closing and self.tools else None,
            default_emotion=emotion,
            on_text_delta=self.turn.delivery.submit_text_delta if self.turn.session.protocol_version >= 2 else None,
            provider_snapshot=self.provider,
            before_send=self.recheck_recalls if self.turn_record.recalls else None,
            reply_message=message,
        )
        return text, emotion, calls, found, message

    async def run_calls(self, calls):
        """Answer every call, in order; lookups asked for together run together."""
        answers = await asyncio.gather(*(self.run_call(call) for call in calls))
        return [
            {"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"], **answer}
            for call, answer in zip(calls, answers)
        ]

    async def run_call(self, call) -> dict:
        name = call["function"]["name"]
        arguments = orchestrator.call_arguments(call)
        if name == RECALL_MEMORY_TOOL_NAME:
            await self.send_status(**orchestrator.tool_status_payload(name))
            result = await orchestrator.execute_recall(
                self.turn_record, self.turn.session, self.provider, arguments,
            )
            self.turn_record.recalls.append(result)
            return {"content": result.block, "recall": len(self.turn_record.recalls) - 1}
        if name == DRAW_SHEET_TOOL_NAME:
            return {"content": self.draw(call)}
        if name not in WEB_TOOL_NAMES:
            return {"content": f"Error: Tool {name} not found."}
        try:
            if arguments is None:
                raise LookupFailed("bad_arguments")
            target = self.outbound.reserve(name, arguments)
            await self.send_status(**orchestrator.tool_status_payload(name), query=target)
            return {"content": orchestrator.web_result_text(target, await self.outbound.run(name, target))}
        except LookupFailed as exc:
            if exc.service:
                await self.send_status(tool=name, reason=exc.hint or "lookup_failed")
            return {"content": orchestrator.lookup_failed_text(exc.code)}

    def draw(self, call) -> str:
        said = [str(row.get("content") or "") for row in self.model_history if row.get("role") == "user"]
        try:
            sheet = sheets.draw(orchestrator.call_arguments(call, orchestrator.MAX_SHEET_BYTES), said)
        except sheets.SheetRefused as exc:
            return sheets.not_drawn_text(str(exc))
        self.drawn.append(sheet)
        return sheets.drawn_text(sheet)

    async def recheck_recalls(self, _attempt: int):
        """Send only memories that are still there; the reply credits the ones it was sent."""
        record = self.turn_record
        sent = list(record.sent_recall_fact_ids)
        for index, result in enumerate(record.recalls):
            result = await orchestrator.recheck_recall(record, self.turn.session, self.provider, result)
            record.recalls[index] = result
            sent.extend(
                str(item["fact_id"]) for item in result.ranked_items
                if item.get("fact_id") and item.get("ref") in result.records
            )
        record.sent_recall_fact_ids = tuple(dict.fromkeys(sent))
        return self.messages()

    def messages(self) -> list:
        rows = list(self.model_history)
        for row in self.called:
            if "recall" in row:
                index = row["recall"]
                row = {key: value for key, value in row.items() if key != "recall"}
                row["content"] = self.turn_record.recalls[index].block
            rows.append(row)
        return rows
