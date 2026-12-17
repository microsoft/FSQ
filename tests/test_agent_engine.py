# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import ast
import asyncio
import builtins
import gc
import importlib
import json
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel

from fsq_agent.agent_engine import (
    AgentEvent,
    AgentRequest,
    EngineError,
    ImageContent,
    Message,
    ModelRequest,
    ModelResult,
    OutputContract,
    TextContent,
    ToolBinding,
    ToolCall,
    ToolOutputEntry,
    create_agent_engine,
    create_model_provider,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def _response(text: str = "done", *, usage: bool = True) -> dict:
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 1,
        "model": "test-model",
        "status": "completed",
        "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": text, "annotations": []}]}],
        "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}} if usage else None,
    }


def _provider(monkeypatch: pytest.MonkeyPatch, handler: "Callable[[httpx.Request], httpx.Response]", *, sdk_retries: int = 0, **options):
    backend = importlib.import_module("fsq_agent.agent_engine._openai_backend")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(backend, "AsyncOpenAI", partial(AsyncOpenAI, http_client=client, max_retries=sdk_retries))
    return create_model_provider(base_url="https://model.example.test/v1/", api_key="test-credential", headers={"x-test-provider": "configured"}, **options), client


async def test_deepseek_image_rejection_does_not_retry_or_enter_continuation(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def reject_image(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "image input is unsupported", "type": "invalid_request_error"}})

    provider, client = _provider(monkeypatch, reject_image)
    try:
        request = AgentRequest(
            name="deepseek-image",
            instructions="Use available tools when useful.",
            input=(Message(content=(TextContent("Inspect this image."), ImageContent(data=b"image", mime_type="image/png"))),),
            max_turns=4,
        )
        with pytest.raises(EngineError):
            await create_agent_engine().run(provider.get_model("deepseek-v4-pro"), request)
        assert len(requests) == 1
        assert requests[0]["input"][0]["content"][1]["type"] == "input_image"
    finally:
        await provider.aclose()
    assert client.is_closed


def test_public_import_does_not_load_sdk_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("fsq_agent.agent_engine")
    root = importlib.import_module("fsq_agent")
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.split(".")[0] in {"agents", "openai"} or name.endswith("_openai_backend"):
            raise AssertionError(f"Public import loaded backend: {name}")
        if name.startswith("fsq_agent.") and not name.startswith("fsq_agent.agent_engine"):
            raise AssertionError(f"Public import loaded FSQ business module: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    importlib.reload(root)
    importlib.reload(module)


def test_engine_dependency_boundary_has_no_business_or_external_sdk_consumers() -> None:
    package = Path(__file__).parents[1] / "fsq_agent"
    violations = []
    for path in package.rglob("*.py"):
        relative = path.relative_to(package)
        in_engine = relative.parts[0] == "agent_engine"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            for name in names:
                if in_engine and name.startswith("fsq_agent.") and not name.startswith("fsq_agent.agent_engine"):
                    violations.append(f"{relative}:{node.lineno}: business dependency {name}")
                if name.split(".")[0] == "agents" or (not in_engine and name.split(".")[0] == "openai"):
                    violations.append(f"{relative}:{node.lineno}: external SDK dependency {name}")
    assert violations == []


async def test_complete_uses_one_tool_free_sdk_request_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_response())

    provider, client = _provider(monkeypatch, respond)
    model = provider.get_model("test-model")
    try:
        result = await model.complete(ModelRequest(input="check"))
        assert result.text == "done"
        assert result.parsed_output is None
        assert result.finish_reason == "unknown"
        assert result.usage is not None
        assert result.usage.input_tokens == 3
        assert len(requests) == 1
        payload = json.loads(requests[0].content)
        assert payload["model"] == "test-model"
        assert not payload.get("tools")
        assert not payload.get("stream")
        assert payload["reasoning"] == {"effort": "medium"}
        assert not payload.get("text")
        assert not payload.get("conversation")
        assert not payload.get("previous_response_id")
        assert requests[0].headers["x-test-provider"] == "configured"
        assert not client.is_closed
    finally:
        await provider.aclose()
    await provider.aclose()
    assert client.is_closed
    with pytest.raises(EngineError, match="closed"):
        provider.get_model("test-model")
    with pytest.raises(EngineError, match="closed"):
        await model.complete(ModelRequest(input="again"))


async def test_complete_converts_neutral_image_and_missing_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    payloads: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json=_response(usage=False))

    provider, _client = _provider(monkeypatch, respond)
    try:
        result = await provider.get_model("test-model").complete(ModelRequest(input=(Message(content=(TextContent("inspect"), ImageContent(data=b"image", mime_type="image/png"))),)))
        assert result.usage is None
        assert payloads[0]["input"][0]["content"] == [{"type": "input_text", "text": "inspect"}, {"type": "input_image", "image_url": "data:image/png;base64,aW1hZ2U="}]
    finally:
        await provider.aclose()


async def test_complete_normalizes_provider_error_without_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, client = _provider(monkeypatch, lambda request: httpx.Response(401, json={"error": {"message": "private-prompt test-credential", "type": "authentication_error"}}))
    try:
        with pytest.raises(EngineError) as failure:
            await provider.get_model("test-model").complete(ModelRequest(input="private-prompt"))
        assert failure.value.category == "authentication"
        assert failure.value.status_code == 401
        assert "private-prompt" not in str(failure.value)
        assert "test-credential" not in str(failure.value)
    finally:
        await provider.aclose()
    assert client.is_closed


class _FinalOutput(BaseModel):
    value: str


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("parsed_none", [True, False])
async def test_complete_parses_output_once_and_preserves_text(monkeypatch: pytest.MonkeyPatch, strict: bool, parsed_none: bool) -> None:
    text = '  {"value": "done"}\n'
    parsed = None if parsed_none else _FinalOutput(value="done")
    candidates = []
    payloads = []
    schema = _FinalOutput.model_json_schema()
    original_schema = deepcopy(schema)

    def parse(candidate):
        candidates.append(candidate)
        return parsed

    def respond(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json=_response(text))

    provider, client = _provider(monkeypatch, respond)
    try:
        contract = OutputContract("single_output", schema, parse, strict)
        result = await provider.get_model("test-model").complete(ModelRequest("check", "instructions", output=contract))
        assert result.text == text
        assert result.parsed_output is parsed
        assert candidates == [text]
        assert schema == original_schema
        assert result.usage.total_tokens == 5
        assert len(payloads) == 1
        payload = payloads[0]
        assert payload["text"]["format"]["type"] == "json_schema"
        assert payload["text"]["format"]["name"] == "final_output"
        assert payload["text"]["format"]["strict"] is strict
        assert payload["text"]["format"]["schema"]["required"] == ["value"]
        assert "verbosity" not in payload["text"]
        assert not payload.get("tools")
        assert payload["reasoning"] == {"effort": "medium"}
    finally:
        await provider.aclose()
    assert client.is_closed


def _http_response(payload: dict, *, stream: bool) -> httpx.Response:
    if not stream:
        return httpx.Response(200, json=payload)
    events = [
        {"type": "response.created", "sequence_number": 0, "response": {**payload, "output": [], "status": "in_progress"}},
        {"type": "response.completed", "sequence_number": 1, "response": payload},
    ]
    return _sse_response(events)


