# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import io
import json
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from fsq_agent.adapters.cli import _main as cli_main
from fsq_agent.adapters.cli._formatting import summarize_progress_event
from fsq_agent.adapters.cli._osc import emit_osc_7501, format_osc_7501
from fsq_agent.adapters.cli._timeline import RichTimelineProgress

_ANSI_OR_OSC_RE = re.compile(r"\x1b(\][^\x07]*\x07|\[[0-9;?]*[A-Za-z])")


class _FakeTTYStream(io.StringIO):
    def __init__(self, *, tty: bool = True, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:
        return self._encoding


class _StrictEncodingTTYStream:
    """TTY-like stream backed by a strict legacy codec (e.g. cp1252) to test encoding fallback."""

    def __init__(self, encoding: str = "cp1252") -> None:
        self._buf = io.BytesIO()
        self._wrapper = io.TextIOWrapper(self._buf, encoding=encoding, errors="strict")
        self._encoding = encoding

    def isatty(self) -> bool:
        return True

    @property
    def encoding(self) -> str:
        return self._encoding

    def write(self, data: str) -> int:
        return self._wrapper.write(data)

    def flush(self) -> None:
        self._wrapper.flush()

    def getvalue_decoded(self) -> str:
        self._wrapper.flush()
        return self._buf.getvalue().decode(self._encoding, errors="replace")


def test_format_osc_7501_formats_valid_states_and_rejects_invalid() -> None:
    assert format_osc_7501("working") == "\x1b]7501;state=working\x07"
    assert format_osc_7501("done") == "\x1b]7501;state=done\x07"
    assert format_osc_7501("error") == "\x1b]7501;state=error\x07"
    assert format_osc_7501("blocked", kind="auth") == "\x1b]7501;state=blocked:kind=auth\x07"

    with pytest.raises(ValueError, match="Unsupported OSC 7501 status"):
        format_osc_7501("invalid")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="Unsupported OSC 7501 blocked kind"):
        format_osc_7501("blocked", kind="other")  # type: ignore[arg-type]


def test_emit_osc_7501_is_strictly_tty_and_enabled_gated() -> None:
    non_tty = _FakeTTYStream(tty=False)
    assert emit_osc_7501("working", stream=non_tty) is False
    assert non_tty.getvalue() == ""

    tty = _FakeTTYStream(tty=True)
    assert emit_osc_7501("working", stream=tty, enabled=False) is False
    assert tty.getvalue() == ""

    assert emit_osc_7501("working", stream=tty, enabled=True) is True
    assert emit_osc_7501("done", stream=tty, enabled=True) is True
    assert tty.getvalue() == "\x1b]7501;state=working\x07\x1b]7501;state=done\x07"


def test_emit_osc_7501_suppresses_write_errors() -> None:
    class _BrokenTTY:
        def isatty(self) -> bool:
            return True

        def write(self, _data: str) -> int:
            raise OSError("broken pipe")

        def flush(self) -> None:
            raise OSError("broken pipe")

    assert emit_osc_7501("working", stream=_BrokenTTY()) is False  # type: ignore[arg-type]


def test_summarize_progress_event_pairs_tool_start_and_completion() -> None:
    tool_calls: dict[tuple[str, str, str], dict[str, object]] = {}

    started = summarize_progress_event(
        {
            "run_id": "run-1",
            "task_id": "main",
            "sequence": 1,
            "type": "tool_call_started",
            "title": "Tool call started",
            "message": "",
            "tool_call_id": "call-1",
            "tool_name": "click_on",
            "tool_arguments": '{"name": "Appearance"}',
            "payload": {},
        },
        tool_calls=tool_calls,
    )
    assert started is not None
    assert started.kind == "tool_start"
    assert started.tool_name == "click_on"
    assert "Appearance" in (started.args or "")

    completed = summarize_progress_event(
        {
            "run_id": "run-1",
            "task_id": "main",
            "sequence": 2,
            "type": "tool_call_completed",
            "title": "Tool call completed",
            "message": "",
            "tool_call_id": "call-1",
            "tool_name": None,
            "duration_ms": 420,
            "tool_output_preview": '{"status": "ok", "summary": "Clicked Appearance"}',
            "payload": {"status": "success", "duration_ms": 420},
        },
        tool_calls=tool_calls,
    )
    assert completed is not None
    assert completed.kind == "tool_ok"
    assert completed.tool_name == "click_on"
    assert completed.duration_ms == 420
    assert "Clicked Appearance" in (completed.detail or "")
    assert tool_calls == {}


