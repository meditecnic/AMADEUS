import asyncio
import time

from app.agent_tools import (
    DRAW_SHEET_TOOL_NAME, ESTIMATE_TOOL_NAMES, OPEN_ESTIMATE_TOOL_NAME, READ_SHEET_TOOL_NAME, RECALL_MEMORY_TOOL_NAME,
)
from app.models import user_message_times
from app.services import attachments, estimates, old_chats, one_page, sheets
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
from app.services.turn_pipeline.model_request import PROVIDER_FAILURES, is_grounded, reply_broke_off
from app.services.turn_tool_orchestrator import effective_request_budget
from app.services.web_outbound import WEB_TOOL_NAMES, LookupFailed, TurnOutbound

MAX_TOOL_ROUNDS = 6
# With fewer tokens than this to a request, what she remembers of the person goes before a sheet to play on.
ROOM_TO_PLAY = 16000
CLOSING_RETRIES = 2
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
        self.at_the_desk = asyncio.Lock()
        self.turn_record: orchestrator.TurnExecutionRecord
        self.page: one_page.Page | None = None
        self.outbound = TurnOutbound(execute_tool_call, person=[
            str(row.get("content") or "") for row in turn.active_history if row.get("role") == "user"
        ])
        self.last_reply: LastReply | None = None
        self.started: list[Started] = []
        turn.started, turn.lookups = self.started, self.outbound.lookups

    @property
    def replaced(self) -> int | None:
        """The reply this one is written in place of."""
        queued = self.turn.session.turn
        return queued.replacement.reply_id if queued is not None and queued.replacement else None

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
        worldline, conversation_id = self.turn.turn_worldline, self.turn.conversation_id
        if isinstance(message_id, int) and self.replaced is None:
            await estimates.take_along(worldline, conversation_id, message_id)
        drawn = await sheets.with_drawn_sheets(
            await estimates.with_notes(self.in_view(), worldline, conversation_id), worldline, conversation_id,
        )
        prepared_attachments = await build_attachment_history(
            with_cuts(drawn, self.last_reply),
            worldline=worldline,
            conversation_id=conversation_id,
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
        self.tools = orchestrator.turn_tools(
            self.provider,
            web=self.search_service.is_enabled(),
            recall=compiled is not None and compiled.can_look_back,
            drawn=await sheets.any_drawn(self.turn.turn_worldline, self.turn.conversation_id),
            play=effective_request_budget(self.provider)[0] >= ROOM_TO_PLAY,
            laid=bool(await estimates.on_desk(self.turn.turn_worldline, self.turn.conversation_id)),
            today=f"{self.turn.session.turn_now_local:%Y-%m-%d (%A)}" if is_grounded(self.turn.session) else "",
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
        long = refusal.status_code in _TOO_LONG and orchestrator.may_be_too_long(
            self.provider, self.turn_record.request_tokens,
        )
        offered = (
            self.tools is not None and not self.called
            and refusal.status_code in _TOOLS_REFUSED and refusal.may_drop_tools
        )
        # A refusal does not say which of the two it was, so only what then gets an answer is remembered.
        tools = self.tools
        for shorter, toolless in ((True, False), (False, True), (True, True)):
            if (shorter and not long) or (toolless and not offered):
                continue
            self.tools = None if toolless else tools
            if toolless:
                recompile_without_tools(self.turn.session)
            self.turn_record.dropped_history_messages = 0
            if long:
                orchestrator.set_small_window(self.provider, shorter)
            answered = False
            try:
                reply = await self.stream(emotion, closing)
                answered = True
            except ProviderRequestError as exc:
                if exc.status_code not in _TOOLS_REFUSED | _TOO_LONG:
                    raise
                refusal = exc
                continue
            finally:
                if long and not answered:
                    orchestrator.set_small_window(self.provider, False)
            if toolless:
                orchestrator.tools_taken(self.provider, False)
            return reply
        raise refusal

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
        if name == READ_SHEET_TOOL_NAME:
            return {"content": await sheets.read_again(
                self.turn.turn_worldline, self.turn.conversation_id, (arguments or {}).get("no"),
            )}
        if name in ESTIMATE_TOOL_NAMES:
            # One at a time: what one writes is there for the next.
            async with self.at_the_desk:
                return {"content": await self.estimate(name, arguments)}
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

    async def estimate(self, name: str, asked: dict | None) -> str:
        turn = self.turn
        desk = await estimates.on_desk(turn.turn_worldline, turn.conversation_id, without_reply=self.replaced)
        try:
            if asked is None:
                raise estimates.MoveRefused("bad_line")
            there = next((one for one in desk if one["no"] == asked.get("sheet")), None)
            if there is None and (asked.get("sheet") is not None or name != OPEN_ESTIMATE_TOOL_NAME):
                raise estimates.MoveRefused("no_sheet")
            lies = estimates.lay(estimates.told(there["moves"])) if there else None
            at = estimates.next_time(there["moves"] if there else [])
            if name == OPEN_ESTIMATE_TOOL_NAME:
                if lies is not None and lies.formula:
                    raise estimates.MoveRefused("already_laid")
                moves = estimates.her_frame(asked, at, lies)
            else:
                if lies is None or not lies.formula:
                    raise estimates.MoveRefused("still_blank")
                moves = estimates.her_changes(lies, asked, at)
        except estimates.MoveRefused as refused:
            return estimates.refused_text(str(refused))
        there = there or {"id": estimates.new_id(), "no": await self.next_number(), "moves": []}
        item = next((sheet for sheet in turn.drawn if sheet.get("estimate_id") == there["id"]), None)
        if item is None:
            title = next((move["question"] for move in [*there["moves"], *moves] if move["act"] == "open"), "")
            item = {"id": sheets.new_id(), "kind": estimates.KIND, "no": there["no"], "title": title, "estimate_id": there["id"], "moves": []}
            turn.drawn.append(item)
        item["moves"] = [*item["moves"], *moves]
        estimates.running(turn.turn_worldline, turn.conversation_id, [sheet for sheet in turn.drawn if sheet["kind"] == estimates.KIND])
        return estimates.laid_text({**there, "moves": [*there["moves"], *moves]}, changed=name != OPEN_ESTIMATE_TOOL_NAME)

    async def next_number(self) -> int:
        last = await sheets.last_number(self.turn.turn_worldline, self.turn.conversation_id)
        return last + sum(sheet.get("no", last + 1) > last for sheet in self.turn.drawn) + 1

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
            "sheets": self.numbered(self.shown, self.first_number),
        }))

    @staticmethod
    def numbered(drawn: list[dict], number: int) -> list[dict]:
        found = []
        for sheet in drawn:
            found.append(sheets.outward({"no": number, **sheet}))
            number = max(number, found[-1]["no"] + 1)
        return found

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