@pytest.mark.parametrize("stream", [False, True])
async def test_kimi_executes_tools_before_tool_free_structured_finalization(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    payloads, calls, parsed, events = [], [], [], []
    schema = {"type": "object", "properties": {"token": {"type": "string"}}, "required": ["token"], "additionalProperties": False}

    def respond(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if len(payloads) == 1:
            response = _response("I will read the token.")
            response["output"].append({"id": "fc_probe", "type": "function_call", "name": "probe", "call_id": "call_probe", "arguments": "{}", "status": "completed"})
        elif len(payloads) == 2:
            response = _response("The tool returned a token; execution is complete.")
        else:
            response = _response('{"token":"filtered-token"}')
        return _http_response(response, stream=stream)

    async def invoke(call):
        calls.append(call.name)
        return "raw-token"

    def parse(text):
        parsed.append(text)
        return json.loads(text)

    async def observe(event):
        events.append(event)

    def filter_outputs(entries):
        return {entry.entry_id: "filtered-token" for entry in entries}

    provider, client = _provider(monkeypatch, respond, responses_profile="kimi")
    request = AgentRequest(
        name="probe",
        instructions="Read a token; preserve uncertainty.",
        input="Read the token.",
        tools=(ToolBinding(name="probe", description="Read a token", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke),),
        output=OutputContract(name="Final", schema=schema, parse=parse),
        max_turns=3,
        stream=stream,
        tool_output_filter=filter_outputs,
    )
    try:
        result = await create_agent_engine().run(provider.get_model("kimi-k3"), request, on_event=observe)
        assert result.final_output == {"token": "filtered-token"}
        assert calls == ["probe"]
        assert parsed == ['{"token":"filtered-token"}']
        assert len(payloads) == 3
        for payload in payloads[:2]:
            assert payload["tools"][0]["name"] == "probe"
            assert "format" not in payload.get("text", {})
        final = payloads[-1]
        assert not final.get("tools")
        assert final["text"]["format"]["schema"] == schema
        assert any(item.get("output") == "filtered-token" for item in final["input"])
        assert "raw-token" not in json.dumps(final["input"])
        assert any("execution is complete" in json.dumps(item) for item in final["input"])
        assert all(payload["reasoning"] == {"effort": "high"} for payload in payloads)
        assert all("tool_choice" not in payload for payload in payloads)
        assert result.usage.requests == 3
        assert result.usage.total_tokens == 15
        assert schema == request.output.schema
        assert [e.text for e in events if e.kind == "message"] == ([parsed[0]] if stream else [])
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("max_turns", [1, 2])
async def test_closing_retains_one_turn_answer_and_can_follow_empty_execution(monkeypatch, max_turns):
    payloads, parsed = [], []

    def respond(request):
        payloads.append(json.loads(request.content))
        return _http_response(_response('{"value":"6510"}' if len(payloads) == max_turns else ""), stream=False)

    async def invoke(call):
        raise AssertionError("No tools were requested")

    def parse(text):
        parsed.append(text)
        return _FinalOutput.model_validate_json(text)

    provider, _client = _provider(monkeypatch, respond)
    try:
        result = await create_agent_engine().run(
            provider.get_model("gpt-5.2"),
            AgentRequest(
                "answer",
                "Original constraints.",
                "Answer from supplied context.",
                tools=(ToolBinding("probe", "Read", {}, invoke),),
                output=OutputContract("Final", _FinalOutput.model_json_schema(), parse),
                max_turns=max_turns,
                final_turn_instructions="Deliver the answer now.",
            ),
        )
        assert result.final_output.value == "6510"
        assert parsed == ['{"value":"6510"}']
        assert len(payloads) == max_turns
        assert payloads[0]["tools"][0]["name"] == "probe"
        assert payloads[0]["instructions"] == "Original constraints."
        assert bool(payloads[-1].get("tools")) is (max_turns == 1)
    finally:
        await provider.aclose()


@pytest.mark.parametrize("profile", ["openai", "kimi"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("execution_turns", [1, 2])
async def test_last_turn_closes_from_filtered_tool_history(monkeypatch, profile, stream, execution_turns):
    payloads, calls, parsed, events = [], [], [], []
    closing = "Deliver the evidence-supported answer in the original structured contract."
    schema = _FinalOutput.model_json_schema()
    original_schema = deepcopy(schema)
    thought = {"type": "reasoning", "id": "reasoning_close", "summary": [], "encrypted_content": "opaque-history"}

    def respond(request):
        payloads.append(json.loads(request.content))
        if len(payloads) <= execution_turns:
            response = _response("Retain this execution context.")
            response["output"].insert(0, thought)
            response["output"].append({"id": f"fc_{len(payloads)}", "type": "function_call", "name": "probe", "call_id": f"call_{len(payloads)}", "arguments": "{}", "status": "completed"})
        else:
            response = _response('{"value":"6510"}')
        return _http_response(response, stream=stream)

    async def invoke(call):
        calls.append(call.call_id)
        return "raw-observation"

    def parse(text):
        parsed.append(text)
        return _FinalOutput.model_validate_json(text)

    async def observe(event):
        events.append(event)

    provider, client = _provider(monkeypatch, respond, responses_profile=profile)
    request = AgentRequest(
        "answer",
        "Original constraints.",
        "What is the distance?",
        tools=(ToolBinding("probe", "Read", {"type": "object", "properties": {}}, invoke),),
        output=OutputContract("Final", schema, parse, strict=False),
        max_turns=execution_turns + 1,
        stream=stream,
        reasoning_effort="high",
        tool_output_filter=lambda entries: {entry.entry_id: "6510" for entry in entries},
        final_turn_instructions=closing,
    )
    try:
        result = await create_agent_engine().run(provider.get_model("kimi-k3" if profile == "kimi" else "gpt-5.2"), request, on_event=observe)
        assert result.final_output == _FinalOutput(value="6510")
        assert parsed == ['{"value":"6510"}']
        assert calls == [f"call_{index}" for index in range(1, execution_turns + 1)]
        assert len(payloads) == request.max_turns
        assert all(payload["tools"][0]["name"] == "probe" and closing not in payload["instructions"] for payload in payloads[:-1])
        final = payloads[-1]
        assert not final.get("tools")
        assert final["instructions"].startswith("Original constraints.")
        assert closing in final["instructions"]
        assert final["text"]["format"]["schema"] == original_schema
        assert final["text"]["format"]["strict"] is False
        assert final["input"][0] == {"role": "user", "content": "What is the distance?"}
        assert thought in final["input"]
        outputs = [item for item in final["input"] if item.get("type") == "function_call_output"]
        assert [item["call_id"] for item in outputs] == calls
        assert all(item["output"] == "6510" for item in outputs)
        assert "raw-observation" not in json.dumps(final["input"])
        assert all(payload["reasoning"] == {"effort": "max" if profile == "kimi" else "high"} for payload in payloads)
        assert all(payload.get("stream", False) is stream for payload in payloads)
        assert result.usage.requests == request.max_turns
        assert result.usage.total_tokens == request.max_turns * 5
        assert schema == original_schema
        assert [event.output for event in events if event.kind == "tool_output"] == (["raw-observation"] * execution_turns if stream else [])
        assert [event.text for event in events if event.kind == "message"][-1:] == (['{"value":"6510"}'] if stream else [])
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("profile", ["openai", "kimi"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("outcome", ["empty", "absent", "whitespace", "malformed", "schema", "tool"])
async def test_last_turn_rejects_bad_close_without_dispatch_or_repair(monkeypatch, profile, stream, outcome):
    payloads, calls, parsed, events = [], [], [], []

    def respond(request):
        payloads.append(json.loads(request.content))
        response = _response({"empty": "", "absent": "", "whitespace": "  ", "malformed": "not-json", "schema": "{}", "tool": '{"value":"6510"}'}[outcome])
        if len(payloads) == 1 or outcome == "tool":
            response["output"] = [{"id": f"fc_{len(payloads)}", "type": "function_call", "name": "probe", "call_id": f"call_{len(payloads)}", "arguments": "{}", "status": "completed"}]
        elif outcome == "absent":
            response["output"] = []
        return _http_response(response, stream=stream)

    async def invoke(call):
        calls.append(call.call_id)
        return "6510"

    def parse(text):
        parsed.append(text)
        return _FinalOutput.model_validate_json(text)

    async def observe(event):
        events.append(event)

    provider, client = _provider(monkeypatch, respond, responses_profile=profile)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(
                provider.get_model("kimi-k3" if profile == "kimi" else "gpt-5.2"),
                AgentRequest(
                    "close",
                    "Read",
                    "Answer",
                    tools=(ToolBinding("probe", "Read", {}, invoke),),
                    output=OutputContract("Final", _FinalOutput.model_json_schema(), parse),
                    max_turns=2,
                    stream=stream,
                    final_turn_instructions="Deliver the answer now.",
                ),
                on_event=observe,
            )
        assert failure.value.category == "invalid_output"
        assert len(payloads) == 2
        assert not payloads[-1].get("tools")
        assert calls == ["call_1"]
        assert len(parsed) == (1 if outcome in {"malformed", "schema"} else 0)
        assert not [event for event in events if event.kind == "message" or event.call_id == "call_2"]
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("mode", ["default", "blank", "no_contract", "single_turn"])
async def test_last_turn_opt_in_preserves_execution_compatibility(monkeypatch, mode):
    payloads, calls = [], []

    def respond(request):
        payloads.append(json.loads(request.content))
        response = _response()
        response["output"] = [{"id": f"fc_{len(payloads)}", "type": "function_call", "name": "probe", "call_id": f"call_{len(payloads)}", "arguments": "{}", "status": "completed"}]
        return _http_response(response, stream=True)

    async def invoke(call):
        calls.append(call.call_id)
        return "observed"

    provider, _client = _provider(monkeypatch, respond)
    request = AgentRequest(
        "execution",
        "Read",
        "Read",
        tools=(ToolBinding("probe", "Read", {}, invoke),),
        output=None if mode == "no_contract" else OutputContract("Final", _FinalOutput.model_json_schema(), _FinalOutput.model_validate_json),
        max_turns=1 if mode == "single_turn" else 2,
        stream=True,
        final_turn_instructions=None if mode == "default" else " \n " if mode == "blank" else "Close now.",
    )
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("gpt-5.2"), request)
        assert failure.value.category == "max_turns"
        assert len(payloads) == len(calls) == request.max_turns
        assert all(payload["tools"][0]["name"] == "probe" for payload in payloads)
        assert all(payload["instructions"] == "Read" for payload in payloads)
    finally:
        await provider.aclose()


@pytest.mark.parametrize("profile", ["openai", "kimi"])
async def test_last_turn_cancellation_closes_stream_without_retry(monkeypatch, profile):
    payloads, calls = [], []
    blocked = _RetrySseStream(body_gate=asyncio.Event())

    def respond(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            response = _response()
            response["output"] = [{"id": "fc_read", "type": "function_call", "name": "probe", "call_id": "call_read", "arguments": "{}", "status": "completed"}]
            return _http_response(response, stream=True)
        return _retry_http_stream(blocked)

    async def invoke(call):
        calls.append(call.call_id)
        return "6510"

    provider, _client = _provider(monkeypatch, respond, responses_profile=profile)
    request = AgentRequest(
        "close",
        "Read",
        "Answer",
        tools=(ToolBinding("probe", "Read", {}, invoke),),
        output=OutputContract("Final", _FinalOutput.model_json_schema(), _FinalOutput.model_validate_json),
        max_turns=2,
        stream=True,
        final_turn_instructions="Deliver the answer now.",
    )
    execution = asyncio.create_task(create_agent_engine().run(provider.get_model("kimi-k3" if profile == "kimi" else "gpt-5.2"), request))
    try:
        await asyncio.wait_for(blocked.body_entered.wait(), 3)
        execution.cancel()
        with pytest.raises(asyncio.CancelledError):
            await execution
        assert calls == ["call_read"]
        assert len(payloads) == 2
        assert not payloads[-1].get("tools")
        assert blocked.closed.is_set()
    finally:
        if not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        await provider.aclose()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("outcome", ["empty", "whitespace", "malformed", "schema", "tool", "refusal", "incomplete", "budget", "cancel"])
async def test_kimi_finalization_failure_never_dispatches_or_retries(monkeypatch: pytest.MonkeyPatch, stream: bool, outcome: str) -> None:
    payloads, calls, parsed, events = [], [], [], []

    def parse(text):
        parsed.append(text)
        value = json.loads(text)
        if not isinstance(value.get("value"), int):
            raise TypeError("Wrong value type")
        return value

    def respond(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            response = _response("Supplied context is insufficient; no actions performed.")
        elif outcome == "cancel":
            raise asyncio.CancelledError
        else:
            response = _response({"empty": "", "whitespace": "   ", "malformed": "not JSON", "schema": '{"value":"wrong"}'}.get(outcome, "done"))
            if outcome == "tool":
                response["output"] = [{"id": "fc_probe", "type": "function_call", "name": "probe", "call_id": "call_probe", "arguments": "{}", "status": "completed"}]
            elif outcome == "incomplete":
                response["status"] = "incomplete"
                response["incomplete_details"] = {"reason": "max_output_tokens"}
            elif outcome == "refusal":
                response["output"][0]["content"] = [{"type": "refusal", "refusal": "Cannot comply"}]
        return _http_response(response, stream=stream)

    async def invoke(call):
        calls.append(call.name)
        return "unexpected"

    async def observe(event):
        events.append(event)

    provider, client = _provider(monkeypatch, respond, responses_profile="kimi")
    request = AgentRequest(
        name="probe",
        instructions="Only read the token.",
        input="Read.",
        tools=(ToolBinding(name="probe", description="Read", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke),),
        output=OutputContract(name="Final", schema={"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse=parse),
        max_turns=1 if outcome == "budget" else 4,
        stream=stream,
    )
    try:
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else EngineError) as error:
            await create_agent_engine().run(provider.get_model("kimi-k3"), request, on_event=observe)
        if outcome != "cancel":
            assert error.value.category == {"budget": "max_turns", "refusal": "refusal", "incomplete": "incomplete"}.get(outcome, "invalid_output")
        assert len(payloads) == (1 if outcome == "budget" else 2)
        assert calls == []
        assert len(parsed) == (1 if outcome in {"malformed", "schema"} else 0)
        assert not any(e.kind in {"message", "tool_called"} for e in events)
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("mode", ["direct", "no_tools", "no_contract", "openai"])
async def test_kimi_phase_policy_leaves_other_request_paths_unchanged(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    payloads = []

    def respond(request):
        payloads.append(json.loads(request.content))
        return _http_response(_response('{"value":1}'), stream=True)

    async def invoke(_call):
        raise AssertionError("No tool requested")

    provider, _client = _provider(monkeypatch, respond, responses_profile="openai" if mode == "openai" else "kimi")
    contract = OutputContract(name="Final", schema={"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse=json.loads)
    tool = ToolBinding(name="probe", description="Read", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke)
    try:
        if mode == "direct":
            # Direct requests are nonstreaming.
            def direct(request):
                payloads.append(json.loads(request.content))
                return _http_response(_response('{"value":1}'), stream=False)

            await provider.aclose()
            provider, _client = _provider(monkeypatch, direct, responses_profile="kimi")
            result = await provider.get_model("kimi-k3").complete(ModelRequest(input="Read", output=contract))
            assert result.parsed_output == {"value": 1}
        else:
            result = await create_agent_engine().run(
                provider.get_model("test-model"),
                AgentRequest(name="probe", instructions="test", input="test", tools=() if mode == "no_tools" else (tool,), output=None if mode == "no_contract" else contract, stream=True),
            )
            assert result.final_output == ('{"value":1}' if mode == "no_contract" else {"value": 1})
        assert len(payloads) == 1
        assert ("format" in payloads[0].get("text", {})) == (mode != "no_contract")
        assert bool(payloads[0].get("tools")) == (mode in {"no_contract", "openai"})
    finally:
        await provider.aclose()


@pytest.mark.parametrize("stream", [False, True])
async def test_kimi_empty_execution_turn_continues_before_finalizing(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    payloads = []

    def respond(request):
        payloads.append(json.loads(request.content))
        return _http_response(_response(["", "No action was needed.", '{"value":1}'][len(payloads) - 1]), stream=stream)

    async def invoke(_call):
        raise AssertionError("No tool requested")

    provider, _client = _provider(monkeypatch, respond, responses_profile="kimi")
    try:
        result = await create_agent_engine().run(
            provider.get_model("kimi-k3"),
            AgentRequest(
                name="probe",
                instructions="Answer from supplied context when sufficient.",
                input="test",
                tools=(ToolBinding(name="probe", description="Read", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke),),
                output=OutputContract(name="Final", schema={"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse=json.loads),
                stream=stream,
                max_turns=3,
            ),
        )
        assert result.final_output == {"value": 1}
        assert len(payloads) == 3
        assert all("format" not in p.get("text", {}) for p in payloads[:2])
        assert payloads[0]["instructions"].startswith("Answer from supplied context when sufficient.")
        assert "Use available tools when the task requires actions or evidence not supplied in context." in payloads[0]["instructions"]
        assert "including restrictions on tool use" in payloads[0]["instructions"]
        assert "a no-action handoff is valid; do not invoke unnecessary tools" in payloads[0]["instructions"]
        assert not payloads[-1].get("tools")
    finally:
        await provider.aclose()


@pytest.mark.parametrize("mode", ["single", "agent", "stream"])
@pytest.mark.parametrize("effort", ["low", "mid", "high"])
@pytest.mark.parametrize(
    "model_name,deployment,minimum",
    [
        ("gpt-5", False, "minimal"),
        ("gpt-5-2025-08-07", False, "minimal"),
        ("gpt-5.0-2025-08-07", False, "minimal"),
        ("gpt-5.1", False, "none"),
        ("gpt-5.2-2025-12-11", False, "none"),
        ("gpt-5.7", False, "none"),
        ("gpt-5.10", False, "none"),
        ("gpt-6", False, "low"),
        ("gpt-7", False, "low"),
        ("gpt-5.2-pro", False, "medium"),
        ("gpt-5.4-pro-2026-03-05", False, "medium"),
        ("gpt-7-pro", False, "medium"),
        ("opaque-deployment", True, "low"),
        ("gpt-5", True, "low"),
        ("gpt-5.2-pro", True, "low"),
    ],
)
async def test_responses_reasoning_effort_serialization(monkeypatch, mode, effort, model_name, deployment, minimum):
    payloads, calls = [], []

    def respond(request):
        payloads.append(json.loads(request.content))
        response = _response()
        if mode != "single" and len(payloads) < 3:
            response["output"] = [{"type": "function_call", "id": f"item_{len(payloads)}", "call_id": f"call_{len(payloads)}", "name": "observe", "arguments": "{}"}]
        return _http_response(response, stream=mode == "stream")

    async def observe(call):
        calls.append(call.call_id)
        return "observed"

    provider, client = _provider(monkeypatch, respond, model_name_is_deployment=deployment)
    try:
        model = provider.get_model(model_name)
        if mode == "single":
            assert (await model.complete(ModelRequest("check", reasoning_effort=effort))).text == "done"
        else:
            request = AgentRequest(
                "check", "Inspect", "check", tools=(ToolBinding("observe", "Inspect", {"type": "object", "properties": {}}, observe),), stream=mode == "stream", reasoning_effort=effort
            )
            assert (await create_agent_engine().run(model, request)).final_output == "done"
        assert len(payloads) == (1 if mode == "single" else 3)
        assert len(calls) == (0 if mode == "single" else 2)
        native = minimum if effort == "low" else "medium" if effort == "mid" else "high"
        assert all(payload["reasoning"] == {"effort": native} and payload["model"] == model_name for payload in payloads)
        assert all(payload.get("text", {}).get("verbosity") == (None if mode == "single" else "medium") for payload in payloads)
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("mode", ["single", "agent", "stream"])
@pytest.mark.parametrize("effort", ["auto", "medium", "", None, False, 1, [], {}])
async def test_responses_reasoning_effort_rejects_invalid_before_effects(monkeypatch, mode, effort):
    requests, calls = [], []

    def respond(request):
        requests.append(request)
        return _http_response(_response(), stream=mode == "stream")

    async def observe(call):
        calls.append(call)
        return "observed"

    provider, client = _provider(monkeypatch, respond)
    try:
        model = provider.get_model("gpt-5.2")
        if mode == "single":
            operation = model.complete(ModelRequest("check", reasoning_effort=effort))
        else:
            operation = create_agent_engine().run(
                model, AgentRequest("check", "Inspect", "check", tools=(ToolBinding("observe", "Inspect", {"type": "object"}, observe),), stream=mode == "stream", reasoning_effort=effort)
            )
        with pytest.raises(EngineError) as failure:
            await operation
        assert failure.value.category == "configuration"
        assert requests == calls == []
    finally:
        await provider.aclose()
        await client.aclose()


def test_reasoning_effort_preserves_public_request_positionals():
    from typing import get_args

    from fsq_agent.agent_engine import ReasoningEffort

    contract = OutputContract("output", {"type": "string"}, str)
    model_request = ModelRequest("input", "instructions", contract)
    agent_request = AgentRequest("name", "instructions", "input", (), contract, 7, True, False, None)
    assert get_args(ReasoningEffort) == ("low", "mid", "high")
    assert model_request.output is agent_request.output is contract
    assert model_request.reasoning_effort == agent_request.reasoning_effort == "mid"
    assert agent_request.max_turns == 7
    assert agent_request.stream is True
    assert agent_request.final_turn_instructions is None
    extended = AgentRequest("name", "instructions", "input", (), contract, 7, True, False, None, "high", "Close now.")
    assert extended.reasoning_effort == "high"
    assert extended.final_turn_instructions == "Close now."


@pytest.mark.parametrize("constraint", ["oneOf", "allOf", "reference"])
async def test_single_output_rejects_lossy_schema_conversion(monkeypatch, constraint):
    field = {"oneOf": [{"type": "number"}, {"type": "integer"}]}
    if constraint == "allOf":
        field = {"type": "number", "minimum": 10, "allOf": [{"minimum": 1}]}
    if constraint == "reference":
        field = {"$ref": "#/$defs/Text", "minLength": 1}
    schema = {"type": "object", "properties": {"value": field}, "$defs": {"Text": {"type": "string", "minLength": 5}}}
    original = deepcopy(schema)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=_response('{"value": 1}'))

    provider, _client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await provider.get_model("test-model").complete(ModelRequest("Check", output=OutputContract("output", schema, json.loads)))
        assert failure.value.category == "configuration"
        assert requests == []
        assert schema == original
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "constraint",
    [
        {"not": {"const": "blocked"}},
        {"if": {"const": "yes"}, "then": {"minLength": 5}, "else": {"minLength": 3}},
        {"dependentRequired": {"first": ["second"]}},
        {"dependentSchemas": {"first": {"required": ["second"]}}},
        {"patternProperties": {"^name": {"type": "string"}}},
        {"propertyNames": {"pattern": "^name"}},
        {"contains": {"const": "required"}},
        {"uniqueItems": True},
        {"unevaluatedProperties": False},
        {"prefixItems": [{"type": "string"}]},
        {"format": "unsupported-private-format"},
    ],
)
@pytest.mark.parametrize("location", ["property", "definition", "items", "anyOf"])
@pytest.mark.parametrize("entry", ["single", "agent"])
async def test_strict_output_rejects_unsupported_nested_constraints(monkeypatch, constraint, location, entry):
    field = {"type": "string", **constraint}
    schema = {"type": "object", "properties": {"value": field}}
    if location == "definition":
        schema = {"type": "object", "properties": {"value": {"$ref": "#/$defs/Value"}}, "$defs": {"Value": field}}
    elif location == "items":
        schema["properties"]["value"] = {"type": "array", "items": field}
    elif location == "anyOf":
        schema["properties"]["value"] = {"anyOf": [field, {"type": "null"}]}
    original = deepcopy(schema)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=_response('{"value":"ok"}'))

    provider, _client = _provider(monkeypatch, respond)
    model = provider.get_model("test-model")
    contract = OutputContract("output", schema, json.loads)
    try:
        if entry == "single":
            operation = model.complete(ModelRequest("Check", output=contract))
        else:
            operation = create_agent_engine().run(model, AgentRequest(name="Check", instructions="Check", input="Check", output=contract))
        with pytest.raises(EngineError) as failure:
            await operation
        assert failure.value.category == "configuration"
        assert "private" not in str(failure.value)
        assert requests == []
        assert schema == original
    finally:
        await provider.aclose()


def _sse_response(events: list[dict]) -> httpx.Response:
    content = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)


@pytest.mark.parametrize(
    "field",
    [
        {"type": "array", "items": [{"type": "string", "not": {"const": "blocked"}}]},
        {"type": "array", "items": []},
        {"type": "array", "items": True},
        {"type": "array", "items": False},
        {"type": "array", "items": None},
        {"type": "array", "items": "private-schema"},
        {"type": "object", "properties": []},
        {"type": "object", "properties": None},
        {"type": "object", "properties": {"nested": False}},
        {"type": "object", "additionalProperties": None},
        {"type": "object", "additionalProperties": 0},
        {"type": "string", "$defs": []},
        {"type": "string", "$defs": {"Value": False}},
        {"type": "string", "definitions": False},
        {"anyOf": {}},
        {"anyOf": []},
        {"anyOf": [False]},
        {"allOf": {}},
        {"allOf": []},
        {"allOf": [None]},
        {"$ref": None},
        {"$ref": "#/$defs/Missing"},
        {"type": False},
        {"type": []},
        {"type": ["string", False]},
        {"type": "private-type"},
        {"type": "string", "format": []},
        {"type": "string", "pattern": {}},
        {"type": "string", "minLength": True},
        {"type": "number", "minimum": "0"},
        {"type": "number", "maximum": float("inf")},
        {"type": "number", "multipleOf": 0},
        {"type": "object", "properties": {}, "required": "private-required"},
    ],
)
@pytest.mark.parametrize("entry", ["single", "agent"])
async def test_strict_output_rejects_unsupported_schema_shapes(monkeypatch, field, entry):
    schema = {"type": "object", "properties": {"value": field}}
    original = deepcopy(schema)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=_response('{"value":"ok"}'))

    provider, _client = _provider(monkeypatch, respond)
    model = provider.get_model("test-model")
    contract = OutputContract("output", schema, json.loads)
    try:
        if entry == "single":
            operation = model.complete(ModelRequest("Check", output=contract))
        else:
            operation = create_agent_engine().run(model, AgentRequest(name="Check", instructions="Check", input="Check", output=contract))
        with pytest.raises(EngineError) as failure:
            await operation
        assert failure.value.category == "configuration"
        assert "private" not in str(failure.value)
        assert requests == []
        assert schema == original
    finally:
        await provider.aclose()


class _ChunkedSseStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.iterator_closed = asyncio.Event()
        self.response_closed = asyncio.Event()

    async def __aiter__(self):
        try:
            for chunk in self.chunks:
                yield chunk
                await asyncio.sleep(0)
        finally:
            self.iterator_closed.set()

    async def aclose(self) -> None:
        self.response_closed.set()


class _RetrySseStream(httpx.AsyncByteStream):
    def __init__(self, chunks=(), *, failure=None, close_failure=None, order=None, label="stream", body_gate=None, close_gate=None):
        self.chunks = chunks
        self.failure = failure
        self.close_failure = close_failure
        self.order = order if order is not None else []
        self.label = label
        self.body_gate = body_gate
        self.close_gate = close_gate
        self.body_entered = asyncio.Event()
        self.close_entered = asyncio.Event()
        self.closed = asyncio.Event()

    async def __aiter__(self):
        self.body_entered.set()
        if self.body_gate is not None:
            await self.body_gate.wait()
        for chunk in self.chunks:
            yield chunk
        if self.failure is not None:
            raise self.failure

    async def aclose(self):
        self.close_entered.set()
        if self.close_gate is not None:
            await self.close_gate.wait()
        if self.close_failure is not None:
            raise self.close_failure
        self.order.append(f"close:{self.label}")
        self.closed.set()


def _retry_clock(monkeypatch):
    backend = importlib.import_module("fsq_agent.agent_engine._openai_backend")
    waits = []
    real_sleep = asyncio.sleep

    async def sleep(delay):
        if delay:
            waits.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(backend.asyncio, "sleep", sleep)
    return waits


def _retry_http_stream(stream):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)


def _sse_bytes(events):
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


@pytest.mark.parametrize("profile", ["openai", "kimi"])
async def test_stream_retry_discards_partial_tools_and_preserves_previous_history(monkeypatch, profile):
    waits = _retry_clock(monkeypatch)
    payloads, calls, events, order, parsed, filters = [], [], [], [], [], []
    prior = {"type": "function_call", "id": "fc_prior", "call_id": "call_prior", "name": "observe", "arguments": "{}", "status": "completed"}
    discarded = {**prior, "id": "fc_discarded", "call_id": "call_discarded"}
    first = _response()
    first["output"] = [prior]
    partial = _RetrySseStream(
        [_sse_bytes([{"type": "response.output_item.done", "sequence_number": 1, "output_index": 0, "item": discarded}])],
        failure=httpx.ReadError("credential-body-canary"),
        order=order,
        label="broken",
    )

    def respond(request):
        payloads.append(json.loads(request.content))
        order.append(f"request:{len(payloads)}")
        if len(payloads) == 1:
            return _http_response(first, stream=True)
        if len(payloads) == 2:
            return _retry_http_stream(partial)
        assert partial.closed.is_set()
        return _http_response(_response("execution draft" if profile == "kimi" and len(payloads) == 3 else '{"value":1}'), stream=True)

    async def invoke(call):
        calls.append(call.call_id)
        return "actual prior tool output"

    async def observe(event):
        events.append(event)

    def parse(text):
        parsed.append(text)
        return json.loads(text)

    def filter_outputs(entries):
        filters.append(entries)
        return {entry.entry_id: "filtered prior tool output" for entry in entries}

    provider, _client = _provider(monkeypatch, respond, responses_profile=profile, sdk_retries=2)
    try:
        result = await create_agent_engine().run(
            provider.get_model("kimi-k3" if profile == "kimi" else "gpt-5.2"),
            AgentRequest(
                "retry",
                "Keep instructions",
                "same input",
                tools=(ToolBinding("observe", "Observe", {}, invoke),),
                output=OutputContract("Final", {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse),
                stream=True,
                max_turns=3 if profile == "kimi" else 2,
                reasoning_effort="high",
                tool_output_filter=filter_outputs,
            ),
            on_event=observe,
        )
        assert result.final_output == {"value": 1}
        assert calls == ["call_prior"]
        assert parsed == ['{"value":1}']
        assert waits == [1]
        assert payloads[1] == payloads[2]
        assert [item["output"] for item in payloads[2]["input"] if item.get("type") == "function_call_output"] == ["filtered prior tool output"]
        assert all(item.get("call_id") != "call_discarded" for payload in payloads for item in payload["input"])
        assert order.index("close:broken") < order.index("request:3")
        assert [(event.kind, event.call_id) for event in events if event.kind in {"tool_called", "tool_output"}] == [("tool_called", "call_prior"), ("tool_output", "call_prior")]
        assert len(filters) == (3 if profile == "kimi" else 2)
        assert result.usage.requests == (3 if profile == "kimi" else 2)
        if profile == "kimi":
            assert not payloads[-1].get("tools")
            assert payloads[-1]["text"]["format"]["type"] == "json_schema"
        assert [event.text for event in events if event.kind == "message"] == ['{"value":1}']
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "fault,category,reason,identifier",
    [
        ("connect", "unavailable", "connection_error", "ConnectError"),
        ("reset", "unavailable", "connection_error", "ConnectionResetError"),
        ("read", "unavailable", "read_error", "ReadError"),
        ("protocol", "unavailable", "remote_protocol_error", "RemoteProtocolError"),
        ("incomplete", "unavailable", "incomplete_read", "IncompleteRead"),
        ("timeout", "timeout", "timeout", "ReadTimeout"),
        ("connect_timeout", "timeout", "timeout", "ConnectTimeout"),
        ("429", "rate_limit", "rate_limit", "APIStatusError"),
        ("503", "unavailable", "service_unavailable", "APIStatusError"),
    ],
)
async def test_stream_retry_exhaustion_is_bounded_and_sanitizes_causal_graph(monkeypatch, caplog, fault, category, reason, identifier):
    import traceback
    from http.client import IncompleteRead

    waits = _retry_clock(monkeypatch)
    requests, streams = [], []
    canary = "secret-token-header-cookie-body-url-canary"

    def respond(request):
        requests.append(request)
        if fault.isdigit():
            return httpx.Response(int(fault), headers={"x-private": canary}, json={"error": {"message": canary}})
        errors = {
            "connect": httpx.ConnectError,
            "reset": ConnectionResetError,
            "read": httpx.ReadError,
            "protocol": httpx.RemoteProtocolError,
            "timeout": httpx.ReadTimeout,
            "connect_timeout": httpx.ConnectTimeout,
        }
        error = IncompleteRead(canary.encode(), 100) if fault == "incomplete" else errors[fault](canary)
        if fault in {"connect", "connect_timeout"}:
            raise error
        stream = _RetrySseStream(failure=error)
        streams.append(stream)
        return _retry_http_stream(stream)

    provider, _client = _provider(monkeypatch, respond, sdk_retries=2)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", canary, stream=True, max_turns=1))
        error = failure.value
        assert (error.category, error.reason) == (category, reason)
        expected_status = int(fault) if fault.isdigit() else None if fault in {"connect", "connect_timeout"} else 200
        assert error.status_code == expected_status
        assert len(requests) == 4
        assert waits == [1, 2, 4]
        assert all(stream.closed.is_set() for stream in streams)
        assert error.__cause__ is not None
        assert identifier in str(error.__cause__)
        pending, seen = [error], set()
        while pending:
            current = pending.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            assert canary not in str(current) + repr(current) + repr(getattr(current, "__dict__", {}))
            assert not isinstance(current, (httpx.HTTPError,))
            pending.extend(link for link in (current.__cause__, current.__context__) if link is not None)
        assert canary not in "".join(traceback.format_exception(error))
        assert canary not in caplog.text
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "header,expected",
    [
        ("3", 3),
        ("99", 4),
        ("0", 1),
        ("-1", 1),
        ("not a date", 1),
        ("Wed, 01 Jan 2025 00:00:03 GMT", 3),
        ("Wed, 01 Jan 2025 00:00:59 GMT", 4),
        ("Tue, 31 Dec 2024 23:59:59 GMT", 1),
        ("Wed Jan  1 00:00:03 2025", 3),
    ],
)
async def test_stream_retry_after_is_capped_and_supports_http_dates(monkeypatch, header, expected):
    waits = _retry_clock(monkeypatch)
    backend = importlib.import_module("fsq_agent.agent_engine._openai_backend")
    monkeypatch.setattr(backend, "time", lambda: 1735689600)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(429, headers={"retry-after": header}, json={"error": {"message": "busy"}}) if len(requests) == 1 else _http_response(_response(), stream=True)

    provider, _client = _provider(monkeypatch, respond, sdk_retries=2)
    try:
        result = await create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True, max_turns=1))
        assert result.final_output == "done"
        assert waits == [expected]
        assert len(requests) == 2
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "fault,category",
    [
        ("401", "authentication"),
        ("403", "authentication"),
        ("400", "runtime"),
        ("404", "unavailable"),
        ("authentication", "authentication"),
        ("failed_authentication", "authentication"),
        ("schema", "invalid_output"),
        ("refusal", "refusal"),
        ("filter", "incomplete"),
        ("malformed", "invalid_output"),
        ("invalid_completed", "invalid_output"),
        ("partial_refusal", "refusal"),
        ("refusal_with_error", "refusal"),
        ("parser", "invalid_output"),
        ("programmer", "runtime"),
        ("programmer_context", "runtime"),
    ],
)
async def test_stream_deterministic_rejections_do_not_retry(monkeypatch, fault, category):
    waits = _retry_clock(monkeypatch)
    requests, events, parsed = [], [], []

    def respond(request):
        requests.append(request)
        if fault.isdigit():
            return httpx.Response(int(fault), json={"error": {"message": "private rejection"}})
        if fault == "programmer":
            raise RuntimeError("private programmer detail")
        if fault == "programmer_context":
            error = RuntimeError("private programming failure")
            error.__context__ = httpx.ReadError("private transport context")
            raise error from None
        if fault == "partial_refusal":
            return _sse_response([{"type": "response.refusal.done", "sequence_number": 0, "item_id": "msg_refusal", "output_index": 0, "content_index": 0, "refusal": "private refusal"}])
        if fault == "refusal_with_error":
            response = _response()
            response["output"][0]["content"] = [{"type": "refusal", "refusal": "private refusal"}]
            return _sse_response(
                [{"type": "error", "sequence_number": 0, "code": "unknown", "message": "private error", "param": None}, {"type": "response.completed", "sequence_number": 1, "response": response}]
            )
        if fault == "failed_authentication":
            response = _response()
            response.update(status="failed", error={"code": "invalid_api_key", "message": "private authentication"})
            return _sse_response([{"type": "response.failed", "sequence_number": 0, "response": response}])
        if fault == "malformed":
            return _retry_http_stream(_RetrySseStream([b"event: response.completed\ndata: {\n\n"]))
        if fault in {"authentication", "schema", "refusal", "filter"}:
            codes = {"authentication": "invalid_api_key", "schema": "invalid_json_schema", "refusal": "refusal", "filter": "content_filter"}
            return _sse_response([{"type": "error", "sequence_number": 0, "code": codes[fault], "message": "private rejection", "param": None}])
        response = _response("not valid JSON")
        if fault == "invalid_completed":
            response["output"] = "invalid protocol data"
        return _http_response(response, stream=True)

    async def observe(event):
        events.append(event)

    def parse(text):
        parsed.append(text)
        return json.loads(text)

    provider, _client = _provider(monkeypatch, respond, sdk_retries=2)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(
                provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True, output=OutputContract("Final", {"type": "object", "properties": {}}, parse)), on_event=observe
            )
        assert failure.value.category == category
        assert len(requests) == 1
        assert waits == []
        assert parsed == (["not valid JSON"] if fault == "parser" else [])
        if fault != "parser":
            assert [event.kind for event in events] == ["agent_started"]
    finally:
        await provider.aclose()


@pytest.mark.parametrize("phase", ["body", "backoff", "closure", "completed_closure"])
async def test_stream_retry_cancellation_settles_owned_stream(monkeypatch, phase):
    requests, waits = [], []
    gate = asyncio.Event()
    backoff_entered = asyncio.Event()
    stream = _RetrySseStream(
        [_sse_bytes([{"type": "response.completed", "sequence_number": 0, "response": _response()}])] if phase == "completed_closure" else (),
        failure=None if phase == "completed_closure" else httpx.ReadError("private body error"),
        body_gate=gate if phase == "body" else None,
        close_gate=gate if phase in {"closure", "completed_closure"} else None,
    )
    backend = importlib.import_module("fsq_agent.agent_engine._openai_backend")
    real_sleep = asyncio.sleep

    async def sleep(delay):
        waits.append(delay)
        backoff_entered.set()
        await gate.wait()

    if phase == "backoff":
        monkeypatch.setattr(backend.asyncio, "sleep", sleep)

    def respond(request):
        requests.append(request)
        return _retry_http_stream(stream)

    provider, client = _provider(monkeypatch, respond)
    execution = asyncio.create_task(create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True)))
    try:
        await (stream.body_entered if phase == "body" else stream.close_entered if phase in {"closure", "completed_closure"} else backoff_entered).wait()
        execution.cancel("primary cancellation")
        await real_sleep(0)
        if phase in {"closure", "completed_closure"}:
            assert not execution.done()
            assert not client.is_closed
            gate.set()
        with pytest.raises(asyncio.CancelledError):
            await execution
        assert len(requests) == 1
        assert stream.closed.is_set()
        assert waits == ([1] if phase == "backoff" else [])
    finally:
        gate.set()
        if not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        await provider.aclose()


async def test_stream_implicit_close_failure_never_retries_or_delivers_output(monkeypatch):
    waits = _retry_clock(monkeypatch)
    requests, events = [], []
    stream = _RetrySseStream([_sse_bytes([{"type": "response.completed", "sequence_number": 0, "response": _response()}])], close_failure=RuntimeError("private cleanup canary"))

    def respond(request):
        requests.append(request)
        return _retry_http_stream(stream)

    async def observe(event):
        events.append(event)

    provider, _client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True), on_event=observe)
        assert failure.value.category == "cleanup"
        assert failure.value.__context__ is None
        assert len(requests) == 1
        assert waits == []
        assert [event.kind for event in events] == ["agent_started"]
    finally:
        stream.close_failure = None
        await stream.aclose()
        await provider.aclose()


