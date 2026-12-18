# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Literal

from fsq_agent.models import RunEvent, TaskResult

logger = logging.getLogger("fsq_agent.adapters.cli._formatting")

_GENERIC_REASONING_SUMMARY = "The model produced a reasoning summary."
_TOOL_CALLS: dict[tuple[str, str, str], dict[str, Any]] = {}


TimelineEventKind = Literal["phase", "case", "tool_start", "tool_ok", "tool_fail", "note", "error"]


@dataclass(frozen=True, slots=True)
class TimelineEventSummary:
    """Normalized event summary shared between concise logging and TTY Rich timeline rendering."""

    kind: TimelineEventKind
    phase: str = ""
    title: str = ""
    detail: str | None = None
    tool_name: str | None = None
    args: str | None = None
    duration_ms: int | None = None
    case_id: str | None = None
    case_index: int | None = None
    total_cases: int | None = None


def summarize_progress_event(
    event: dict[str, object],
    *,
    tool_calls: dict[tuple[str, str, str], dict[str, Any]] | None = None,
) -> TimelineEventSummary | None:
    """Summarize a transport-neutral progress event dict for CLI timeline presentation."""
    if not isinstance(event, dict):
        return None

    event_type = event.get("type")
    if isinstance(event_type, str) and event_type:
        return _summarize_run_event_dict(event, event_type, tool_calls=tool_calls)

    phase = str(event.get("phase") or "").strip()
    message = str(event.get("message") or "").strip()
    title = str(event.get("title") or "").strip()
    case_id = str(event["case_id"]).strip() if isinstance(event.get("case_id"), str) and event.get("case_id") else None
    case_index = event["case_index"] if isinstance(event.get("case_index"), int) and not isinstance(event.get("case_index"), bool) else None
    raw_total = event.get("total_cases")
    if not isinstance(raw_total, int) or isinstance(raw_total, bool):
        raw_total = event.get("total")
    total_cases = raw_total if isinstance(raw_total, int) and not isinstance(raw_total, bool) else None
    duration_raw = event.get("duration_ms")
    duration_ms = duration_raw if isinstance(duration_raw, int) and not isinstance(duration_raw, bool) else None

    if case_id is not None and phase in {"suite_case_started", "case_started"}:
        return TimelineEventSummary(
            kind="case",
            phase=phase,
            title=case_id,
            detail=message or title or None,
            case_id=case_id,
            case_index=case_index,
            total_cases=total_cases,
        )
    if phase in {"suite_case_completed", "case_completed"}:
        status = str(event.get("status") or "").strip()
        return TimelineEventSummary(
            kind="note",
            phase=phase,
            title=status or "completed",
            detail=message or title or case_id or None,
            duration_ms=duration_ms,
            case_id=case_id,
            case_index=case_index,
            total_cases=total_cases,
        )
    if phase:
        return TimelineEventSummary(
            kind="phase",
            phase=phase,
            title=phase,
            detail=message or title or None,
            duration_ms=duration_ms,
            case_id=case_id,
            case_index=case_index,
            total_cases=total_cases,
        )
    text = message or title
    if text:
        return TimelineEventSummary(kind="note", title=text, case_id=case_id, case_index=case_index, total_cases=total_cases)
    return None


