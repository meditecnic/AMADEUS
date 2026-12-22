"""Patch a collaborator in every chat-path module that looks it up by name.

The chat turn runs across chat_ws and the turn_pipeline modules. Each imports its
own binding of a collaborator such as deepseek_service, so replacing it in one
module leaves the others on the real object.
"""

import importlib
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

_MODULES = (
    "app.routers.chat_ws",
    "app.services.foreground_flows",
    "app.services.chat_turn_queue",
    "app.services.turn_pipeline.session_state",
    "app.services.turn_pipeline.japanese_rewrite",
    "app.services.turn_pipeline.translation",
    "app.services.turn_pipeline.routing",
    "app.services.turn_pipeline.background_tasks",
    "app.services.turn_pipeline.history_compression",
    "app.services.turn_pipeline.generation",
    "app.services.turn_pipeline.model_request",
    "app.services.turn_pipeline.sentence_gate",
    "app.services.turn_pipeline.processor",
    "app.services.turn_pipeline.lifecycle",
    "app.services.turn_pipeline.requests",
    "app.services.turn_pipeline.session_runtime",
)


def _holders(name):
    modules = []
    for module_name in _MODULES:
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError:
            continue
        if hasattr(module, name):
            modules.append(module)
    if not modules:
        raise AttributeError(f"no chat-path module defines {name!r}")
    return modules


def patch_pipeline(monkeypatch, name, value):
    for module in _holders(name):
        monkeypatch.setattr(module, name, value)


@contextmanager
def pipeline_patch(name, value):
    with ExitStack() as stack:
        for module in _holders(name):
            stack.enter_context(patch.object(module, name, value))
        yield