def test_stream_body_interruption_settles_before_propagating(monkeypatch):
    loop = asyncio.new_event_loop()
    requests = []
    interruption = KeyboardInterrupt("synthetic interruption")
    stream = _RetrySseStream(failure=interruption)

    def respond(request):
        requests.append(request)
        return _retry_http_stream(stream)

    provider, _client = _provider(monkeypatch, respond)

    async def exercise():
        try:
            try:
                await create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True))
            except KeyboardInterrupt as error:
                assert stream.closed.is_set()
                return error
            raise AssertionError("Interruption was not propagated")
        finally:
            await provider.aclose()

    try:
        assert loop.run_until_complete(exercise()) is interruption
        assert len(requests) == 1
        assert not asyncio.all_tasks(loop)
    finally:
        loop.close()


async def test_stream_retry_cleanup_failure_preserves_primary_and_prevents_new_attempt(monkeypatch):
    waits = _retry_clock(monkeypatch)
    requests = []
    stream = _RetrySseStream(failure=httpx.ReadTimeout("private primary"), close_failure=RuntimeError("private cleanup"))

    def respond(request):
        requests.append(request)
        return _retry_http_stream(stream)

    provider, _client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("gpt-5.2"), AgentRequest("retry", "test", "test", stream=True))
        assert (failure.value.category, failure.value.reason) == ("timeout", "timeout")
        assert "cleanup" in " ".join(failure.value.__notes__)
        assert "private" not in str(failure.value) + str(failure.value.__cause__) + " ".join(failure.value.__notes__)
        assert len(requests) == 1
        assert waits == []
    finally:
        stream.close_failure = None
        await provider.aclose()