def _summarize_run_event_dict(
    raw: dict[str, object],
    event_type: str,
    *,
    tool_calls: dict[tuple[str, str, str], dict[str, Any]] | None,
) -> TimelineEventSummary | None:
    run_id = str(raw.get("run_id") or "")
    task_id = str(raw.get("task_id") or "")
    title = str(raw.get("title") or "")
    message = str(raw.get("message") or "")
    payload_raw = raw.get("payload")
    payload: dict[str, Any] = payload_raw if isinstance(payload_raw, dict) else {}
    tool_call_id = str(raw["tool_call_id"]) if isinstance(raw.get("tool_call_id"), str) and raw.get("tool_call_id") else None
    tool_name_raw = raw.get("tool_name")
    tool_name = str(tool_name_raw) if isinstance(tool_name_raw, str) and tool_name_raw else None
    tool_arguments = raw.get("tool_arguments")
    tool_output_preview = str(raw["tool_output_preview"]) if isinstance(raw.get("tool_output_preview"), str) else None
    duration_raw = raw.get("duration_ms")
    duration_ms = duration_raw if isinstance(duration_raw, int) and not isinstance(duration_raw, bool) else None
    if duration_ms is None:
        payload_duration = payload.get("duration_ms")
        if isinstance(payload_duration, int) and not isinstance(payload_duration, bool):
            duration_ms = payload_duration

    phase = _phase_from_fields(task_id=task_id, title=title, message=message, payload=payload)
    store = tool_calls if tool_calls is not None else {}

    if event_type == "run_started":
        for key in [k for k in store if k[0] == run_id]:
            store.pop(key, None)
        return TimelineEventSummary(kind="phase", phase=phase, title=title or "Run started", detail=_compact(message, limit=240) if message else None)

    if event_type == "tool_call_started":
        resolved_name = tool_name or (str(payload.get("tool_name")) if payload.get("tool_name") else "unknown")
        if tool_call_id:
            store[(run_id, task_id, tool_call_id)] = {"tool_name": resolved_name, "tool_arguments": tool_arguments}
        return TimelineEventSummary(
            kind="tool_start",
            phase=phase,
            tool_name=resolved_name,
            args=_compact_tool_arguments(tool_arguments),
        )

    if event_type in {"tool_call_completed", "tool_call_failed"}:
        remembered = store.pop((run_id, task_id, tool_call_id), {}) if tool_call_id else {}
        resolved_name = tool_name or (str(payload.get("tool_name")) if payload.get("tool_name") else None) or remembered.get("tool_name") or "unknown"
        status = _tool_status_from_fields(event_type=event_type, payload=payload)
        failed = event_type == "tool_call_failed" or status == "failed"
        detail_parts: list[str] = []
        failure_category = payload.get("failure_category")
        if failure_category:
            detail_parts.append(str(_compact(failure_category, limit=120)))
        error_message = payload.get("error_message") or (message if event_type == "tool_call_failed" else None)
        if error_message:
            detail_parts.append(_compact(error_message, limit=240))
        result_summary = _tool_result_summary_from_fields(tool_output_preview=tool_output_preview, payload=payload)
        artifacts = _artifact_summary(payload)
        output_hint = _output_hint(payload)
        if result_summary:
            detail_parts.append(result_summary)
        if artifacts:
            detail_parts.append(f"artifacts={artifacts}")
        elif output_hint:
            detail_parts.append(output_hint)
        elif not result_summary and tool_output_preview and not error_message and len(tool_output_preview) <= 240:
            preview_lower = tool_output_preview.lstrip().lower()
            if not preview_lower.startswith(("<", "{", "[")):
                detail_parts.append(_compact(tool_output_preview, limit=200))
        return TimelineEventSummary(
            kind="tool_fail" if failed else "tool_ok",
            phase=phase,
            tool_name=str(resolved_name),
            detail=" · ".join(part for part in detail_parts if part) or None,
            duration_ms=duration_ms,
        )

    if event_type == "reasoning_summary":
        if not message or message == _GENERIC_REASONING_SUMMARY:
            return None
        return TimelineEventSummary(kind="note", phase=phase, title="reason", detail=_compact(message, limit=240))

    if event_type == "planning_update" and title == "Agent message":
        return TimelineEventSummary(kind="note", phase=phase, title="agent", detail=_agent_message_summary(message))

    if event_type == "run_failed":
        return TimelineEventSummary(kind="error", phase=phase, title=title or "Run failed", detail=_compact(message, limit=240) if message else None, duration_ms=duration_ms)

    text = _compact(message, limit=240) if message else None
    if not title and not text:
        return None
    return TimelineEventSummary(kind="note", phase=phase, title=title, detail=text, duration_ms=duration_ms)


def _phase_from_fields(*, task_id: str, title: str, message: str, payload: dict[str, Any]) -> str:
    text = f"{title} {message}".lower()
    if task_id == "pre-plan" or "pre-plan" in text:
        return "PRE-PLAN"
    if payload.get("report_path") or "report" in text:
        return "REPORT"
    if "verification" in text or payload.get("tool_name") == "agent_runtime.verifier":
        return "VERIFICATION"
    if any(marker in text for marker in ("runtime startup", "provider setup", "harness setup", "tool setup", "agent runtime ready")):
        return "STARTUP"
    if "clean" in text or "teardown" in text or "shutdown" in text:
        return "CLEANUP"
    return "EXECUTION"


