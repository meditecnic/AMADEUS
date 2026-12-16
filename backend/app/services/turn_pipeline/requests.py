from contextlib import nullcontext

from app.services import attachments
from app.services import turn_tool_orchestrator as orchestrator
from app.services.search import block_outbound_search
from app.services.turn_events import TurnModeState
from app.services.turn_pipeline.attachments_context import (
    VISION_DEGRADED_NOTICE,
    build_attachment_history,
)
from app.services.turn_pipeline.generation import (
    _request_system_prompt,
    turn_tail_message,
)
from app.services.turn_pipeline.language_gate import build_tool_result_context
from app.services.web_outbound import (
    REPORTED_ONLY_WHEN_ASKED,
    TurnOutbound,
    first_round_web_tools,
    refusal_status,
    without_links,
)


class TurnRequests:
    def __init__(self, turn, *, execute_tool_call, should_force_search, get_clean_text_stream,
                 effective_request_budget, search_service, model_catalog):
        self.turn = turn
        self.provider = turn.turn_provider
        self.execute_tool_call = execute_tool_call
        self.should_force_search = should_force_search
        self.get_clean_text_stream = get_clean_text_stream
        self.effective_request_budget = effective_request_budget
        self.search_service = search_service
        self.model_catalog = model_catalog
        self.reported = 0
        self.model_history = []
        self.request_builder = None
        self.turn_input_budget = None
        self.turn_record = None
        self.outbound = None
        self.outbound_blocked_by_attachment = False
        self.idle = False
        self.forced_search = False
        self.direct_lookup = False
        self.native = False
        self.tools_to_use = None
        self.tool_choice_to_use = None
        self.can_search = False
        self.can_recall = False
        self.direct_results = 0
        self.publish = None

    async def report_tool(self, name: str) -> None:
        await self.turn.send_queue.put((self.turn.epoch, {
            "type": "status",
            "dsk": "thinking",
            "state": "thinking",
            "tts": "idle",
            **orchestrator.tool_status_payload(name),
        }))

    async def report_refusals(self, asked: bool) -> None:
        for refusal in self.outbound.refusals[self.reported:]:
            if asked or refusal.reason not in REPORTED_ONLY_WHEN_ASKED:
                await self.turn.send_queue.put((self.turn.epoch, refusal_status(refusal)))
        self.reported = len(self.outbound.refusals)

    async def web_call(self, name: str, arguments) -> str | None:
        body = await self.outbound.run(name, arguments)
        await self.report_refusals(asked=False)
        return body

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
            on_ocr_start=lambda: self.report_tool("ocr"),
        )
        if prepared_attachments.vision_degraded:
            await self.turn.send_queue.put((self.turn.epoch, {
                "type": "status",
                "dsk": "thinking",
                "state": "thinking",
                "tts": "idle",
                "notice": VISION_DEGRADED_NOTICE,
                "reason": "vision_degraded",
            }))
        self.model_history = prepared_attachments.history

        await self.plan_tools(prepared_attachments)

    async def plan_tools(self, prepared_attachments):
        self.request_builder = orchestrator.provider_message_builder(self.provider.adapter)
        self.turn_input_budget, _ = self.effective_request_budget(self.provider)

        self.turn_record = orchestrator.TurnExecutionRecord(
            snapshot=orchestrator.snapshot_from_session(self.turn.session, self.provider),
            injected_fact_ids=getattr(self.turn.session, "turn_injected_fact_ids", ()),
        )
        self.turn.session.turn_execution = self.turn_record
        self.outbound = TurnOutbound(self.turn.user_msg, self.execute_tool_call)
        self.outbound_blocked_by_attachment = prepared_attachments.has_external_data or (
            bool(self.turn.conversation_id) and await attachments.conversation_has_bound(self.turn.turn_worldline, self.turn.conversation_id)
        )
        if self.outbound_blocked_by_attachment:
            self.outbound.close()
        self.idle = not orchestrator.should_route_retrieval(self.turn.user_msg)
        search_on = self.search_service.is_enabled() and not self.outbound_blocked_by_attachment
        self.forced_search = self.should_force_search(without_links(self.turn.user_msg))
        self.direct_lookup = search_on and not self.idle and (self.forced_search or bool(self.outbound.asked_links))
        tool_plan = orchestrator.plan_first_round_tools(
            force_search=self.direct_lookup,
            provider_id=self.provider.provider_id,
            adapter_kind=type(self.provider.adapter).__name__,
            web=search_on,
        )
        self.turn_record.tool_plan_status = tool_plan.status
        self.turn_record.tool_plan_reason = tool_plan.reason
        self.native = (
            tool_plan.status != "unsupported"
            and self.provider.reasoning_effort not in {"none", "disabled"}
            and self.model_catalog.uses_native_reasoning(
                self.provider.provider_id, self.provider.model_id,
                getattr(self.provider.adapter, "base_url", None),
            )
        )
        self.tools_to_use = self.tool_choice_to_use = None
        self.can_search = self.can_recall = False
        if self.native:
            self.can_search = self.outbound.can_search()
            self.can_recall = self.turn.compiled_prompt is not None and not self.turn.compiled_prompt.resident_complete
        else:
            if tool_plan.status == "unsupported":
                notice = orchestrator.apply_unsupported_combo(
                    self.turn_record, reason=tool_plan.reason or "undeclared_combo"
                )
                self.model_history = orchestrator.unsupported_failsoft_history(self.model_history, notice)
                await self.turn.send_queue.put((self.turn.epoch, {
                    "type": "status",
                    "dsk": "thinking",
                    "state": "thinking",
                    "tts": "idle",
                    "notice": "Amadeus memory tools unsupported for this provider.",
                    "reason": notice.diagnostics.get("reason") or "undeclared_combo",
                }))
            elif not self.idle:
                self.tools_to_use = first_round_web_tools(
                    tool_plan.tools, search=self.outbound.can_search(), read=self.outbound.can_read_links()
                )
                self.tool_choice_to_use = "auto"

    def second_round_builder(self, history, summary, system):
        return self.request_builder([*history, turn_tail_message(self.turn.session, history)], summary, system)

    async def lookup(self):
        if self.direct_lookup:
            lookups = [("web_fetch", {"url": link}) for link in self.outbound.asked_links]
            if self.forced_search:
                lookups.append(("web_search", {"query": self.turn.user_msg}))
            for name, arguments in lookups:
                await self.report_tool(name)
                body = await self.outbound.run(name, arguments)
                if body is not None:
                    self.turn_record.web_results.append((arguments.get("query") or arguments["url"], body))
            await self.report_refusals(asked=True)
            self.outbound.close()
            if self.turn_record.web_results:
                self.model_history = orchestrator.build_v11_web_evidence_context(self.model_history, list(self.turn_record.web_results))
        self.direct_results = len(self.turn_record.web_results)

    async def generate(self):
        search_guard = (
            block_outbound_search("attachment_context")
            if self.outbound_blocked_by_attachment
            else nullcontext()
        )
        with search_guard:
            await self.lookup()
            generation = await self.first_round()
            return await self.resolve_calls(generation)

    async def first_round(self):
        async def generate(on_text_delta):
            text, emotion, calls, found = await self.get_clean_text_stream(
                active_history=self.model_history,
                memory_summary="",
                session=self.turn.session,
                tools=self.tools_to_use,
                tool_choice=self.tool_choice_to_use,
                default_emotion=self.turn.session.last_assistant_emotion,
                on_text_delta=on_text_delta,
                provider_snapshot=self.provider,
                mode_state=TurnModeState() if self.native else self.turn_record.mode_state,
            )
            return text, emotion, calls if self.tools_to_use is not None else {}, found

        self.publish = self.turn.delivery.submit_text_delta if self.turn.session.protocol_version >= 2 else None
        route_search = self.can_search and not self.direct_lookup
        route_links = tuple(self.outbound.links) if self.native and not self.direct_lookup and self.outbound.can_read_links() else ()
        if self.native and (route_search or self.can_recall or route_links) and not self.idle:
            route = orchestrator.route_native_retrieval(
                self.provider, self.turn.turn_api_key, self.turn.user_msg, self.turn.active_history,
                can_search=route_search, can_recall=self.can_recall, links=route_links,
            )
            generation = await orchestrator.generate_with_retrieval_router(route, generate, self.publish)
        else:
            generation = await generate(self.publish)
        return generation

    async def resolve_calls(self, generation):
        final_text, final_emotion, merged_tool_calls, emo_tag_found = generation
        if not merged_tool_calls:
            return final_text, final_emotion, emo_tag_found
        calls = [
            tc for tc in merged_tool_calls.values()
            if not (
                self.outbound_blocked_by_attachment
                and str((tc.get("function") or {}).get("name") or "") in {"web_search", "web_fetch"}
            )
        ]
        if calls:
            return await self.second_round(calls)
        return final_text, final_emotion, emo_tag_found

    async def second_round(self, calls):
        call_names = []
        for tc in calls:
            call_names.append(str((tc.get("function") or {}).get("name") or "unknown_tool"))
        shown = []
        for name in call_names:
            if name in shown:
                continue
            shown.append(name)
            await self.report_tool(name)

        self.turn_record.raw_calls = calls
        if self.turn_record.mode_state.late_tool_calls:
            self.turn_record.late_tool_call = True
        outcome = await orchestrator.apply_v11_tool_batch(
            record=self.turn_record,
            session=self.turn.session,
            provider=self.provider,
            calls=calls,
            web_executor=self.web_call,
            cancelled=bool(self.turn.session.erasure_pending),
        )
        self.outbound.close()
        recall_result = outcome.recall_result
        extra_web = self.turn_record.web_results[self.direct_results:]
        if recall_result is not None:
            payload = orchestrator.prepare_second_round_payload(
                self.model_history,
                recall_result,
                extra_web or None,
                system_prompt=_request_system_prompt(self.turn.session, self.model_history, None, 0),
                message_builder=self.second_round_builder,
                input_budget=self.turn_input_budget,
            )
            self.turn_record.dropped_history_messages = max(
                self.turn_record.dropped_history_messages, payload.dropped_history_messages,
            )
            if payload.result is not None:
                self.turn_record.recall_result = payload.result
                self.turn_record.ranked_items = list(payload.result.ranked_items or [])
            tool_context = payload.history
        elif self.turn_record.web_results:
            tool_context = orchestrator.build_v11_web_evidence_context(
                self.model_history,
                list(extra_web),
            )
        else:
            tool_context = build_tool_result_context(self.model_history)

        async def _refresh_candidate_history(_attempt: int):
            if recall_result is None:
                return None
            refreshed = await orchestrator.refresh_candidates_for_send(
                self.turn_record, self.turn.session, self.provider
            )
            refreshed_payload = orchestrator.prepare_second_round_payload(
                self.model_history,
                refreshed,
                extra_web or None,
                system_prompt=_request_system_prompt(self.turn.session, self.model_history, None, _attempt),
                message_builder=self.second_round_builder,
                input_budget=self.turn_input_budget,
            )
            self.turn_record.sent_recall_result = refreshed_payload.result
            return refreshed_payload.history

        final_text, final_emotion, _, emo_tag_found = await self.get_clean_text_stream(
            active_history=tool_context,
            memory_summary="",
            session=self.turn.session,
            tools=None,
            tool_choice=None,
            default_emotion=self.turn.session.last_assistant_emotion,
            on_text_delta=self.publish,
            provider_snapshot=self.provider,
            mode_state=TurnModeState(),
            before_send=_refresh_candidate_history if recall_result is not None else None,
        )
        return final_text, final_emotion, emo_tag_found