@pytest.mark.parametrize("fault", ["timeout", "429", "503", "error", "nested_error", "missing"])
async def test_stream_retry_recovers_only_a_complete_response(monkeypatch, fault):
    waits = _retry_clock(monkeypatch)
    payloads, events, parsed = [], [], []

    def respond(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            if fault.isdigit():
                return httpx.Response(int(fault), json={"error": {"message": "temporary"}})
            if fault == "timeout":
                return _retry_http_stream(_RetrySseStream(failure=httpx.ReadTimeout("private timeout")))
            if fault in {"error", "nested_error"}:
                error = {"code": "unrecognized_provider_error", "message": "private server error"}
                return _sse_response([{"type": "error", "sequence_number": 0, **({"error": error} if fault == "nested_error" else error)}])
            return _sse_response([{"type": "response.created", "sequence_number": 0, "response": _response("discarded output")}])
        return _http_response(_response('{"value":1}'), stream=True)

    async def observe(event):
        events.append(event)

    def parse(text):
        parsed.append(text)
        return json.loads(text)

    provider, _client = _provider(monkeypatch, respond, sdk_retries=2)
    try:
        result = await create_agent_engine().run(
            provider.get_model("gpt-5.2"),
            AgentRequest(
                "retry",
                "test",
                "test",
                stream=True,
                max_turns=1,
                output=OutputContract("Final", {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse),
            ),
            on_event=observe,
        )
        assert result.final_output == {"value": 1}
        assert payloads[0] == payloads[1]
        assert waits == [1]
        assert parsed == ['{"value":1}']
        assert [event.text for event in events if event.kind == "message"] == ['{"value":1}']
    finally:
        await provider.aclose()


async def test_kimi_streamed_finalization_retry_never_replays_tool_execution(monkeypatch):
    waits = _retry_clock(monkeypatch)
    payloads, calls, parsed, events = [], [], [], []
    first = _response()
    first["output"] = [{"type": "function_call", "id": "fc_actual", "call_id": "call_actual", "name": "observe", "arguments": "{}", "status": "completed"}]
    broken = _RetrySseStream(failure=httpx.RemoteProtocolError("private finalization error"))

    def respond(request):
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return _http_response(first, stream=True)
        if len(payloads) == 2:
            return _http_response(_response("Actual observation retained."), stream=True)
        if len(payloads) == 3:
            return _retry_http_stream(broken)
        assert broken.closed.is_set()
        return _http_response(_response('{"value":1}'), stream=True)

    async def invoke(call):
        calls.append(call.call_id)
        return "Actual observation"

    def parse(text):
        parsed.append(text)
        return json.loads(text)

    async def observe(event):
        events.append(event)

    provider, _client = _provider(monkeypatch, respond, responses_profile="kimi", sdk_retries=2)
    try:
        result = await create_agent_engine().run(
            provider.get_model("kimi-k3"),
            AgentRequest(
                "retry",
                "test",
                "test",
                stream=True,
                max_turns=3,
                tools=(ToolBinding("observe", "Observe", {}, invoke),),
                output=OutputContract("Final", {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"], "additionalProperties": False}, parse),
            ),
            on_event=observe,
        )
        assert result.final_output == {"value": 1}
        assert waits == [1]
        assert calls == ["call_actual"]
        assert len(payloads) == 4
        assert payloads[2] == payloads[3]
        assert all(not payload.get("tools") and payload["text"]["format"]["type"] == "json_schema" for payload in payloads[2:])
        assert any(item.get("output") == "Actual observation" for item in payloads[3]["input"])
        assert parsed == ['{"value":1}']
        assert [event.text for event in events if event.kind == "message"] == ['{"value":1}']
        assert result.usage.requests == 3
    finally:
        await provider.aclose()


@pytest.mark.parametrize("entry", ["direct", "nonstream"])
async def test_stream_retry_policy_does_not_change_other_responses_sdk_attempts(monkeypatch, entry):
    _retry_clock(monkeypatch)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(503, json={"error": {"message": "temporary"}})

    provider, _client = _provider(monkeypatch, respond, sdk_retries=2)
    try:
        model = provider.get_model("gpt-5.2")
        operation = model.complete(ModelRequest("test")) if entry == "direct" else create_agent_engine().run(model, AgentRequest("test", "test", "test", max_turns=1))
        with pytest.raises(EngineError) as failure:
            await operation
        assert failure.value.category == "unavailable"
        assert len(requests) == 3
        assert all(not json.loads(request.content).get("stream") for request in requests)
    finally:
        await provider.aclose()


def test_stream_consumes_terminal_event_before_event_loop_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.new_event_loop()
    loop_errors = []
    loop.set_exception_handler(lambda owner, context: loop_errors.append(context))

    async def exercise():
        response = _response()
        completed = {"type": "response.completed", "sequence_number": 0, "response": response}
        stream = _ChunkedSseStream(
            [
                f"event: response.completed\ndata: {json.dumps(completed)}\n\n".encode(),
                b"data: [DONE]\n\n",
            ]
        )
        provider, _client = _provider(
            monkeypatch,
            lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream),
        )
        try:
            result = await create_agent_engine().run(
                provider.get_model("test-model"),
                AgentRequest(name="stream", instructions="test", input="test", stream=True),
            )
            return result, stream
        finally:
            await provider.aclose()

    try:
        result, stream = loop.run_until_complete(exercise())
        assert result.final_output == "done"
        assert stream.iterator_closed.is_set()
        assert stream.response_closed.is_set()
        gc.collect()
        loop.run_until_complete(loop.shutdown_asyncgens())
        assert not asyncio.all_tasks(loop)
        assert loop_errors == []
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()


@pytest.mark.parametrize("stream", [False, True])
async def test_agent_tool_loop_output_contract_events_and_context(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    payloads: list[dict] = []
    calls: list[ToolCall] = []
    entries: list[ToolOutputEntry] = []
    events: list[AgentEvent] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        response = _response('{"value":"done"}')
        if len(payloads) == 1:
            response["output"] = [{"id": "fc_test", "type": "function_call", "name": "echo", "call_id": "call_test", "arguments": '{"text":"hello"}', "status": "completed"}]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        calls.append(call)
        return "original tool output"

    def trim(outputs: tuple[ToolOutputEntry, ...]) -> dict[int, str]:
        entries.extend(outputs)
        return {entry.entry_id: "bounded preview" for entry in outputs}

    async def on_event(event: AgentEvent) -> None:
        events.append(event)

    provider, client = _provider(monkeypatch, respond)
    tool = ToolBinding(
        name="echo",
        description="Echo text",
        parameters_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False},
        invoke=invoke,
    )
    request = AgentRequest(
        name="test",
        instructions="Do the task.",
        input="run",
        tools=(tool,),
        output=OutputContract(name="FinalOutput", schema=_FinalOutput.model_json_schema(), parse=_FinalOutput.model_validate_json),
        stream=stream,
        tool_output_filter=trim,
    )
    try:
        result = await create_agent_engine().run(provider.get_model("test-model"), request, on_event=on_event)
        assert isinstance(result.final_output, _FinalOutput)
        assert result.final_output.value == "done"
        assert calls == [ToolCall(name="echo", arguments={"text": "hello"}, call_id="call_test")]
        assert len(payloads) == 2
        for payload in payloads:
            assert payload["reasoning"]["effort"] == "medium"
            assert payload["text"]["verbosity"] == "medium"
            assert payload["text"]["format"]["type"] == "json_schema"
            assert payload["text"]["format"]["name"] == "final_output"
            assert payload["include"] == []
        assert entries[0].call_id == "call_test"
        assert entries[0].output == "original tool output"
        output = next(item for item in payloads[1]["input"] if item.get("type") == "function_call_output")
        assert output["call_id"] == "call_test"
        assert output["output"] == "bounded preview"
        if stream:
            tool_events = [event for event in events if event.kind in {"tool_called", "tool_output"}]
            assert [event.kind for event in tool_events] == ["tool_called", "tool_output"]
            assert all(event.call_id == "call_test" and event.tool_name == "echo" for event in tool_events)
            assert tool_events[0].arguments == {"text": "hello"}
        assert not client.is_closed
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("stream", [False, True])
async def test_parallel_tools_keep_model_order_and_private_history(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    payloads = []
    events = []
    completed = []
    first_started = asyncio.Event()
    second_finished = asyncio.Event()
    reasoning = {"type": "reasoning", "id": "reason_test", "summary": [{"type": "summary_text", "text": "Public summary."}], "encrypted_content": "opaque-private-state"}

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        response = _response('{"value":"done"}')
        if len(payloads) == 1:
            response["output"] = [
                reasoning,
                {"id": "fc_first", "type": "function_call", "name": "echo", "call_id": "call_first", "arguments": "{}", "status": "completed"},
                {"id": "fc_second", "type": "function_call", "name": "echo", "call_id": "call_second", "arguments": "{}", "status": "completed"},
                _response('{"value":"not final"}')["output"][0],
            ]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        if call.call_id == "call_first":
            first_started.set()
            await second_finished.wait()
        else:
            await first_started.wait()
            second_finished.set()
        completed.append(call.call_id)
        return call.call_id

    async def on_event(event: AgentEvent) -> None:
        events.append(event)

    provider, _client = _provider(monkeypatch, respond)
    request = AgentRequest(
        name="parallel",
        instructions="Execute tools.",
        input="run",
        tools=(ToolBinding(name="echo", description="Echo", parameters_schema={"type": "object", "properties": {}}, invoke=invoke),),
        output=OutputContract(name="Final", schema=_FinalOutput.model_json_schema(), parse=_FinalOutput.model_validate_json),
        stream=stream,
    )
    try:
        result = await asyncio.wait_for(create_agent_engine().run(provider.get_model("test-model"), request, on_event=on_event), timeout=5)
        assert result.final_output.value == "done"
        assert completed == ["call_second", "call_first"]
        assert len(payloads) == 2
        outputs = [item for item in payloads[1]["input"] if item.get("type") == "function_call_output"]
        assert [(item["call_id"], item["output"]) for item in outputs] == [("call_first", "call_first"), ("call_second", "call_second")]
        retained = next(item for item in payloads[1]["input"] if item.get("type") == "reasoning")
        assert retained["encrypted_content"] == "opaque-private-state"
        assert result.usage is not None
        assert result.usage.requests == 2
        assert result.usage.total_tokens == 10
        if stream:
            assert [(event.kind, event.call_id) for event in events if event.kind in {"tool_called", "tool_output"}] == [
                ("tool_called", "call_first"),
                ("tool_called", "call_second"),
                ("tool_output", "call_first"),
                ("tool_output", "call_second"),
            ]
            assert [event.text for event in events if event.kind == "reasoning_summary"] == ["Public summary."]
        else:
            assert events == []
    finally:
        await provider.aclose()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("tool_only", [False, True])
async def test_turn_limit_counts_model_turns(monkeypatch: pytest.MonkeyPatch, stream: bool, tool_only: bool) -> None:
    payloads = []
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        response = _response("")
        if tool_only:
            response["output"] = [{"id": f"fc_{len(payloads)}", "type": "function_call", "name": "echo", "call_id": f"call_{len(payloads)}", "arguments": "{}", "status": "completed"}]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        calls.append(call.call_id)
        return "continue"

    provider, _client = _provider(monkeypatch, respond)
    request = AgentRequest(
        name="limited",
        instructions="Return structured output.",
        input="run",
        tools=(ToolBinding(name="echo", description="Echo", parameters_schema={"type": "object", "properties": {}}, invoke=invoke),),
        output=OutputContract(name="Final", schema=_FinalOutput.model_json_schema(), parse=_FinalOutput.model_validate_json),
        max_turns=2,
        stream=stream,
    )
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("test-model"), request)
        assert failure.value.category == "max_turns"
        assert len(payloads) == 2
        assert calls == (["call_1", "call_2"] if tool_only else [])
    finally:
        await provider.aclose()


@pytest.mark.parametrize("terminal", ["response.failed", "response.incomplete", "error", "missing"])
async def test_stream_terminal_failures_do_not_complete(monkeypatch: pytest.MonkeyPatch, terminal: str) -> None:
    response = _response("private terminal output")
    response["status"] = "in_progress"
    events = [{"type": "response.created", "sequence_number": 0, "response": response}]
    if terminal == "error":
        events.append({"type": "error", "sequence_number": 1, "code": "server_error", "message": "private terminal detail", "param": None})
    elif terminal != "missing":
        response = {**response, "status": terminal.removeprefix("response.")}
        if terminal == "response.incomplete":
            response["incomplete_details"] = {"reason": "content_filter"}
        else:
            response["error"] = {"code": "server_error", "message": "private terminal detail"}
        events.append({"type": terminal, "sequence_number": 1, "response": response})
    requests = []
    waits = _retry_clock(monkeypatch)

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _sse_response(events)

    provider, client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="stream", instructions="test", input="test", stream=True))
        assert failure.value.category == ("incomplete" if terminal == "response.incomplete" else "unavailable" if terminal in {"error", "missing"} else "invalid_output")
        if terminal == "response.incomplete":
            assert failure.value.reason == "content_filter"
        assert "private terminal" not in str(failure.value)
        assert len(requests) == (4 if terminal in {"error", "missing"} else 1)
        assert waits == ([1, 2, 4] if terminal in {"error", "missing"} else [])
        if terminal in {"error", "missing"}:
            assert failure.value.reason == ("stream_error" if terminal == "error" else "stream_incomplete")
    finally:
        await provider.aclose()
    assert client.is_closed


async def test_stream_item_events_do_not_duplicate_tool_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []
    calls = []
    events = []
    tool_item = {"id": "fc_incremental", "type": "function_call", "name": "echo", "call_id": "call_incremental", "arguments": "{}", "status": "completed"}

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = _response()
        if len(requests) != 1:
            return _http_response(response, stream=True)
        response["output"] = [tool_item]
        return _sse_response(
            [
                {"type": "response.created", "sequence_number": 0, "response": {**response, "output": [], "status": "in_progress"}},
                {"type": "response.output_item.added", "sequence_number": 1, "output_index": 0, "item": {**tool_item, "arguments": "", "status": "in_progress"}},
                {"type": "response.function_call_arguments.delta", "sequence_number": 2, "output_index": 0, "item_id": "fc_incremental", "delta": "{"},
                {"type": "response.function_call_arguments.done", "sequence_number": 3, "output_index": 0, "item_id": "fc_incremental", "arguments": "{}"},
                {"type": "response.output_item.done", "sequence_number": 4, "output_index": 0, "item": tool_item},
                {"type": "response.completed", "sequence_number": 5, "response": response},
            ]
        )

    async def invoke(call: ToolCall) -> str:
        calls.append(call)
        return "done"

    async def on_event(event: AgentEvent) -> None:
        events.append(event)

    provider, _client = _provider(monkeypatch, respond)
    request = AgentRequest(name="stream", instructions="test", input="test", tools=(ToolBinding(name="echo", description="Echo", parameters_schema={}, invoke=invoke),), stream=True)
    try:
        result = await create_agent_engine().run(provider.get_model("test-model"), request, on_event=on_event)
        assert result.final_output == "done"
        assert calls == [ToolCall(name="echo", call_id="call_incremental", arguments={})]
        assert [event.kind for event in events if event.kind.startswith("tool_")] == ["tool_called", "tool_output"]
        assert len(requests) == 2
    finally:
        await provider.aclose()


async def test_agent_invalid_output_is_neutral_error(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, _client = _provider(monkeypatch, lambda request: httpx.Response(200, json=_response('{"value": []}')))
    request = AgentRequest(name="test", instructions="Return JSON.", input="run", output=OutputContract(name="Final", schema=_FinalOutput.model_json_schema(), parse=_FinalOutput.model_validate_json))
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("test-model"), request)
        assert failure.value.category == "invalid_output"
    finally:
        await provider.aclose()


async def test_agent_rejects_incompatible_model_before_invoking_it() -> None:
    class OtherModel:
        async def complete(self, request: ModelRequest) -> ModelResult:
            raise AssertionError("Incompatible model must not be invoked")

    with pytest.raises(EngineError) as failure:
        await create_agent_engine().run(OtherModel(), AgentRequest(name="test", instructions="test", input="test"))
    assert failure.value.category == "incompatible_model"


async def test_cancelled_single_request_releases_provider_for_close(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(200, json=_response())

    provider, client = _provider(monkeypatch, respond)
    task = asyncio.create_task(provider.get_model("test-model").complete(ModelRequest(input="wait")))
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await provider.aclose()
    assert client.is_closed


async def test_cancelled_streamed_agent_closes_model_work_before_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return _http_response(_response(), stream=True)

    provider, client = _provider(monkeypatch, respond)
    task = asyncio.create_task(create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="test", instructions="wait", input="wait", stream=True)))
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert cancelled.is_set()
    await provider.aclose()
    assert client.is_closed