def _tool_status_from_fields(*, event_type: str, payload: dict[str, Any]) -> str:
    status = payload.get("status")
    if isinstance(status, str) and status:
        lowered = status.lower()
        if lowered in {"failed", "error", "timeout", "cancelled"}:
            return "failed"
        if lowered in {"ok", "success", "passed", "completed"}:
            return "ok"
        return lowered
    if event_type == "tool_call_started":
        return "started"
    if event_type == "tool_call_failed":
        return "failed"
    return "ok"


def _tool_result_summary_from_fields(*, tool_output_preview: str | None, payload: dict[str, Any]) -> str | None:
    knowledge_summary = _knowledge_page_summary(tool_output_preview or "")
    if knowledge_summary:
        return knowledge_summary
    if tool_output_preview:
        parsed = _json_object(tool_output_preview)
        if parsed is not None:
            for key in ("summary", "message", "verdict", "outcome", "status"):
                summary = _output_value_summary(parsed.get(key))
                if summary:
                    return summary
    for key in ("summary", "verdict", "outcome"):
        summary = _output_value_summary(payload.get(key))
        if summary:
            return summary
    return None


def log_result(result: TaskResult) -> None:
    logger.info("Task %s: %s", result.task_id, result.status)
    logger.info("Report: %s", result.report.path)


def log_run_event(event: RunEvent, stream_format: str = "concise") -> None:
    if stream_format == "jsonl":
        logger.info(json.dumps(event.model_dump(mode="json"), ensure_ascii=False), extra={"fsq_raw_message": True})
        return

    if event.type == "run_started":
        _forget_run(event.run_id)
    if event.type == "tool_call_started":
        _remember_tool_call(event)

    message = _format_concise_event(event)
    if message is not None:
        _event_logger(event)(message)

    if event.type in {"tool_call_completed", "tool_call_failed"}:
        _forget_tool_call(event)


def _event_logger(event: RunEvent):
    if event.type in {"tool_call_failed", "run_failed"} or _tool_status(event) == "failed":
        return logger.error
    return logger.info


def _format_concise_event(event: RunEvent) -> str | None:
    if event.type in {"tool_call_started", "tool_call_completed", "tool_call_failed"}:
        return _format_tool_event(event)
    if event.type == "reasoning_summary":
        if not event.message or event.message == _GENERIC_REASONING_SUMMARY:
            return None
        return f"[{_event_phase(event)} #{event.sequence}] model reason: {_compact(event.message, limit=420)}"
    if event.type == "planning_update" and event.title == "Agent message":
        return f"[{_event_phase(event)} #{event.sequence}] update: {_agent_message_summary(event.message)}"

    status = _event_status(event)
    line = f"[{_event_phase(event)} #{event.sequence}] {status}: {event.title}"
    if event.message:
        line = f"{line} - {_compact(event.message, limit=420)}"
    if event.duration_ms is not None:
        line = f"{line} duration={event.duration_ms}ms"
    output_hint = _output_hint(event.payload)
    if output_hint:
        line = f"{line} {output_hint}"
    return line


def _format_tool_event(event: RunEvent) -> str:
    status = _tool_status(event)
    line = f"[{_event_phase(event)} #{event.sequence}] tool {status}: {_tool_name(event)}"
    arguments = _compact_tool_arguments(event.tool_arguments)
    if arguments:
        line = f"{line} args={arguments}"

    duration_ms = _duration_ms(event)
    if duration_ms is not None:
        line = f"{line} duration={duration_ms}ms"

    failure_category = event.payload.get("failure_category")
    if failure_category:
        line = f"{line} failure_category={_compact(failure_category, limit=120)}"

    error_message = event.payload.get("error_message") or (event.message if event.type == "tool_call_failed" else None)
    if error_message:
        line = f"{line} error={_compact(error_message, limit=240)}"

    result = _tool_result_summary(event)
    artifacts = _artifact_summary(event.payload)
    output_hint = _output_hint(event.payload)
    if result:
        line = f"{line} result={result}"
    if artifacts:
        line = f"{line} artifacts={artifacts}"
    elif output_hint:
        line = f"{line} {output_hint}"
    elif result:
        pass
    elif _should_show_output_preview(event):
        line = f"{line} output={_compact(event.tool_output_preview, limit=240)}"
    elif event.tool_output_preview and not error_message:
        line = f"{line} output=omitted"
    return line