def test_summarize_progress_event_handles_tool_failure_and_generic_reasoning() -> None:
    generic = summarize_progress_event(
        {
            "run_id": "run-1",
            "task_id": "main",
            "sequence": 3,
            "type": "reasoning_summary",
            "title": "Reasoning",
            "message": "The model produced a reasoning summary.",
            "payload": {},
        },
        tool_calls={},
    )
    assert generic is None

    failed = summarize_progress_event(
        {
            "run_id": "run-1",
            "task_id": "main",
            "sequence": 4,
            "type": "tool_call_failed",
            "title": "Tool call failed",
            "message": "Element not found",
            "tool_name": "assert_with_ai",
            "duration_ms": 1500,
            "payload": {"failure_category": "assertion_failed", "error_message": "Toggle missing"},
        },
        tool_calls={},
    )
    assert failed is not None
    assert failed.kind == "tool_fail"
    assert failed.tool_name == "assert_with_ai"
    assert "Toggle missing" in (failed.detail or "")


def test_rich_timeline_progress_renders_borderless_timeline_and_osc_on_tty() -> None:
    stream = _FakeTTYStream(tty=True)
    timeline = RichTimelineProgress(stream=stream, enable_osc=True)

    timeline.start()
    timeline({"phase": "preparing", "message": "Checking prerequisites"})
    timeline({"phase": "suite_case_started", "case_id": "login.fsq.yaml", "case_index": 1, "total_cases": 2, "message": "Running case"})
    timeline(
        {
            "run_id": "r1",
            "task_id": "t1",
            "sequence": 1,
            "type": "tool_call_started",
            "title": "Tool call started",
            "message": "",
            "tool_call_id": "c1",
            "tool_name": "click",
            "tool_arguments": '{"target": "Sign In"}',
            "payload": {},
        }
    )
    timeline(
        {
            "run_id": "r1",
            "task_id": "t1",
            "sequence": 2,
            "type": "tool_call_completed",
            "title": "Tool call completed",
            "message": "",
            "tool_call_id": "c1",
            "duration_ms": 250,
            "tool_output_preview": '{"status": "ok", "summary": "Signed in"}',
            "payload": {"status": "success"},
        }
    )
    timeline.finish(ok=True)

    raw = stream.getvalue()
    assert "\x1b]7501;state=working\x07" in raw
    assert "\x1b]7501;state=done\x07" in raw
    plain = _ANSI_OR_OSC_RE.sub("", raw)
    assert "preparing" in plain.lower()
    assert "login.fsq.yaml" in plain
    assert "click" in plain
    assert "Sign In" in plain
    assert "✓" in plain
    assert "250ms" in plain


def test_rich_timeline_progress_survives_strict_non_utf8_tty() -> None:
    stream = _StrictEncodingTTYStream(encoding="cp1252")
    timeline = RichTimelineProgress(stream=stream, enable_osc=True)  # type: ignore[arg-type]

    timeline.start()
    timeline({"phase": "running", "message": "微软 Edge 🚀"})
    timeline(
        {
            "run_id": "r1",
            "task_id": "t1",
            "sequence": 1,
            "type": "tool_call_started",
            "title": "Tool call started",
            "message": "",
            "tool_call_id": "c1",
            "tool_name": "type_text",
            "tool_arguments": '{"text": "你好 🚀"}',
            "payload": {},
        }
    )
    timeline.finish(ok=False)

    decoded = stream.getvalue_decoded()
    assert "\x1b]7501;state=working\x07" in decoded
    assert "\x1b]7501;state=error\x07" in decoded
    assert "type_text" in decoded