async def test_stream_consumer_failure_cleans_up_without_restarting(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _http_response(_response(), stream=True)

    async def on_event(event: AgentEvent) -> None:
        if event.kind == "message":
            raise ValueError("private consumer detail")

    provider, client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="test", instructions="test", input="test", stream=True), on_event=on_event)
        assert "private consumer detail" not in str(failure.value)
        assert len(requests) == 1
    finally:
        await provider.aclose()
    assert client.is_closed


async def test_provider_rejects_foreign_event_loop_and_concurrent_use(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(200, json=_response())

    provider, client = _provider(monkeypatch, respond)
    model = provider.get_model("test-model")
    task = asyncio.create_task(model.complete(ModelRequest(input="first")))
    await asyncio.wait_for(entered.wait(), timeout=5)
    try:
        with pytest.raises(EngineError, match="already in use"):
            await model.complete(ModelRequest(input="concurrent"))

        def foreign_call() -> None:
            with pytest.raises(EngineError, match="another event loop"):
                asyncio.run(model.complete(ModelRequest(input="foreign")))

        await asyncio.to_thread(foreign_call)
    finally:
        release.set()
        await task
        await provider.aclose()
    assert client.is_closed


def test_context_bridge_preserves_stage_order_ids_and_private_items() -> None:
    from fsq_agent.agent_engine._context import ModelInputFilter
    from fsq_agent.agent_engine._openai_backend import OpenAIConversation

    items = [
        {"role": "user", "content": "first"},
        {"type": "function_call", "name": "observe", "call_id": "old-call", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "old-call", "output": "old output " * 100},
        {"role": "user", "content": "second"},
        {"type": "reasoning", "id": "private-reasoning", "encrypted_content": "opaque-state", "summary": []},
        {"type": "function_call", "name": "observe", "call_id": "new-call", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "new-call", "output": "new output " * 100},
    ]
    original = deepcopy(items)
    observed = []

    def filter_outputs(entries: tuple[ToolOutputEntry, ...]) -> dict[int, str]:
        observed.extend(entries)
        return {entries[-1].entry_id: "new bounded output"}

    bridge = ModelInputFilter(filter_outputs)
    conversation = OpenAIConversation(None, "test-model", AgentRequest(name="test", input="first", instructions="instructions"))
    conversation.history = items
    result = conversation.filtered_input(bridge(conversation.tool_outputs()))

    assert observed[0].output == original[2]["output"]
    assert observed[1].output == original[6]["output"]
    assert [entry.call_id for entry in observed] == ["old-call", "new-call"]
    assert result[4] == original[4]
    assert result[6] == {**original[6], "output": "new bounded output"}
    assert conversation.parameters["instructions"] == "instructions"
    assert len(result) == len(original)
    assert items == original


def test_context_bridge_rejects_replacing_non_tool_input() -> None:
    from fsq_agent.agent_engine._context import ModelInputFilter

    bridge = ModelInputFilter(lambda entries: {0: "replaced user content"})
    with pytest.raises(EngineError, match="known entries"):
        bridge(())


async def test_backend_accepts_real_macos_tool_schema_without_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.models import MacOSLaunchAppParams

    captured: list[dict] = []
    schema = MacOSLaunchAppParams.model_json_schema()
    original = deepcopy(schema)

    async def forbidden_tool(call: ToolCall) -> str:
        raise AssertionError("Schema-only test must not execute a tool")

    def respond(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json=_response())

    provider, _client = _provider(monkeypatch, respond)
    try:
        await create_agent_engine().run(
            provider.get_model("test-model"),
            AgentRequest(name="test", instructions="test", input="test", tools=(ToolBinding(name="launch_app", description="Launch app", parameters_schema=schema, invoke=forbidden_tool),)),
        )
        assert captured[0]["tools"][0]["strict"] is True
        assert "new_session" in captured[0]["tools"][0]["parameters"]["properties"]
        assert schema == original
    finally:
        await provider.aclose()


def _capture_tracing(monkeypatch: pytest.MonkeyPatch) -> tuple[list[dict], list[dict]]:
    from fsq_agent.agent_engine import _tracing

    traces = []
    spans = []

    async def capture(items):
        traces.extend(item for item in items if item["object"] == "trace")
        spans.extend(item for item in items if item["object"] == "trace.span")

    monkeypatch.setattr(_tracing, "_export", capture)
    return traces, spans


@pytest.mark.parametrize("stream", [False, True])
async def test_tracing_excludes_model_and_tool_payloads(monkeypatch: pytest.MonkeyPatch, stream: bool) -> None:
    traces, spans = _capture_tracing(monkeypatch)
    requests = []
    private_values = ["private instructions", "private model input", "private arguments", "private tool output", "private model output"]

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = _response(private_values[-1])
        if len(requests) == 1:
            response["output"] = [{"id": "fc_trace", "type": "function_call", "name": "echo", "call_id": "call_trace", "arguments": json.dumps({"text": private_values[2]}), "status": "completed"}]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        return private_values[3]

    tool = ToolBinding(
        name="echo", description="Echo", parameters_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False}, invoke=invoke
    )
    provider, _client = _provider(monkeypatch, respond)
    try:
        result = await create_agent_engine().run(
            provider.get_model("test-model"),
            AgentRequest(name="traced", instructions=private_values[0], input=private_values[1], tools=(tool,), tracing_enabled=True, stream=stream),
        )
        assert result.final_output == private_values[-1]
        assert traces
        assert spans
        assert len([span for span in spans if span["span_data"]["type"] == "response"]) == 2
        assert any(span["span_data"]["type"] == "function" for span in spans)
        serialized = json.dumps({"traces": traces, "spans": spans})
        assert all(value not in serialized for value in private_values)
    finally:
        await provider.aclose()