def _event_phase(event: RunEvent) -> str:
    text = f"{event.title} {event.message}".lower()
    if event.task_id == "pre-plan" or "pre-plan" in text:
        return "PRE-PLAN"
    if event.payload.get("report_path") or "report" in text:
        return "REPORT"
    if "verification" in text or event.payload.get("tool_name") == "agent_runtime.verifier":
        return "VERIFICATION"
    if any(marker in text for marker in ("runtime startup", "provider setup", "harness setup", "tool setup", "agent runtime ready")):
        return "STARTUP"
    if event.type in {"run_started", "run_completed", "run_failed"}:
        return "RUN"
    return "EXECUTION"


def _event_status(event: RunEvent) -> str:
    title = event.title.lower()
    if event.type == "run_failed" or "failed" in title:
        return "failed"
    if "started" in title or event.type in {"run_started", "agent_started", "planning_started"}:
        return "started"
    if "completed" in title or event.type in {"run_completed", "step_completed"}:
        return "completed"
    return "update"


def _tool_status(event: RunEvent) -> str | None:
    status = event.payload.get("status")
    runner_result = event.payload.get("runner_result")
    if status is None and isinstance(runner_result, dict):
        status = runner_result.get("status")
    if status is not None:
        return str(status).lower()
    ok = _json_bool_field(event.tool_output_preview or "", "ok")
    if ok is True:
        return "passed"
    if ok is False:
        return "failed"
    if event.type == "tool_call_started":
        return "started"
    if event.type == "tool_call_failed":
        return "failed"
    if event.type == "tool_call_completed":
        return "completed"
    return None


def _tool_name(event: RunEvent) -> str:
    remembered = _remembered_tool_call(event)
    for value in (
        event.tool_name,
        event.payload.get("tool_name"),
        event.payload.get("capability_name"),
        remembered.get("tool_name"),
        _json_string_field(event.tool_output_preview or "", "tool_name"),
        _json_string_field(event.tool_output_preview or "", "capability_name"),
    ):
        if value:
            return str(value)
    return "unknown"


def _remember_tool_call(event: RunEvent) -> None:
    if not event.tool_call_id:
        return
    _TOOL_CALLS[(event.run_id, event.task_id, event.tool_call_id)] = {
        "tool_name": event.tool_name,
        "tool_arguments": event.tool_arguments,
    }


def _remembered_tool_call(event: RunEvent) -> dict[str, Any]:
    if not event.tool_call_id:
        return {}
    return _TOOL_CALLS.get((event.run_id, event.task_id, event.tool_call_id), {})


def _forget_tool_call(event: RunEvent) -> None:
    if event.tool_call_id:
        _TOOL_CALLS.pop((event.run_id, event.task_id, event.tool_call_id), None)


def _forget_run(run_id: str) -> None:
    for key in [key for key in _TOOL_CALLS if key[0] == run_id]:
        _TOOL_CALLS.pop(key, None)


def _duration_ms(event: RunEvent) -> int | None:
    if event.duration_ms is not None:
        return event.duration_ms
    payload_duration = event.payload.get("duration_ms")
    return payload_duration if isinstance(payload_duration, int) else None


def _artifact_summary(payload: dict[str, Any]) -> str | None:
    refs = payload.get("artifact_refs")
    kinds: list[str] = []
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            kind = ref.get("kind")
            if kind and str(kind) not in kinds:
                kinds.append(str(kind))
    if kinds:
        return ",".join(kinds)
    artifact_path = payload.get("artifact_path")
    return str(artifact_path) if artifact_path else None


def _tool_result_summary(event: RunEvent) -> str | None:
    knowledge_summary = _knowledge_page_summary(event.tool_output_preview or "")
    if knowledge_summary:
        return knowledge_summary

    app_id = _json_string_field(event.tool_output_preview or "", "app_id")
    if app_id:
        return f"app_id={app_id}"

    runner_result = event.payload.get("runner_result")
    if isinstance(runner_result, dict):
        output_summary = _output_value_summary(runner_result.get("output"))
        if output_summary:
            return output_summary

    parsed_output = _json_object(event.tool_output_preview or "")
    if parsed_output:
        result = parsed_output.get("result")
        if isinstance(result, dict):
            output_summary = _output_value_summary(result.get("output"))
            if output_summary:
                return output_summary
        return _output_value_summary(parsed_output.get("output"))
    return None