def test_execution_progress_non_tty_human_emits_plain_text_without_ansi_or_osc(monkeypatch: pytest.MonkeyPatch) -> None:
    non_tty = _FakeTTYStream(tty=False)
    monkeypatch.setattr(cli_main.sys, "stdout", non_tty)

    ctx = click.Context(cli_main.main, info_name="fsq", obj={"output": "human", "non_interactive": False})
    sub_ctx = click.Context(click.Command("create"), parent=ctx, info_name="create", obj=ctx.obj)

    progress = cli_main._execution_progress(sub_ctx)
    progress.start()
    progress({"phase": "preparing", "message": "Preparing run"})
    progress({"phase": "running", "message": "Running step"})
    progress.finish(ok=True)

    output = non_tty.getvalue()
    assert _ANSI_OR_OSC_RE.search(output) is None
    assert "Preparing run" in output
    assert "Running step" in output


def test_execution_progress_jsonl_never_emits_osc_or_rich_ansi(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _FakeTTYStream(tty=True)
    monkeypatch.setattr(cli_main.sys, "stdout", tty)

    ctx = click.Context(cli_main.main, info_name="fsq", obj={"output": "jsonl", "non_interactive": True})
    sub_ctx = click.Context(click.Command("create"), parent=ctx, info_name="create", obj=ctx.obj)

    progress = cli_main._execution_progress(sub_ctx)
    progress.start()
    progress({"phase": "running", "message": "Running step"})
    progress.finish(ok=True)

    raw = tty.getvalue()
    assert "\x1b]" not in raw
    assert "\x1b[" not in raw
    record = json.loads(raw.strip())
    assert record["type"] == "event"
    assert record["event"]["message"] == "Running step"


def test_execution_progress_json_never_emits_osc_ansi_or_stdout_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    tty = _FakeTTYStream(tty=True)
    monkeypatch.setattr(cli_main.sys, "stdout", tty)

    ctx = click.Context(cli_main.main, info_name="fsq", obj={"output": "json", "non_interactive": True})
    sub_ctx = click.Context(click.Command("create"), parent=ctx, info_name="create", obj=ctx.obj)

    progress = cli_main._execution_progress(sub_ctx)
    progress.start()
    progress({"phase": "preparing", "message": "Checking prerequisites"})
    progress({"phase": "running", "message": "Running step"})
    progress.finish(ok=True)
    progress.finish(ok=False)

    assert tty.getvalue() == ""


def test_summarize_progress_event_handles_real_suite_replay_event_shapes() -> None:
    started = summarize_progress_event(
        {
            "phase": "suite_case_started",
            "suite_id": "suite-1",
            "case_index": 1,
            "total": 3,
            "case_id": "login",
            "case_path": "cases/login.fsq.yaml",
            "message": "[1/3] Replaying login...",
        }
    )
    assert started is not None
    assert started.kind == "case"
    assert started.case_id == "login"
    assert started.case_index == 1
    assert started.total_cases == 3

    for inner_phase in ("preparing", "running", "finalizing"):
        inner = summarize_progress_event(
            {
                "phase": inner_phase,
                "suite_id": "suite-1",
                "case_index": 1,
                "total": 3,
                "case_id": "login",
                "message": f"Inner {inner_phase}",
            }
        )
        assert inner is not None
        assert inner.kind == "phase"
        assert inner.phase == inner_phase
        assert inner.total_cases == 3

    completed = summarize_progress_event(
        {
            "phase": "suite_case_completed",
            "suite_id": "suite-1",
            "case_index": 1,
            "total": 3,
            "case_id": "login",
            "status": "success",
            "duration_ms": 420,
            "message": "[1/3] login: success",
        }
    )
    assert completed is not None
    assert completed.kind == "note"
    assert completed.phase == "suite_case_completed"
    assert completed.duration_ms == 420
    assert completed.total_cases == 3

    stream = _FakeTTYStream(tty=True)
    timeline = RichTimelineProgress(stream=stream, enable_osc=True)
    timeline.start()
    timeline({"phase": "suite_case_started", "suite_id": "suite-1", "case_index": 1, "total": 3, "case_id": "login", "message": "[1/3] Replaying login..."})
    timeline({"phase": "preparing", "suite_id": "suite-1", "case_index": 1, "total": 3, "case_id": "login", "message": "Preparing"})
    timeline({"phase": "running", "suite_id": "suite-1", "case_index": 1, "total": 3, "case_id": "login", "message": "Running"})
    timeline({"phase": "finalizing", "suite_id": "suite-1", "case_index": 1, "total": 3, "case_id": "login", "message": "Finalizing"})
    timeline({"phase": "suite_case_completed", "suite_id": "suite-1", "case_index": 1, "total": 3, "case_id": "login", "status": "success", "duration_ms": 420, "message": "[1/3] login: success"})
    timeline.finish(ok=True)

    plain = _ANSI_OR_OSC_RE.sub("", stream.getvalue())
    assert plain.count("Case 1/3") == 1
    assert "[1/3] login: success" in plain


def test_case_create_tty_emits_working_and_done_osc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tty_out = _FakeTTYStream(tty=True)
    monkeypatch.setattr(cli_main.sys, "stdout", tty_out)

    async def fake_run_quick_test(request, *, agent_factory, event_sink=None, check_cancelled=None):
        if event_sink is not None:
            event_sink({"phase": "preparing", "message": "Checking prerequisites"})
            event_sink({"phase": "running", "message": "Running Explore"})
        return SimpleNamespace(
            status="success",
            save_case_outcome="saved",
            model_dump=lambda mode="json": {
                "run_id": "demo-run-1",
                "platform": "web",
                "status": "success",
                "summary": "All good",
                "report_path": str(tmp_path / "report.html"),
            },
        )

    monkeypatch.setattr(cli_main, "run_quick_test", fake_run_quick_test)
    monkeypatch.setattr(cli_main, "_emit_terminal", lambda context, value, **kwargs: None)

    ctx = click.Context(cli_main.main, info_name="fsq", obj={"output": "human", "non_interactive": False})
    case_ctx = click.Context(cli_main.case_group, parent=ctx, info_name="case", obj=ctx.obj)
    create_cmd = cli_main.case_group.commands["create"]
    create_ctx = click.Context(create_cmd, parent=case_ctx, info_name="create", obj=ctx.obj)

    with create_ctx:
        cli_main.quick_test_run.callback(
            platform="web",
            goal="Verify home page",
            app=None,
            target_id=None,
            url="https://example.com",
            sandbox=None,
            save_case="false",
            spec_source=None,
            secret_envs=(),
        )

    raw = tty_out.getvalue()
    assert "\x1b]7501;state=working\x07" in raw
    assert "\x1b]7501;state=done\x07" in raw


def test_providers_configure_emits_blocked_auth_osc_only_on_human_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[tuple[str, str | None]] = []

    def fake_emit_osc(status, *, kind=None, stream=None, enabled=True):
        if enabled:
            emitted.append((status, kind))
            return True
        return False

    monkeypatch.setattr(cli_main, "emit_osc_7501", fake_emit_osc)
    monkeypatch.setattr(cli_main, "configure_openai", lambda *, model, api_key: SimpleNamespace(model_dump=lambda mode="json": {"provider": "openai", "model": model, "status": "ready"}))
    monkeypatch.setattr(cli_main, "list_openai_models", lambda *, api_key: [SimpleNamespace(id="gpt-5", name="GPT-5")])

    runner = CliRunner()
    result = runner.invoke(cli_main.main, ["providers", "configure", "openai"], input="sk-test-key\n1\n")
    assert result.exit_code == 0
    assert emitted == [("blocked", "auth"), ("working", None), ("done", None)]

    emitted.clear()
    machine_result = runner.invoke(
        cli_main.main,
        ["--output", "json", "providers", "configure", "openai", "--api-key", "sk-test-key", "--model", "gpt-5"],
    )
    assert machine_result.exit_code == 0
    assert emitted == []


def test_providers_configure_emits_osc_done_and_error_across_auth_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[tuple[str, str | None]] = []

    def fake_emit_osc(status, *, kind=None, stream=None, enabled=True):
        if enabled:
            emitted.append((status, kind))
            return True
        return False

    monkeypatch.setattr(cli_main, "emit_osc_7501", fake_emit_osc)
    runner = CliRunner()

    # 1. API-key prompt aborted (EOF / click.Abort) emits error.
    abort_result = runner.invoke(cli_main.main, ["providers", "configure", "openai"], input="")
    assert abort_result.exit_code != 0
    assert emitted == [("blocked", "auth"), ("error", None)]

    # 2. Failure after API-key entry (during model discovery) emits working then error.
    emitted.clear()

    def fail_models(*, api_key):
        raise RuntimeError("discovery failed")

    monkeypatch.setattr(cli_main, "list_openai_models", fail_models)
    fail_result = runner.invoke(cli_main.main, ["providers", "configure", "openai"], input="sk-test-key\n")
    assert fail_result.exit_code != 0
    assert emitted == [("blocked", "auth"), ("working", None), ("error", None)]

    # 3. GitHub Copilot device flow emits blocked(auth) -> done on success and error on interrupt.
    device = SimpleNamespace(
        verification_uri="https://github.com/login/device",
        user_code="ABCD-1234",
        native_expires_at=None,
        native_poll_interval_seconds=5,
    )
    monkeypatch.setattr(cli_main, "request_github_device_code", lambda: device)
    monkeypatch.setattr(
        cli_main,
        "complete_github_configuration",
        lambda *_args, **_kwargs: SimpleNamespace(model_dump=lambda mode="json": {"provider": "github_copilot", "model": "gpt-5", "status": "ready"}),
    )

    emitted.clear()
    gh_ok = runner.invoke(cli_main.main, ["providers", "configure", "github_copilot"])
    assert gh_ok.exit_code == 0
    assert emitted == [("blocked", "auth"), ("done", None)]

    emitted.clear()

    def interrupt_gh(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_main, "complete_github_configuration", interrupt_gh)
    gh_abort = runner.invoke(cli_main.main, ["providers", "configure", "github_copilot"])
    assert gh_abort.exit_code != 0
    assert emitted == [("blocked", "auth"), ("error", None)]


def test_rich_timeline_progress_keeps_replay_micro_phases_transient() -> None:
    stream = _FakeTTYStream(tty=True)
    timeline = RichTimelineProgress(stream=stream, enable_osc=True)

    timeline.start()
    timeline({"phase": "suite_preparing", "message": "Starting Quick Test replay suite (1 case) on web..."})
    timeline({"phase": "suite_case_started", "case_index": 1, "total": 1, "case_id": "login", "message": "[1/1] Replaying login..."})
    timeline({"phase": "preparing", "message": "Preparing Quick Test Case replay..."})
    timeline({"phase": "running", "run_id": "run-1", "case_id": "login", "platform": "web"})

    for step_idx in range(1, 5):
        for micro_phase in ("prepare", "invoke", "settle", "finalize"):
            timeline(
                {
                    "event_type": "phase_start",
                    "run_id": "run-1",
                    "step_id": f"step-{step_idx}",
                    "phase": micro_phase,
                    "suite_id": "suite-1",
                    "case_index": 1,
                    "total": 1,
                    "case_id": "login",
                    "payload": {},
                }
            )
            assert timeline._spinner.text.plain == micro_phase
            timeline(
                {
                    "event_type": "phase_finish",
                    "run_id": "run-1",
                    "step_id": f"step-{step_idx}",
                    "phase": micro_phase,
                    "payload": {"status": "passed"},
                }
            )

    # A micro-phase with identical message text is also treated as bare/transient.
    timeline({"phase": "prepare", "message": "prepare"})
    assert timeline._spinner.text.plain == "prepare"

    # A micro-phase with a distinct detail message still prints a permanent line.
    timeline({"phase": "prepare", "message": "Preparing custom hook"})

    timeline({"phase": "finalizing", "run_id": "run-1", "status": "success", "message": "Finalizing Quick Test replay result..."})
    timeline({"phase": "suite_case_completed", "case_index": 1, "total": 1, "case_id": "login", "status": "success", "message": "[1/1] login: success"})
    timeline({"phase": "suite_finalizing", "message": "Writing suite reports..."})
    timeline.finish(ok=True)

    plain = _ANSI_OR_OSC_RE.sub("", stream.getvalue())
    for micro_phase in ("invoke", "settle", "finalize"):
        assert f"◆ {micro_phase}" not in plain
    assert plain.count("◆ prepare") == 1
    assert "Preparing custom hook" in plain
    for major_phase in ("suite_preparing", "preparing", "running", "finalizing", "suite_finalizing"):
        assert f"◆ {major_phase}" in plain
    assert "Case 1/1" in plain
    assert "[1/1] login: success" in plain