async def test_independent_engines_preserve_per_run_tracing_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    traces, spans = _capture_tracing(monkeypatch)
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def traced_response(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        response = _response()
        if len(calls) == 1:
            entered.set()
            await release.wait()
            response["output"] = [{"id": "fc_interleaved", "type": "function_call", "name": "echo", "call_id": "call_interleaved", "arguments": "{}", "status": "completed"}]
        return httpx.Response(200, json=response)

    async def invoke(call: ToolCall) -> str:
        return "done"

    traced_provider, _traced_client = _provider(monkeypatch, traced_response)
    tool = ToolBinding(name="echo", description="Echo", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke)
    traced_task = asyncio.create_task(
        create_agent_engine().run(traced_provider.get_model("test-model"), AgentRequest(name="traced", instructions="test", input="test", tools=(tool,), tracing_enabled=True))
    )
    await asyncio.wait_for(entered.wait(), timeout=5)
    silent_provider, _silent_client = _provider(monkeypatch, lambda request: httpx.Response(200, json=_response()))
    try:
        await create_agent_engine().run(silent_provider.get_model("test-model"), AgentRequest(name="silent", instructions="test", input="test", tracing_enabled=False))
        release.set()
        await asyncio.wait_for(traced_task, timeout=5)
        assert len(traces) == 1
        assert len([span for span in spans if span["span_data"]["type"] == "response"]) == 2
        assert len([span for span in spans if span["span_data"]["type"] == "function"]) == 1
    finally:
        release.set()
        await asyncio.gather(traced_task, return_exceptions=True)
        await traced_provider.aclose()
        await silent_provider.aclose()


@pytest.mark.parametrize("entry", ["complete", "agent", "streamed_agent"])
@pytest.mark.parametrize("failure_kind", ["incomplete", "incomplete_empty", "incomplete_item", "failed", "error", "refusal", "refusal_empty"])
async def test_shared_response_failures_stop_before_output_or_tools(monkeypatch: pytest.MonkeyPatch, entry: str, failure_kind: str) -> None:
    response = _response('{"value":"private partial output"}')
    requests = []
    events = []
    if failure_kind.startswith("incomplete"):
        response["incomplete_details"] = {"reason": "content_filter"}
        if failure_kind == "incomplete_item":
            response["output"][0]["status"] = "incomplete"
        else:
            response["status"] = "incomplete"
        if failure_kind == "incomplete_empty":
            response["output"] = []
        expected_category = "incomplete"
    elif failure_kind in {"failed", "error"}:
        if failure_kind == "failed":
            response["status"] = "failed"
        response["error"] = {"code": "server_error", "message": "private provider error"}
        expected_category = "invalid_output"
    else:
        response["output"][0]["content"].append({"type": "refusal", "refusal": "" if failure_kind == "refusal_empty" else "private refusal"})
        expected_category = "refusal"
    if entry != "complete":
        response["output"].append({"id": "fc_forbidden", "type": "function_call", "name": "forbidden", "call_id": "call_forbidden", "arguments": "{}", "status": "completed"})

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _http_response(response, stream=entry == "streamed_agent")

    async def forbidden(call: ToolCall) -> str:
        raise AssertionError("A failed model response must not execute tools")

    async def on_event(event: AgentEvent) -> None:
        events.append(event)

    provider, client = _provider(monkeypatch, respond)
    try:
        model = provider.get_model("test-model")
        if entry == "complete":
            operation = model.complete(ModelRequest(input="test"))
        else:
            request = AgentRequest(
                name="test",
                instructions="test",
                input="test",
                stream=entry == "streamed_agent",
                tools=(ToolBinding(name="forbidden", description="Forbidden", parameters_schema={}, invoke=forbidden),),
            )
            operation = create_agent_engine().run(model, request, on_event=on_event)
        with pytest.raises(EngineError) as failure:
            await operation
        assert failure.value.category == expected_category
        if expected_category == "incomplete":
            assert failure.value.reason == "content_filter"
        assert "private" not in str(failure.value)
        assert len(requests) == 1
        assert all(event.kind == "agent_started" for event in events)
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("configuration", ["tool_ref", "output_node"])
async def test_invalid_preflight_is_configuration_without_model_or_tool_effects(monkeypatch: pytest.MonkeyPatch, configuration: str) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_response())

    async def forbidden(call: ToolCall) -> str:
        raise AssertionError("Invalid configuration must not invoke a tool")

    schema = {"type": "object", "properties": {"field": {"$ref": "#/private_missing", "description": "private schema"}}} if configuration == "tool_ref" else {}
    output = OutputContract(name="Invalid", schema={"type": "object", "properties": {"private_field": False}}, parse=json.loads) if configuration == "output_node" else None
    request = AgentRequest(name="test", instructions="test", input="test", tools=(ToolBinding(name="unused", description="Unused", parameters_schema=schema, invoke=forbidden),), output=output)
    provider, client = _provider(monkeypatch, respond)
    try:
        with pytest.raises(EngineError) as failure:
            await create_agent_engine().run(provider.get_model("test-model"), request)
        assert failure.value.category == "configuration"
        assert "private" not in str(failure.value)
        assert requests == []
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("source", ["provider", "tool", "filter", "unknown_tool"])
@pytest.mark.parametrize("stream", [False, True])
async def test_trace_errors_never_export_private_exception_details(monkeypatch: pytest.MonkeyPatch, source: str, stream: bool) -> None:
    traces, spans = _capture_tracing(monkeypatch)
    private_detail = "private-error-detail-92837"
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if source == "provider":
            return httpx.Response(400, json={"error": {"message": private_detail, "type": "invalid_request_error"}})
        response = _response()
        response["output"] = [
            {"id": "fc_failure", "type": "function_call", "name": private_detail if source == "unknown_tool" else "echo", "call_id": "call_failure", "arguments": "{}", "status": "completed"}
        ]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        if source == "tool":
            raise RuntimeError(private_detail)
        return "tool result"

    def filter_output(entries):
        if source == "filter" and entries:
            raise RuntimeError(private_detail)
        return {}

    provider, _client = _provider(monkeypatch, respond)
    request = AgentRequest(
        name="error-test",
        instructions="test",
        input="test",
        tools=(ToolBinding(name="echo", description="Echo", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke),),
        tool_output_filter=filter_output,
        tracing_enabled=True,
        stream=stream,
    )
    try:
        with pytest.raises(EngineError):
            await create_agent_engine().run(provider.get_model("test-model"), request)
        assert any(span["error"] for span in spans)
        assert private_detail not in json.dumps({"traces": traces, "spans": spans})
    finally:
        await provider.aclose()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("arguments", ["", " ", "{", "[]", "null", '{"value":NaN}', '{"value":[Infinity]}', '{"value":{"nested":-Infinity}}'])
