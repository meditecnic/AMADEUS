import asyncio
import time

from app import config
from app.agent_tools import DRAW_SHEET_TOOL_NAME, RECALL_MEMORY_TOOL_NAME
from app.models import user_message_times
from app.services import attachments, old_chats, one_page, sheets
from app.services import turn_tool_orchestrator as orchestrator
from app.services.conversation_slots import registry
from app.services.memory_v11.deleted_sources import forgotten_lines
from app.services.prompt_compiler import drop_deleted_memories, recompile_without_tools
from app.services.provider_adapters import ProviderRequestError
from app.services.reply_cut import LastReply, Started, with_cuts
from app.services.reply_ending import ReplyEnding, ending_of
from app.services.turn_pipeline.attachments_context import (
    VISION_DEGRADED_NOTICE,
    build_attachment_history,
)
from app.services.turn_pipeline.model_request import (
    PROVIDER_FAILURES,
    RequestTooLongToShrinkError,
    reply_broke_off,
)
from app.services.web_outbound import WEB_TOOL_NAMES, LookupFailed, TurnOutbound

MAX_TOOL_ROUNDS = 6
CLOSING_RETRIES = 2
MAX_TOO_LONG_RETRIES = 4
# One look back takes at most this part of what a request may hold.
LOOK_BACK_SHARE = 12
# Seconds between two looks at a sheet that is still being written.
DRAWING_INTERVAL = 0.1
# What endpoints answer when a model or its host does not take tools, and when a request is too long.
_TOOLS_REFUSED = {400, 404, 422}
# What they answer when it is the request itself they will not take; the same pictures would be turned down again.
_REQUEST_REFUSED = {400, 413, 415, 422, 500}
_TOO_LONG = {400, 413, 422}
HISTORY_TRIMMED_NOTICE = "这段对话太长，最早的部分这次没带上。"


def _words(content) -> str:
    """The text of a message, without its pictures."""
    if isinstance(content, list):
        return "\n\n".join(part["text"] for part in content if part.get("type") == "text")
    return str(content or "")