def _knowledge_page_summary(text: str) -> str | None:
    page_id = _json_string_field(text, "page_id")
    if not page_id:
        return None
    path = _json_string_field(text, "path")
    summary = f"page={page_id}"
    return f"{summary} path={path}" if path else summary


def _output_value_summary(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        parts: list[str] = []
        for key, raw in value.items():
            if raw is None or key in {"content", "html", "source", "xml"}:
                continue
            if isinstance(raw, str) and (len(raw) > 120 or raw.lstrip().startswith("<")):
                continue
            if isinstance(raw, str | int | float | bool):
                parts.append(f"{key}={_compact(raw, limit=80)}")
        return " ".join(parts) if parts else None
    if isinstance(value, str) and (len(value) <= 120 and not value.lstrip().startswith("<")):
        return _compact(value, limit=120)
    if isinstance(value, int | float | bool):
        return _compact(value, limit=80)
    return None


def _output_hint(payload: dict[str, Any]) -> str | None:
    for key, label in (
        ("report_path", "report"),
        ("run_output_path", "run_output"),
        ("output_path", "output"),
        ("events_path", "events"),
    ):
        value = payload.get(key)
        if value:
            return f"{label}={_compact(value, limit=240)}"
    return None


def _should_show_output_preview(event: RunEvent) -> bool:
    if not event.tool_output_preview:
        return False
    has_summary = any(
        key in event.payload
        for key in (
            "status",
            "runner_result",
            "artifact_refs",
            "artifact_path",
            "report_path",
            "run_output_path",
            "output_path",
            "events_path",
            "failure_category",
            "error_message",
        )
    )
    return not has_summary and len(event.tool_output_preview) <= 240


def _compact_tool_arguments(value: object) -> str | None:
    if value is None:
        return None
    decoded = _decode_json_value(value)
    if decoded in ({}, [], None, ""):
        return None
    return _compact(decoded, limit=320)


def _decode_json_value(value: object) -> object:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _agent_message_summary(message: str) -> str:
    response_text = _extract_response_text(message) or message
    schema_version = _json_string_field(response_text, "schema_version")
    status = _json_string_field(response_text, "status")
    summary = _json_string_field(response_text, "summary")

    parts = ["agent message"]
    if schema_version:
        parts.append(f"schema={schema_version}")
    if status:
        parts.append(f"status={status}")
    if summary:
        parts.append(f"summary={_compact(summary, limit=260)}")
    if len(parts) > 1:
        return " ".join(parts)
    if message.startswith("ResponseOutputMessage("):
        return "agent message: structured response omitted"
    return f"agent message: {_compact(message, limit=240)}"


def _extract_response_text(message: str) -> str | None:
    for marker in ("text='", 'text="'):
        start = message.find(marker)
        if start == -1:
            continue
        quote = marker[-1]
        fragment = message[start + len(marker) :]
        end = _find_unescaped_quote(fragment, quote)
        return fragment[:end] if end != -1 else fragment
    return None


def _find_unescaped_quote(text: str, quote: str) -> int:
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == quote:
            return index
    return -1


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _json_string_field(text: str, field: str) -> str | None:
    if not text:
        return None
    normalized = text.replace('\\"', '"')
    match = re.search(rf'"{re.escape(field)}"\s*:\s*"((?:\\.|[^"\\])*)"', normalized)
    if not match:
        return None
    raw = match.group(1)
    try:
        value = json.loads(f'"{raw}"')
    except json.JSONDecodeError:
        value = raw
    return str(value)


def _json_bool_field(text: str, field: str) -> bool | None:
    if not text:
        return None
    normalized = text.replace('\\"', '"')
    match = re.search(rf'"{re.escape(field)}"\s*:\s*(true|false)', normalized)
    if not match:
        return None
    return match.group(1) == "true"


def _compact(value: object, limit: int = 1000) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":")) if not isinstance(value, str) else value
    text = text.replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else f"{text[:limit]}..."