async def test_invalid_tool_input_returns_formatted_failure_without_execution(monkeypatch: pytest.MonkeyPatch, arguments: str, stream: bool) -> None:
    payloads = []
    failures = []
    events = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        response = _response("Handled invalid input.")
        if len(payloads) == 1:
            response["output"] = [{"id": "fc_invalid", "type": "function_call", "name": "echo", "call_id": "call_invalid", "arguments": arguments, "status": "completed"}]
        return _http_response(response, stream=stream)

    async def forbidden_invocation(call: ToolCall) -> str:
        raise AssertionError("Invalid input must not execute tools")

    async def on_invalid_input(failure) -> str:
        failures.append(failure)
        return json.dumps({"status": "failed", "tool_name": failure.name, "error": failure.message})

    async def on_event(event: AgentEvent) -> None:
        events.append(event)

    provider, _client = _provider(monkeypatch, respond)
    try:
        tool = ToolBinding(name="echo", description="Echo", parameters_schema={"type": "object", "properties": {}}, invoke=forbidden_invocation, on_invalid_input=on_invalid_input)
        result = await create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="test", instructions="test", input="test", tools=(tool,), stream=stream), on_event=on_event)
        assert result.final_output == "Handled invalid input."
        assert len(payloads) == 2
        assert len(failures) == 1
        assert failures[0].name == "echo"
        assert failures[0].call_id == "call_invalid"
        output = next(item for item in payloads[1]["input"] if item.get("type") == "function_call_output")
        assert output["call_id"] == "call_invalid"
        assert json.loads(output["output"])["status"] == "failed"
        if stream:
            assert next(event.arguments for event in events if event.kind == "tool_called") == arguments
    finally:
        await provider.aclose()