class TurnRequests:
    """One turn's requests to the model: it answers, or calls tools, sees what came back and goes on."""

    def __init__(self, turn, *, execute_tool_call, get_clean_text_stream, search_service):
        self.turn = turn
        self.provider = turn.turn_provider
        self.get_clean_text_stream = get_clean_text_stream
        self.search_service = search_service
        self.model_history = []
        self.left_out: set[int] = set()
        self.called = []
        self.drawing: dict[str, dict] = {}
        self.shown: list = []
        self.next_look = 0.0
        self.first_number: int | None = None
        self.tools = None
        self.ending: ReplyEnding | None = None
        self.looking_back = asyncio.Lock()
        self.turn_record: orchestrator.TurnExecutionRecord
        self.page: one_page.Page | None = None
        self.outbound = TurnOutbound(execute_tool_call, person=[
            str(row.get("content") or "") for row in turn.active_history if row.get("role") == "user"
        ])
        self.last_reply: LastReply | None = None
        self.started: list[Started] = []
        turn.started, turn.lookups = self.started, self.outbound.lookups

    async def send_status(self, **fields) -> None:
        await self.turn.send_queue.put((self.turn.epoch, {
            "type": "status", "dsk": "thinking", "state": "thinking", "tts": "idle", **fields,
        }))

    async def forgotten(self) -> set[int]:
        """The lines a deleted memory came from. What is being asked now always goes along."""
        turn = self.turn
        lines = await forgotten_lines(
            turn.turn_worldline, turn.session.session_id, turn.session.identity_mode, turn.conversation_id)
        return lines - {turn.user_message_id}

    def in_view(self) -> list:
        return [row for row in self.turn.active_history if row.get("id") not in self.left_out]

    def take_up_last_reply(self) -> None:
        """The reply the person broke into. Its lookups go on in this turn, and so do their sources."""
        slot = registry.get(
            self.turn.turn_worldline, self.turn.session.session_id, self.turn.conversation_id,
        )
        self.last_reply = reply = slot.last_reply if slot is not None else None
        if reply is not None and reply.unused_lookups and any(
            row.get("id") == reply.message_id for row in self.in_view()
        ):
            self.outbound.take_up(reply.lookups)
            self.started.extend(reply.unused_lookups)
            self.turn.sources = self.outbound.sources()

    async def load_history(self):
        message_id = self.turn.user_message_id
        drawn = await sheets.with_drawn_sheets(
            self.in_view(), self.turn.turn_worldline, self.turn.conversation_id,
        )
        prepared_attachments = await build_attachment_history(
            with_cuts(drawn, self.last_reply),
            worldline=self.turn.turn_worldline,
            conversation_id=self.turn.conversation_id,
            provider_id=self.provider.provider_id,
            model_id=self.provider.model_id,
            base_url=getattr(self.provider.adapter, "base_url", None),
            current_user_message_id=int(message_id) if isinstance(message_id, int) and message_id > 0 else None,
            current_attachment_ids=self.turn.attachment_ids,
        )
        self.model_history = prepared_attachments.history
        return prepared_attachments

    async def prepare(self):
        self.left_out = await self.forgotten()
        self.take_up_last_reply()
        prepared_attachments = await self.load_history()
        if prepared_attachments.vision_degraded:
            await self.send_status(notice=VISION_DEGRADED_NOTICE, reason="vision_degraded")
        self.turn.session.turn_message_times = await user_message_times(
            self.turn.session.session_id, self.turn.turn_worldline, self.turn.conversation_id,
        )
        self.turn.offered_image_ids = prepared_attachments.offered_image_ids
        await self.note_offered(self.provider.provider_id)
        self.turn_record = orchestrator.TurnExecutionRecord(
            snapshot=orchestrator.snapshot_from_session(self.turn.session, self.provider),
            injected_fact_ids=self.turn.session.turn_injected_fact_ids,
            facts_complete=self.turn.compiled_prompt is not None and self.turn.compiled_prompt.resident_complete,
            look_back_budget=min(
                old_chats.RESULT_BUDGET, orchestrator.effective_request_budget(self.provider)[0] // LOOK_BACK_SHARE),
            in_view_from=min((row["id"] for row in self.turn.active_history if row.get("id")), default=None),
        )
        self.turn.session.turn_execution = self.turn_record
        self.page = await self.turn.page if self.turn.page is not None else None
        compiled = self.turn.compiled_prompt
        has_active_sheet = bool(self.turn.drawn) or any(
            sheets.SHOWN_AGAIN_HEADER in _words(row.get("content"))
            for row in self.model_history
            if row.get("role") == "user"
        )
        current_user_text = str(getattr(self.turn, "user_msg", "") or "") or next(
            (_words(row.get("content")) for row in reversed(self.turn.active_history) if row.get("role") == "user"),
            "",
        )
        inject_sheet = orchestrator.should_inject_sheet_tool(
            current_user_text,
            has_active_sheet=has_active_sheet,
            has_attachments=prepared_attachments.current_has_attachments or prepared_attachments.has_external_data,
        )
        self.tools = orchestrator.turn_tools(
            self.provider,
            web=self.search_service.is_enabled(),
            recall=compiled is not None and compiled.can_look_back,
            sheet=inject_sheet,
        )

    async def note_offered(self, provider_id: str | None) -> None:
        if self.turn.offered_image_ids:
            await attachments.offer(
                self.turn.turn_worldline, self.turn.conversation_id, self.turn.offered_image_ids, provider_id,
            )

    async def generate(self):
        try:
            return await self.answer()
        except ProviderRequestError as exc:
            if exc.status_code in _REQUEST_REFUSED:
                await self.note_offered(None)
            raise

    async def answer(self):
        said, emotion, tagged = "", self.turn.session.last_assistant_emotion, False
        rounds = closing_rounds = 0
        broke_off: list[ReplyEnding] = []
        reply_broke_off.set(broke_off)
        while True:
            closing = rounds >= MAX_TOOL_ROUNDS or self.outbound.spent
            closing_rounds += closing
            try:
                text, emotion, calls, found, message = await self.ask(emotion, closing)
            except PROVIDER_FAILURES as exc:
                last = self.turn.delivery.last_said()
                if last is None:
                    raise
                # What she already said stands, and the reply ends there.
                self.ending = ending_of(exc)
                return said or last.text, last.emotion, tagged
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
        if broke_off:
            self.ending = broke_off[-1]
        elif not (text.strip() or self.turn.drawn):
            self.ending = ReplyEnding("empty")
        return said, emotion, tagged

    async def ask(self, emotion, closing):
        try:
            reply = await self.stream(emotion, closing)
        except ProviderRequestError as exc:
            refusal = exc
        else:
            if self.tools is not None:
                orchestrator.tools_taken(self.provider, True)
            return reply
        explicit_too_long = refusal.status_code == 413 or refusal.ending.reason == "too_long"
        ambiguous_too_long = (
            refusal.status_code in _TOO_LONG
            and orchestrator.may_be_too_long(self.provider, self.turn_record.request_tokens)
        )
        is_too_long = explicit_too_long or ambiguous_too_long
        offered = (
            self.tools is not None and not self.called
            and refusal.status_code in _TOOLS_REFUSED and refusal.may_drop_tools
        )
        if is_too_long:
            reply = await self._retry_too_long(
                emotion, closing, stop_on_ambiguous_400=offered and not explicit_too_long,
            )
            if reply is not None:
                return reply
        if offered:
            tools = self.tools
            self.tools = None
            recompile_without_tools(self.turn.session)
            self.turn_record.dropped_history_messages = 0
            try:
                reply = await self.stream(emotion, closing)
            except ProviderRequestError as exc:
                retry_too_long = (
                    exc.status_code == 413
                    or exc.ending.reason == "too_long"
                    or (
                        exc.status_code in _TOO_LONG
                        and orchestrator.may_be_too_long(self.provider, self.turn_record.request_tokens)
                    )
                )
                if retry_too_long:
                    retry_reply = await self._retry_too_long(emotion, closing)
                    if retry_reply is not None:
                        orchestrator.tools_taken(self.provider, False)
                        return retry_reply
                self.tools = tools
                raise exc
            orchestrator.tools_taken(self.provider, False)
            return reply
        raise refusal

    async def _retry_too_long(self, emotion, closing, *, stop_on_ambiguous_400: bool = False):
        """Iteratively trim wire payload strictly below the rejected size; never resend an over-limit payload."""
        unknown_window = orchestrator.may_be_too_long(self.provider, self.turn_record.request_tokens)
        rejected = max(1, int(self.turn_record.request_tokens))
        answered = False
        try:
            for _ in range(MAX_TOO_LONG_RETRIES):
                if unknown_window and rejected > config.SMALL_WINDOW_INPUT_BUDGET:
                    target = min(config.SMALL_WINDOW_INPUT_BUDGET, max(1024, int(rejected * 0.7)))
                else:
                    target = max(512, int(rejected * 0.7))
                if target >= rejected:
                    target = rejected - 1
                if target < 512:
                    break
                self.turn_record.budget_override = target
                self.turn_record.emergency_trim = True
                self.turn_record.rejected_wire_tokens = rejected
                self.turn_record.dropped_history_messages = 0
                try:
                    reply = await self.stream(emotion, closing)
                    answered = True
                    if unknown_window and target <= config.SMALL_WINDOW_INPUT_BUDGET:
                        orchestrator.set_small_window(self.provider, True)
                    return reply
                except RequestTooLongToShrinkError:
                    return None
                except ProviderRequestError as exc:
                    if exc.status_code == 413 or exc.ending.reason == "too_long":
                        rejected = min(rejected - 1, max(1, int(self.turn_record.request_tokens)))
                        continue
                    if exc.status_code in _TOO_LONG and unknown_window:
                        if stop_on_ambiguous_400:
                            return None
                        rejected = min(rejected - 1, max(1, int(self.turn_record.request_tokens)))
                        continue
                    raise
        finally:
            self.turn_record.budget_override = None
            self.turn_record.emergency_trim = False
            self.turn_record.rejected_wire_tokens = None
            if unknown_window and not answered:
                orchestrator.set_small_window(self.provider, False)
        return None

    async def stream(self, emotion, closing):
        message = {}
        self.drawing = {}
        text, emotion, calls, found = await self.get_clean_text_stream(
            active_history=self.messages(),
            memory_summary="",
            session=self.turn.session,
            tools=self.tools,
            tool_choice="none" if closing and self.tools else None,
            default_emotion=emotion,
            on_text_delta=self.turn.delivery.submit_text_delta,
            provider_snapshot=self.provider,
            before_send=self.recheck_memories,
            reply_message=message,
            on_tool_calls=self.watch_drawing,
        )
        if not calls:
            await self.show_sheets([])
        await self.tell_trimming()
        return text, emotion, calls, found, message

    async def tell_trimming(self) -> None:
        """Say once per conversation that the model no longer gets all of it."""
        told = self.turn.session.trimming_told
        if self.turn_record.dropped_history_messages and self.turn.conversation_id not in told:
            told.add(self.turn.conversation_id)
            await self.send_status(notice=HISTORY_TRIMMED_NOTICE, reason="history_trimmed")

    async def run_calls(self, calls):
        """Answer every call, in order; lookups asked for together run together."""
        answers = await asyncio.gather(*(self.run_call(call) for call in calls))
        await self.show_sheets([])
        return [
            {"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"], **answer}
            for call, answer in zip(calls, answers)
        ]

    async def run_call(self, call) -> dict:
        name = call["function"]["name"]
        arguments = orchestrator.call_arguments(call)
        if name == RECALL_MEMORY_TOOL_NAME:
            await self.send_status(**orchestrator.tool_status_payload(name))
            # Only that she looked is remembered: what she found may be deleted before it is said again.
            looking = Started("looking back at your old talks")
            self.started.append(looking)
            # One at a time: each look counts towards the limit and skips what the ones before it showed.
            async with self.looking_back:
                result = await orchestrator.execute_recall(
                    self.turn_record, self.turn.session, self.provider, arguments,
                )
                self.turn_record.recalls.append(result)
                looking.result = ""
                if result.borrowed:
                    self.turn.borrowed = True
                return {"content": result.text, "recall": len(self.turn_record.recalls) - 1}
        if name == DRAW_SHEET_TOOL_NAME:
            return {"content": self.draw(call)}
        if name not in WEB_TOOL_NAMES:
            return {"content": f"Error: Tool {name} not found."}
        started = None
        try:
            if arguments is None:
                raise LookupFailed("bad_arguments")
            target = self.outbound.reserve(name, arguments)
            started = Started(f"looking up 「{target}」" if name == "web_search" else f"opening {target}")
            self.started.append(started)
            await self.send_status(**orchestrator.tool_status_payload(name), query=target)
            found = await self.outbound.run(name, target)
            self.turn.sources = self.outbound.sources()
            started.result = orchestrator.web_result_text(target, found)
            return {"content": started.result}
        except LookupFailed as exc:
            if started is not None:
                started.result = orchestrator.lookup_failed_text(exc.code)
            if exc.service:
                await self.send_status(tool=name, reason=exc.hint or "lookup_failed")
            return {"content": orchestrator.lookup_failed_text(exc.code)}

    def draw(self, call) -> str:
        said = [_words(row.get("content")) for row in self.model_history if row.get("role") == "user"]
        try:
            sheet = sheets.draw(orchestrator.call_arguments(call, orchestrator.MAX_SHEET_BYTES), said)
        except sheets.SheetRefused as exc:
            return sheets.not_drawn_text(str(exc))
        self.turn.drawn.append({"id": self.drawing.get(call["id"], {}).get("id") or sheets.new_id(), **sheet})
        return sheets.drawn_text(sheet)

    async def watch_drawing(self, calls) -> None:
        """Show each sheet while the model is still writing it."""
        if time.monotonic() < self.next_look:
            return
        self.next_look = time.monotonic() + DRAWING_INTERVAL
        for call_id, call in calls.items():
            if call["function"]["name"] != DRAW_SHEET_TOOL_NAME:
                continue
            if not self.drawing:
                await self.send_status(tool=DRAW_SHEET_TOOL_NAME)
            known = self.drawing.setdefault(call_id, {"id": sheets.new_id()})
            known.update(sheets.written_so_far(call["function"]["arguments"]) or {})
        await self.show_sheets([sheet for sheet in self.drawing.values() if "text" in sheet])

    async def show_sheets(self, unfinished: list) -> None:
        turn = self.turn
        now = [*turn.drawn, *unfinished]
        if now == self.shown or turn.delivery.segment_pipeline is None or (
            turn.session.turn is not None and turn.session.turn.replacement
        ):
            return
        if self.first_number is None:
            self.first_number = await sheets.last_number(turn.turn_worldline, turn.conversation_id) + 1
        self.shown = [dict(sheet) for sheet in now]
        await turn.send_queue.put((turn.epoch, {
            "type": "turn.sheets", "conversation_id": turn.conversation_id, "turn_id": turn.turn_id,
            "generation": turn.delivery.segment_pipeline.identity.generation,
            "sheets": [{**sheet, "no": number} for number, sheet in enumerate(self.shown, self.first_number)],
        }))

    def handed_over(self) -> list[dict]:
        """What the reply leaves beside its words: the sheets she drew, then where the words may come from."""
        return [*self.turn.drawn, *self.turn.origins()]

    async def recheck_memories(self, _attempt: int):
        """Send only memories that are still there; the reply credits the ones it was sent."""
        await drop_deleted_memories(self.turn.session)
        forgotten = await self.forgotten()
        if not forgotten <= self.left_out:
            self.left_out = forgotten
            await self.load_history()
        record = self.turn_record
        session = self.turn.session
        session.turn_page, borrowed = await one_page.render(orchestrator.recall_scope(record), self.page)
        self.turn.borrowed = self.turn.borrowed or borrowed
        sent = list(record.sent_recall_fact_ids)
        for index, result in enumerate(record.recalls):
            result = await orchestrator.recheck_recall(record, session, self.provider, result)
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
                row["content"] = self.turn_record.recalls[index].text
            rows.append(row)
        return rows