@pytest.mark.parametrize("interrupt_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("stream", [False, True])
def test_process_interruption_waits_for_sibling_cleanup(monkeypatch: pytest.MonkeyPatch, interrupt_type: type[BaseException], stream: bool) -> None:
    loop = asyncio.new_event_loop()
    started = asyncio.Event()
    blocked = asyncio.Event()
    cleanup_release = asyncio.Event()
    cleaned = asyncio.Event()
    interruption = interrupt_type("synthetic interrupt")
    response = _response()
    response["output"] = [{"id": f"fc_{name}", "type": "function_call", "name": name, "call_id": f"call_{name}", "arguments": "{}", "status": "completed"} for name in ("wait", "interrupt")]

    async def wait(call: ToolCall) -> str:
        started.set()
        try:
            await blocked.wait()
        finally:
            loop.call_soon(cleanup_release.set)
            await cleanup_release.wait()
            cleaned.set()
        return "unused"

    async def interrupt(call: ToolCall) -> str:
        await started.wait()
        raise interruption

    provider, client = _provider(monkeypatch, lambda request: _http_response(response, stream=stream))
    request = AgentRequest(
        name="interrupt",
        instructions="test",
        input="test",
        stream=stream,
        tools=tuple(ToolBinding(name=name, description=name, parameters_schema={}, invoke=invoke) for name, invoke in (("wait", wait), ("interrupt", interrupt))),
    )

    async def observe():
        try:
            await create_agent_engine().run(provider.get_model("test-model"), request)
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError) as error:
            return error
        return None

    execution = loop.create_task(observe())
    try:
        try:
            outcome = loop.run_until_complete(execution)
        except (KeyboardInterrupt, SystemExit):
            outcome = None
        assert outcome is interruption
        assert execution.done()
        assert cleaned.is_set()
        assert not asyncio.all_tasks(loop)
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(provider.aclose())
        loop.close()
    assert client.is_closed


@pytest.mark.parametrize("interrupt_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("has_primary", [False, True])
def test_stream_close_interruption_is_delivered_to_owner(interrupt_type: type[BaseException], has_primary: bool) -> None:
    from fsq_agent.agent_engine._runner import _close_stream

    loop = asyncio.new_event_loop()
    interruption = interrupt_type("synthetic close interrupt")
    primary = RuntimeError("primary error") if has_primary else None

    class InterruptedStream:
        async def close(self) -> None:
            raise interruption

    async def observe():
        try:
            await _close_stream(InterruptedStream(), primary)
        except (KeyboardInterrupt, SystemExit) as error:
            return error
        return None

    execution = loop.create_task(observe())
    try:
        escaped = False
        try:
            outcome = loop.run_until_complete(execution)
        except (KeyboardInterrupt, SystemExit):
            escaped = True
            outcome = None
        assert not escaped
        assert outcome is (None if has_primary else interruption)
        assert execution.done()
        assert not asyncio.all_tasks(loop)
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()


async def test_client_cleanup_failure_retains_resources_for_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, client = _provider(monkeypatch, lambda request: httpx.Response(200, json=_response()))
    await provider.get_model("test-model").complete(ModelRequest(input="test"))
    close = client.aclose
    attempts = []

    async def close_once_rejected() -> None:
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("Client cleanup rejected")
        await close()

    monkeypatch.setattr(client, "aclose", close_once_rejected)
    try:
        with pytest.raises(EngineError, match="cleanup"):
            await provider.aclose()
        with pytest.raises(EngineError, match="closed"):
            provider.get_model("test-model")
        await provider.aclose()
        assert client.is_closed
        assert len(attempts) == 2
    finally:
        await close()


async def test_trace_error_safety_leaves_unrelated_spans_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.agent_engine._tracing import TraceSession, span

    _traces, spans = _capture_tracing(monkeypatch)
    provider, _client = _provider(monkeypatch, lambda request: httpx.Response(200, json=_response()))
    try:
        async with TraceSession("unrelated", enabled=True):
            with span("custom", name="unrelated") as unrelated:
                unrelated["error"] = {"message": "caller-owned error", "data": {"category": "caller"}}
                await create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="test", instructions="test", input="test", tracing_enabled=True))
        assert spans[-1]["error"] == {"message": "caller-owned error", "data": {"category": "caller"}}
    finally:
        await provider.aclose()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("cancel_source", ["tool", "filter"])
async def test_internal_cancellation_propagates_without_another_model_request(monkeypatch: pytest.MonkeyPatch, stream: bool, cancel_source: str) -> None:
    requests = []
    cancellations = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = _response('{"value":"unexpected completion"}')
        if len(requests) == 1:
            response["output"] = [{"id": "fc_cancel", "type": "function_call", "name": "cancel_tool", "call_id": "call_cancel", "arguments": "{}", "status": "completed"}]
        return _http_response(response, stream=stream)

    async def invoke(call: ToolCall) -> str:
        if cancel_source == "tool":
            cancellations.append("tool")
            raise asyncio.CancelledError("tool cancelled")
        return "tool result"

    def filter_outputs(entries):
        if entries and cancel_source == "filter":
            cancellations.append("filter")
            raise asyncio.CancelledError("filter cancelled")
        return {}

    provider, client = _provider(monkeypatch, respond)
    tool = ToolBinding(name="cancel_tool", description="A cancellable tool", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke)
    request = AgentRequest(
        name="cancellation",
        instructions="test",
        input="test",
        tools=(tool,),
        tool_output_filter=filter_outputs,
        output=OutputContract(name="Final", schema=_FinalOutput.model_json_schema(), parse=_FinalOutput.model_validate_json),
        stream=stream,
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(create_agent_engine().run(provider.get_model("test-model"), request), timeout=5)
        assert cancellations == [cancel_source]
        assert len(requests) == 1
    finally:
        await provider.aclose()
    assert client.is_closed


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("cleanup_raises", [False, True])
async def test_engine_cancellation_waits_for_run_owned_tool_cleanup(monkeypatch: pytest.MonkeyPatch, stream: bool, cleanup_raises: bool) -> None:
    entered = asyncio.Event()
    cleanup_entered = asyncio.Event()
    release_cleanup = asyncio.Event()
    cleaned = asyncio.Event()
    blocked = asyncio.Event()
    tool_tasks = []
    response = _response()
    response["output"] = [{"id": "fc_cleanup", "type": "function_call", "name": "resource_tool", "call_id": "call_cleanup", "arguments": "{}", "status": "completed"}]

    async def invoke(call: ToolCall) -> str:
        tool_tasks.append(asyncio.current_task())
        entered.set()
        try:
            await blocked.wait()
            return "unused"
        finally:
            cleanup_entered.set()
            await release_cleanup.wait()
            cleaned.set()
            if cleanup_raises:
                raise OSError("secondary tool cleanup failure")

    provider, client = _provider(monkeypatch, lambda request: _http_response(response, stream=stream))
    tool = ToolBinding(name="resource_tool", description="Own an async resource", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False}, invoke=invoke)
    execution = asyncio.create_task(create_agent_engine().run(provider.get_model("test-model"), AgentRequest(name="test", instructions="test", input="test", tools=(tool,), stream=stream)))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        execution.cancel("primary cancellation")
        await asyncio.wait_for(cleanup_entered.wait(), timeout=5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(execution), timeout=0.05)
        assert not cleaned.is_set()
        assert not client.is_closed
        with pytest.raises(EngineError, match="in use"):
            await provider.aclose()
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(execution, timeout=5)
        assert cleaned.is_set()
        assert all(task.done() for task in tool_tasks)
    finally:
        release_cleanup.set()
        if not execution.done():
            execution.cancel()
        await asyncio.gather(execution, *tool_tasks, return_exceptions=True)
        await provider.aclose()
    assert client.is_closed


async def test_model_provider_accepts_async_callable_credential_and_propagates_engine_error(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = importlib.import_module("fsq_agent.agent_engine._openai_backend")
    seen_auth: list[str] = []
    tokens = iter(["token-1", "token-2"])

    async def get_token() -> str:
        return next(tokens)

    def respond(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers["authorization"])
        return httpx.Response(200, json=_response("ok"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(backend, "AsyncOpenAI", partial(AsyncOpenAI, http_client=client, max_retries=0))
    provider = create_model_provider(base_url="https://model.example.test/openai/v1/", api_key=get_token)
    try:
        model = provider.get_model("azure-deploy")
        await model.complete(ModelRequest(input="first"))
        await model.complete(ModelRequest(input="second"))
        assert seen_auth == ["Bearer token-1", "Bearer token-2"]
    finally:
        await provider.aclose()
    assert provider._api_key == ""
    assert client.is_closed

    async def failing_token() -> str:
        raise EngineError("authentication", "Credential failed.")

    client2 = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(backend, "AsyncOpenAI", partial(AsyncOpenAI, http_client=client2, max_retries=0))
    failing_provider = create_model_provider(base_url="https://model.example.test/openai/v1/", api_key=failing_token)
    try:
        with pytest.raises(EngineError) as caught:
            await failing_provider.get_model("azure-deploy").complete(ModelRequest(input="hi"))
        assert caught.value.category == "authentication"
        assert str(caught.value) == "Credential failed."
    finally:
        await failing_provider.aclose()


@pytest.mark.parametrize("bad_key", [None, 123, "", "   "])
def test_model_provider_rejects_invalid_credential_values(bad_key) -> None:
    with pytest.raises(EngineError) as caught:
        create_model_provider(base_url="https://model.example.test/v1/", api_key=bad_key)  # type: ignore[arg-type]
    assert caught.value.category == "configuration"
