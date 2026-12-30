# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

import yaml

from fsq_agent._capability_bootstrap import build_capability_registry
from fsq_agent.case_dsl import FSQ_CASE_SUFFIX, FsqCaseLoader, FsqCaseSerializer, FsqExecutableStepAdapter, is_fsq_case_file
from fsq_agent.config import load_windows_application_catalogue
from fsq_agent.models import ConfigurationError, RunEvent, Task, TaskResult

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fsq_agent.config import Settings
    from fsq_agent.models import FsqCase

RecordingStatus = Literal["recorded", "skipped", "failed"]
_DEFAULT_PUBLICATION = object()
ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE = "recording.absolute_coordinates_unsupported"
ABSOLUTE_COORDINATE_RECORDING_MESSAGE = (
    "Automatically recorded Cases cannot persist absolute screen coordinates or pixel regions; the Explore Run result and evidence are preserved without publishing a Case."
)
_ADDRESS_BAR_AUTOMATION_IDS = frozenset({"view_1017"})
_TAB_MEMORY_USAGE_SUFFIX = " - Memory usage"
_MAX_MERGED_WAIT_MS = 5000
_ESCAPE_KEY_VALUES = frozenset({"{esc}", "{escape}", "esc", "escape"})
_CLICK_RETRY_ALIASES = frozenset({"clickOn", "rightClickOn"})


def _ends_with_unescaped_alternation(pattern: str) -> bool:
    if not pattern.endswith("|"):
        return False
    trailing_backslashes = len(pattern) - 1 - len(pattern[:-1].rstrip("\\"))
    return trailing_backslashes % 2 == 0


def _sanitize_tab_title_re(title_re: str) -> str:
    if _TAB_MEMORY_USAGE_SUFFIX not in title_re:
        return title_re
    prefix = title_re.split(_TAB_MEMORY_USAGE_SUFFIX, 1)[0]
    if not prefix or _ends_with_unescaped_alternation(prefix):
        return title_re
    try:
        re.compile(prefix)
    except re.error:
        return title_re
    return prefix


def _sanitize_locator_dict(locator: dict[str, Any]) -> dict[str, Any]:
    sanitized = dict(locator)
    control_type = sanitized.get("control_type")
    if control_type == "Edit":
        automation_id = sanitized.get("automation_id")
        title = sanitized.get("title")
        if (
            isinstance(automation_id, str)
            and automation_id.strip()
            and isinstance(title, str)
            and (title.startswith(("http://", "https://")) or (automation_id in _ADDRESS_BAR_AUTOMATION_IDS and ("http://" in title or "https://" in title)))
        ):
            sanitized.pop("title", None)
    elif control_type == "TabItem":
        title_re = sanitized.get("title_re")
        if isinstance(title_re, str):
            sanitized["title_re"] = _sanitize_tab_title_re(title_re)
        title = sanitized.get("title")
        if isinstance(title, str) and _TAB_MEMORY_USAGE_SUFFIX in title:
            prefix = title.split(_TAB_MEMORY_USAGE_SUFFIX, 1)[0]
            if prefix:
                sanitized.pop("title", None)
                if "title_re" not in sanitized:
                    sanitized["title_re"] = f"^{re.escape(prefix)}"
    return sanitized


def _sanitize_recorded_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_sanitize_recorded_value(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key == "locator" and isinstance(item, dict):
                result[key] = _sanitize_locator_dict(item)
            else:
                result[key] = _sanitize_recorded_value(item)
        return result
    return value


def _sanitize_recorded_commands(commands: list[Any]) -> list[Any]:
    return [_sanitize_recorded_value(command) for command in commands]


def _command_alias_and_params(command: Any) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(command, dict) or len(command) != 1:
        return None, None
    alias, params = next(iter(command.items()))
    if not isinstance(alias, str):
        return None, None
    return alias, params if isinstance(params, dict) else None


def _is_wait_ms_command(command: Any) -> bool:
    alias, params = _command_alias_and_params(command)
    return alias == "waitMs" and params is not None and isinstance(params.get("duration_ms"), int) and not isinstance(params.get("duration_ms"), bool)


def _is_escape_press_command(command: Any) -> bool:
    alias, params = _command_alias_and_params(command)
    if alias != "pressKey" or params is None:
        return False
    key = params.get("key")
    return isinstance(key, str) and key.strip().lower() in _ESCAPE_KEY_VALUES


def _normalized_click_locator(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if params is None:
        return None
    locator = params.get("locator")
    if not isinstance(locator, dict) or not locator:
        return None
    return {key: value for key, value in locator.items() if value is not None}


def _prune_recorded_detours_indexed(commands: list[Any]) -> tuple[list[Any], list[int], list[str]]:
    """Deterministically prune conservative, zero-risk Explore detours before Case serialization."""
    notes: list[str] = []

    # Rule 3: Prune single-step pressKey({ESC}) recovery of a cancelled hoverOn or identical-locator click retry.
    after_esc: list[tuple[int, Any]] = []
    idx = 0
    total = len(commands)
    while idx < total:
        cmd = commands[idx]
        alias, params = _command_alias_and_params(cmd)
        if alias == "hoverOn" and idx + 1 < total and _is_escape_press_command(commands[idx + 1]):
            esc_key = commands[idx + 1]["pressKey"]["key"]
            notes.append(f"Pruned cancelled hoverOn + pressKey({esc_key}) detour.")
            idx += 2
            continue
        if alias in _CLICK_RETRY_ALIASES and idx + 2 < total and _is_escape_press_command(commands[idx + 1]):
            next_alias, next_params = _command_alias_and_params(commands[idx + 2])
            loc_a = _normalized_click_locator(params)
            loc_b = _normalized_click_locator(next_params)
            if next_alias == alias and loc_a is not None and loc_a == loc_b:
                esc_key = commands[idx + 1]["pressKey"]["key"]
                notes.append(f"Pruned cancelled {alias} + pressKey({esc_key}) retry detour.")
                idx += 2
                continue
        after_esc.append((idx, cmd))
        idx += 1

    # Rule 2: Collapse consecutive waitMs commands into a single bounded waitMs (<= 5000ms).
    after_merge: list[tuple[int, Any]] = []
    idx = 0
    while idx < len(after_esc):
        orig_idx, cmd = after_esc[idx]
        if _is_wait_ms_command(cmd):
            run_end = idx + 1
            while run_end < len(after_esc) and _is_wait_ms_command(after_esc[run_end][1]):
                run_end += 1
            if run_end - idx > 1:
                run_cmds = [item[1] for item in after_esc[idx:run_end]]
                merged_ms = min(sum(item["waitMs"]["duration_ms"] for item in run_cmds), _MAX_MERGED_WAIT_MS)
                merged_params: dict[str, Any] = {"duration_ms": merged_ms}
                first_reason = next(
                    (reason for item in run_cmds if isinstance((reason := item["waitMs"].get("reason")), str) and reason.strip()),
                    None,
                )
                if first_reason is not None:
                    merged_params["reason"] = first_reason
                after_merge.append((orig_idx, {"waitMs": merged_params}))
                notes.append(f"Merged {len(run_cmds)} consecutive waitMs commands into {merged_ms}ms.")
                idx = run_end
                continue
        after_merge.append((orig_idx, cmd))
        idx += 1

    # Rule 1: Drop trailing pure waitMs commands when at least one non-waitMs command precedes them.
    if any(not _is_wait_ms_command(cmd) for _, cmd in after_merge):
        dropped_trailing = 0
        while after_merge and _is_wait_ms_command(after_merge[-1][1]):
            after_merge.pop()
            dropped_trailing += 1
        if dropped_trailing:
            notes.append(f"Pruned {dropped_trailing} trailing waitMs command(s).")

    return [cmd for _, cmd in after_merge], [orig_idx for orig_idx, _ in after_merge], notes


def _prune_recorded_detours(commands: list[Any]) -> tuple[list[Any], list[str]]:
    pruned, _kept_indices, notes = _prune_recorded_detours_indexed(commands)
    return pruned, notes


def _has_xy_coordinate_mapping(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("x"), (int, float))
        and not isinstance(value.get("x"), bool)
        and isinstance(value.get("y"), (int, float))
        and not isinstance(value.get("y"), bool)
    )


def _has_pixel_rect_mapping(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    rect = value.get("rect") if value.get("kind") == "image_rect" and isinstance(value.get("rect"), dict) else value
    if not isinstance(rect, dict):
        return False
    return all(isinstance(rect.get(key), (int, float)) and not isinstance(rect.get(key), bool) for key in ("left", "top", "right", "bottom"))


def _find_absolute_coordinate_fields(params: Any, *, prefix: str = "") -> list[str]:
    """Detect absolute screen/display coordinates or pixel regions in Case command parameters across all platforms."""
    if not isinstance(params, dict):
        return []
    hits: list[str] = []
    for key, value in params.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if value is None:
            continue
        if (
            (key == "reference_screen_size" and isinstance(value, dict))
            or (key in {"point", "start", "end"} and _has_xy_coordinate_mapping(value))
            or (key == "region" and _has_pixel_rect_mapping(value))
        ):
            hits.append(path)
        elif isinstance(value, dict):
            hits.extend(_find_absolute_coordinate_fields(value, prefix=path))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    hits.extend(_find_absolute_coordinate_fields(item, prefix=f"{path}[{index}]"))
    return hits


def _find_absolute_coordinate_commands(commands: list[Any]) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    for index, command in enumerate(commands):
        if not isinstance(command, dict) or not command:
            continue
        alias, params = next(iter(command.items()))
        fields = _find_absolute_coordinate_fields(params)
        if fields:
            violations.append({"command_index": index, "alias": str(alias), "fields": fields})
    return violations


@dataclass
class _StrictCaseRecording:
    status: RecordingStatus
    recording_path: Path
    recorded_case_path: Path | None = None
    published_case_path: Path | None = None
    command_count: int = 0
    required_runtime_secret_names: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped_tool_calls: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    validation_status: str = "not_run"
    draft: bool = False
    case_name: str | None = None
    publication_outcome: str = "not_requested"
    publication_status: Literal["not_requested", "success", "failed"] = "not_requested"
    publication_errors: list[str] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "recording_path": str(self.recording_path),
            "recorded_case_path": str(self.recorded_case_path) if self.recorded_case_path else None,
            "published_case_path": str(self.published_case_path) if self.published_case_path else None,
            "command_count": self.command_count,
            "required_runtime_secret_names": self.required_runtime_secret_names,
            "warnings": self.warnings,
            "skipped_tool_calls": self.skipped_tool_calls,
            "errors": self.errors,
            "validation_status": self.validation_status,
            "draft": self.draft,
            "case_name": self.case_name,
            "publication_outcome": self.publication_outcome,
            "publication_status": self.publication_status,
            "publication_errors": self.publication_errors,
            **self.provenance,
        }


@dataclass(frozen=True)
class RecordingResult:
    status: RecordingStatus
    recording_path: Path
    recorded_case_path: Path | None
    published_case_path: Path | None
    command_count: int
    required_runtime_secret_names: tuple[str, ...]
    warnings: tuple[str, ...]
    skipped_tool_calls: tuple[Mapping[str, str], ...]
    errors: tuple[str, ...]
    validation_status: str
    draft: bool
    case_name: str | None = None
    publication_outcome: str = "not_requested"
    publication_status: Literal["not_requested", "success", "failed"] = "not_requested"
    publication_errors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "skipped_tool_calls", tuple(MappingProxyType(dict(item)) for item in self.skipped_tool_calls))


def _recording_result_from_state(recording: _StrictCaseRecording) -> RecordingResult:
    return RecordingResult(
        status=recording.status,
        recording_path=recording.recording_path,
        recorded_case_path=recording.recorded_case_path,
        published_case_path=recording.published_case_path,
        command_count=recording.command_count,
        required_runtime_secret_names=tuple(recording.required_runtime_secret_names),
        warnings=tuple(recording.warnings),
        skipped_tool_calls=tuple(recording.skipped_tool_calls),
        errors=tuple(recording.errors),
        validation_status=recording.validation_status,
        draft=recording.draft,
        case_name=recording.case_name,
        publication_outcome=recording.publication_outcome,
        publication_status=recording.publication_status,
        publication_errors=tuple(recording.publication_errors),
    )


class RecordingService:
    @staticmethod
    def validate_case_name(value: str) -> str:
        return _valid_case_name(value)

    def record(
        self,
        *,
        run_dir: Path,
        task: Task,
        result: TaskResult,
        settings: Settings,
        allow_failure: bool = False,
        publication_directory: Path | None = None,
        case_name: str | None = None,
        windows_preset_id: str | None = None,
    ) -> RecordingResult:
        recording = _record_dynamic_run_as_strict_case(
            run_dir=run_dir,
            task=task,
            result=result,
            settings=settings,
            allow_failure=allow_failure,
            publication_directory=publication_directory,
            case_name=case_name,
            windows_preset_id=windows_preset_id,
        )
        if recording.recorded_case_path and recording.recorded_case_path.is_file():
            from .runs import RunLifecycleService

            digest = hashlib.sha256(recording.recorded_case_path.read_bytes()).hexdigest()
            relation = {
                "kind": "recording",
                "originating_run_id": result.report.run_id,
                "case_digest": digest,
                "candidate_path": recording.recorded_case_path.name,
                "validation_status": recording.validation_status,
                "review_status": "unknown",
            }
            if recording.published_case_path:
                relation["saved_case_path"] = recording.published_case_path.name
            RunLifecycleService.append_lineage(run_dir, relation)
        return _recording_result_from_state(recording)


def _record_dynamic_run_as_strict_case(
    *,
    run_dir: Path,
    task: Task,
    result: TaskResult,
    settings: Settings,
    allow_failure: bool = False,
    publication_directory: Path | object | None = _DEFAULT_PUBLICATION,
    case_name: str | None = None,
    windows_preset_id: str | None = None,
) -> _StrictCaseRecording:
    run_dir.mkdir(parents=True, exist_ok=True)
    recording_path = run_dir / "recording.json"
    recorded_case_path = run_dir / "recorded.fsq.yaml"
    draft = result.status != "success"
    if draft and not allow_failure:
        recording = _StrictCaseRecording(
            status="skipped",
            recording_path=recording_path,
            warnings=["Run did not finish successfully; use --record-on-failure to write a draft recording."],
            draft=draft,
        )
        _write_recording(recording)
        return recording
    if recorded_case_path.exists():
        recording = _StrictCaseRecording(
            status="failed",
            recording_path=recording_path,
            recorded_case_path=recorded_case_path,
            errors=["recorded.fsq.yaml already exists for this run."],
            draft=draft,
        )
        _write_recording(recording)
        return recording

    collector = _RecordingCollector()
    events = _load_events(run_dir / "events.jsonl")
    if (run_dir / "evidence-events.jsonl").is_file():
        from .runs import RunLifecycleService

        commands, command_mapping = _commands_from_evidence(RunLifecycleService.read_evidence(run_dir), collector)
    else:
        commands = collector.collect(events)
        command_mapping = []
    commands = _sanitize_recorded_commands(commands)
    if command_mapping and len(command_mapping) == len(commands):
        commands, kept_indices, pruning_notes = _prune_recorded_detours_indexed(commands)
        command_mapping = [{**command_mapping[orig_idx], "command_index": new_idx} for new_idx, orig_idx in enumerate(kept_indices)]
    else:
        commands, pruning_notes = _prune_recorded_detours(commands)
    if pruning_notes:
        collector.warnings.extend(pruning_notes)
    coordinate_violations = _find_absolute_coordinate_commands(commands)

    if coordinate_violations:
        summary_items = ", ".join(f"step {item['command_index'] + 1} ({item['alias']}: {', '.join(item['fields'])})" for item in coordinate_violations[:5])
        reason_message = f"{ABSOLUTE_COORDINATE_RECORDING_MESSAGE} Detected: {summary_items}."
        warnings = [*collector.warnings, ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE, reason_message]
        effective_publication_directory = settings.cases.dir if publication_directory is _DEFAULT_PUBLICATION else publication_directory
        recording = _StrictCaseRecording(
            status="failed",
            recording_path=recording_path,
            recorded_case_path=None,
            command_count=0,
            warnings=warnings,
            skipped_tool_calls=collector.skipped_tool_calls,
            errors=[ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE, reason_message],
            validation_status="failed",
            draft=True,
            publication_outcome="failed" if effective_publication_directory is not None else "not_requested",
            publication_status="failed" if effective_publication_directory is not None else "not_requested",
            publication_errors=[reason_message] if effective_publication_directory is not None else [],
            provenance={
                "source_run_id": result.report.run_id,
                "source_task_id": task.id,
                "source_status": result.status,
                "coordinate_violations": coordinate_violations,
            },
        )
        _write_recording(recording)
        return recording

    incomplete = bool(collector.unverified_assertions) or any(item.get("reason") == "sensitive_parameters_redacted" for item in collector.skipped_tool_calls)
    draft = draft or incomplete
    if not commands:
        recording = _StrictCaseRecording(
            status="failed",
            recording_path=recording_path,
            errors=["No replayable commands were found in the dynamic run event log."],
            skipped_tool_calls=collector.skipped_tool_calls,
            warnings=collector.warnings,
            draft=draft,
            publication_status="failed" if publication_directory is not None and incomplete else "not_requested",
            publication_errors=["Incomplete draft recording cannot be published."] if publication_directory is not None and incomplete else [],
        )
        _write_recording(recording)
        return recording

    required_secret_names = sorted(collector.required_runtime_secret_names)
    warnings = list(collector.warnings)
    metadata_doc = _metadata_doc(task, result, settings, required_secret_names, warnings, draft, windows_preset_id=windows_preset_id)
    if case_name is not None:
        metadata_doc["name"] = _valid_case_name(case_name)

    recording = _StrictCaseRecording(
        status="recorded",
        recording_path=recording_path,
        recorded_case_path=recorded_case_path,
        command_count=len(commands),
        required_runtime_secret_names=required_secret_names,
        warnings=warnings,
        skipped_tool_calls=collector.skipped_tool_calls,
        validation_status="not_run",
        draft=draft,
        case_name=metadata_doc["name"],
        provenance={
            "source_run_id": result.report.run_id,
            "source_task_id": task.id,
            "source_status": result.status,
            "command_mapping": command_mapping,
            "unverified_assertions": collector.unverified_assertions,
        },
    )
    try:
        generated_case = FsqCaseLoader().load_text(yaml.safe_dump_all([metadata_doc, commands], sort_keys=False), recorded_case_path)
        content = FsqCaseSerializer(build_capability_registry(platform=settings.harness.platform).snapshot()).serialize(generated_case)
        _atomic_bytes(recorded_case_path, content)
        FsqExecutableStepAdapter(registry_snapshot=build_capability_registry(platform=settings.harness.platform).snapshot()).to_executable_steps(generated_case)
        recording.validation_status = "passed"
    except (ConfigurationError, OSError) as exc:
        recording.status = "failed"
        recording.validation_status = "failed"
        recording.errors.append(str(exc) if isinstance(exc, ConfigurationError) else "Unable to persist recorded Case.")
        recording.recorded_case_path = None
    effective_publication_directory = settings.cases.dir if publication_directory is _DEFAULT_PUBLICATION else publication_directory
    _write_recording(recording)
    if effective_publication_directory is not None and recording.status == "recorded" and recording.validation_status == "passed" and task.planning_reference_kind == "goal" and not incomplete:
        try:
            recording.published_case_path, recording.publication_outcome = publish_recorded_case(
                candidate_path=recorded_case_path,
                destination_directory=effective_publication_directory.resolve(),
                platform=settings.harness.platform,
                case_name=metadata_doc["name"],
            )
        except (ConfigurationError, OSError):
            recording.published_case_path, recording.publication_outcome = None, "failed"
        recording.publication_status = "success" if recording.published_case_path is not None else "failed"
        if recording.published_case_path is None:
            recording.publication_errors.append("Unable to publish recorded Case.")
            recording.warnings.append("case.publication_conflict" if recording.publication_outcome == "conflict" else "case.publication_failed")
    elif effective_publication_directory is not None and incomplete:
        recording.publication_status = "failed"
        recording.publication_errors.append("Incomplete draft recording cannot be published.")
    _write_recording(recording)
    return recording


def _publish_goal_recording(*, recorded_case_path: Path, published_case_path: Path, warnings: list[str]) -> Path | None:
    temporary_path: Path | None = None
    try:
        published_case_path.parent.mkdir(parents=True, exist_ok=True)
        with (
            recorded_case_path.open("rb") as source,
            tempfile.NamedTemporaryFile(
                mode="wb",
                dir=published_case_path.parent,
                prefix=f".{published_case_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary,
        ):
            temporary_path = Path(temporary.name)
            while chunk := source.read(1024 * 1024):
                temporary.write(chunk)
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.replace(published_case_path)
    except OSError:
        warnings.append("Unable to publish the recorded Goal case to the selected platform cases directory.")
        return None
    else:
        temporary_path = None
        return published_case_path
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass


class _RecordingCollector:
    def __init__(self) -> None:
        self.required_runtime_secret_names: set[str] = set()
        self.warnings: list[str] = []
        self.skipped_tool_calls: list[dict[str, Any]] = []
        self.unverified_assertions: list[dict[str, Any]] = []

    def collect(self, events: list[RunEvent]) -> list[dict[str, Any]]:
        commands: list[dict[str, Any]] = []
        starts_by_call_id: dict[str, RunEvent] = {}
        unpaired_starts: list[RunEvent] = []
        for event in events:
            if event.payload.get("lifecycle_phase") in {"onCaseStart", "onCaseComplete"}:
                continue
            if event.type == "tool_call_started":
                if event.tool_call_id:
                    starts_by_call_id[event.tool_call_id] = event
                else:
                    unpaired_starts.append(event)
                continue
            if event.type not in {"tool_call_completed", "tool_call_failed"}:
                continue

            if self._has_replayable_common_policy(event):
                self._collect_common(event, commands)
                continue

            start = starts_by_call_id.get(event.tool_call_id or "") if event.tool_call_id else self._pop_unpaired_start(unpaired_starts, event)
            if start is None:
                continue
            if self._origin(start, event) not in {"platform", "harness"}:
                continue
            self._collect_harness(start, event, commands)
        return commands

    def _collect_common(self, event: RunEvent, commands: list[dict[str, Any]]) -> None:
        payload = event.payload
        if event.type != "tool_call_completed":
            self._skip(event.tool_name, "common tool did not complete successfully")
            return
        replay = self._replay_policy(payload)
        if replay.get("kind") == "fsq_command" and replay.get("alias") == "waitMs":
            duration_ms = payload.get("duration_ms")
            if not isinstance(duration_ms, int):
                self._skip(event.tool_name, "wait_ms event did not include duration_ms")
                return
            params: dict[str, Any] = {"duration_ms": duration_ms}
            reason = payload.get("reason")
            if isinstance(reason, str) and reason:
                params["reason"] = reason
            commands.append({"waitMs": params})
            return
        self._skip(event.tool_name, "common tool replay metadata is not recorded as a command", warn=False)

    def _collect_harness(self, start: RunEvent, event: RunEvent, commands: list[dict[str, Any]]) -> None:
        payload = event.payload
        replay = self._replay_policy(payload) or self._replay_policy(start.payload)
        if replay.get("kind") != "fsq_command":
            self._skip(start.tool_name, "platform tool did not include fsq_command replay metadata")
            return
        if self._step_kind(start, event) == "observation":
            self._skip(start.tool_name, "observation tool is not recorded", warn=False)
            return
        fsq_action_name = replay.get("alias")
        if not isinstance(fsq_action_name, str) or not fsq_action_name:
            self._skip(start.tool_name, "platform tool did not include fsq_command replay alias")
            return
        result_summary = payload.get("result")
        assertion = _ai_assertion_metadata(result_summary.get("metadata") if isinstance(result_summary, dict) else None)
        unresolved = payload.get("status") == "incomplete" and assertion.get("outcome") == "inconclusive"
        if event.type != "tool_call_completed" or (payload.get("status") not in {"passed", "success", None} and not unresolved):
            self._skip(start.tool_name, f"platform action status was {payload.get('status') or event.type}")
            return
        safe_replay_params = payload.get("safe_replay_params")
        args = dict(safe_replay_params) if isinstance(safe_replay_params, dict) else _event_arguments(start.tool_arguments)
        if args is None:
            self._skip(start.tool_name, "platform tool arguments were not a JSON object")
            return
        self._collect_runtime_secret_names(args)
        if unresolved:
            if not isinstance(safe_replay_params, dict):
                self._skip(start.tool_name, "unverified assertion has no safe authored replay parameters")
                return
            self._retain_unverified(assertion, payload.get("step_execution_id") or event.tool_call_id)
        commands.append({fsq_action_name: args})

    def _retain_unverified(self, assertion: dict[str, Any], step_id: str | None) -> None:
        self.unverified_assertions.append({"step_execution_id": step_id, "disposition": "unverified", "ai_assertion": assertion})
        self.warnings.append(f"Visual assertion remains unverified ({assertion.get('error_code') or 'assertion_unverified'}); replay requires a fresh evaluation.")

    def _collect_runtime_secret_names(self, value: Any) -> None:
        if isinstance(value, dict):
            text_type = value.get("textType")
            text = value.get("text")
            if text_type == "runtimeSecret" and isinstance(text, str) and text.strip():
                self.required_runtime_secret_names.add(text.strip())
                return
            for item in value.values():
                self._collect_runtime_secret_names(item)
            return
        if isinstance(value, list):
            for item in value:
                self._collect_runtime_secret_names(item)

    def _origin(self, start: RunEvent, event: RunEvent) -> str:
        origin = start.payload.get("tool_origin") or event.payload.get("tool_origin")
        return str(origin) if origin else "unknown"

    def _has_replayable_common_policy(self, event: RunEvent) -> bool:
        return event.payload.get("tool_origin") == "common" and bool(self._replay_policy(event.payload))

    def _replay_policy(self, payload: dict[str, Any]) -> dict[str, Any]:
        replay = payload.get("replay")
        if isinstance(replay, dict):
            return replay
        replay_kind = payload.get("replay_kind")
        # Legacy event logs used replay_kind before structured replay metadata existed.
        # New recorder behavior must not infer replayability from tool names or fsq_action_name.
        if replay_kind == "waitMs":
            return {"kind": "fsq_command", "alias": "waitMs"}
        return {}

    def _step_kind(self, start: RunEvent, event: RunEvent) -> str | None:
        for payload in (event.payload, start.payload):
            value = payload.get("step_kind")
            if isinstance(value, str):
                return value
            metadata = payload.get("metadata")
            if isinstance(metadata, dict):
                value = metadata.get("step_kind")
                if isinstance(value, str):
                    return value
        return None

    def _pop_unpaired_start(self, starts: list[RunEvent], event: RunEvent) -> RunEvent | None:
        if event.tool_name:
            for index, start in enumerate(starts):
                if start.tool_name == event.tool_name:
                    return starts.pop(index)
        return starts.pop(0) if starts else None

    def _skip(self, tool_name: str | None, reason: str, *, warn: bool = True) -> None:
        self.skipped_tool_calls.append({"tool_name": tool_name or "unknown", "reason": reason})
        if warn:
            self.warnings.append(f"Skipped {tool_name or 'unknown'}: {reason}")


def _load_events(path: Path) -> list[RunEvent]:
    if not path.exists():
        return []
    events: list[RunEvent] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            events.append(RunEvent.model_validate_json(line))
        except ValueError:
            continue
    return events


def _event_arguments(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _validated_windows_preset_id(windows_preset_id: str | None) -> str | None:
    if windows_preset_id is None:
        return None
    preset_id = windows_preset_id.strip()
    if not preset_id or "/" in preset_id or "\\" in preset_id or ":" in preset_id:
        return None
    try:
        catalogue = load_windows_application_catalogue()
    except ConfigurationError:
        return None
    valid_ids = {entry.id for entry in catalogue}
    return preset_id if preset_id in valid_ids else None


def _metadata_doc(
    task: Task,
    result: TaskResult,
    settings: Settings,
    required_secret_names: list[str],
    warnings: list[str],
    draft: bool,
    *,
    windows_preset_id: str | None = None,
) -> dict[str, Any]:
    from .runs import RunLifecycleService

    secrets = tuple(settings.runtime_secrets.private_values().values())
    app_id = (
        settings.harness.android.app_id
        if settings.harness.platform == "android"
        else settings.harness.ios.bundle_id
        if settings.harness.platform == "ios"
        else (None if settings.harness.macos.bundle_id == "auto" else settings.harness.macos.bundle_id)
        if settings.harness.platform == "macos"
        else _validated_windows_preset_id(windows_preset_id)
        if settings.harness.platform == "windows"
        else None
    )
    reference = task.planning_reference_text or ""
    goal = " ".join((reference if reference.strip() else task.name).split())
    identity = [settings.harness.platform, goal] if task.planning_reference_kind == "goal" else [settings.harness.platform, task.name, task.description]
    name = "case-" + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    description = goal if task.planning_reference_kind == "goal" else task.description
    doc: dict[str, Any] = {
        "schemaVersion": "fsq.ai-test/v1",
        "name": RunLifecycleService.safe_text(name, secrets),
        "description": RunLifecycleService.safe_text(description, secrets),
        "platform": settings.harness.platform,
        "tags": ["recorded", "dynamic-llm"],
    }
    if app_id:
        doc["appId"] = app_id
    return doc


def _write_recording(recording: _StrictCaseRecording) -> None:
    path = recording.recording_path
    root = path.parent.resolve()
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("Recording manifest must remain contained in its Run.")
    descriptor, temporary = tempfile.mkstemp(prefix=".recording-", suffix=".tmp", dir=root)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(json.dumps(recording.to_json(), indent=2, ensure_ascii=False).encode("utf-8") + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Recording manifest must remain contained in its Run.")
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _valid_case_name(value: str) -> str:
    name = value.strip()
    if not name or name.startswith(".") or ".." in name or name.casefold().endswith(FSQ_CASE_SUFFIX) or any(char in '/\\:*?"<>|[]' or ord(char) < 32 or 127 <= ord(char) <= 159 for char in name):
        raise ConfigurationError("Invalid Case name.", context={"code": "case.name"})
    return name


def _atomic_bytes(path: Path, content: bytes, *, create_only: bool = False) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if create_only:
            os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish_recorded_case(
    *,
    candidate_path: Path,
    destination_directory: Path,
    platform: str,
    case_name: str,
    publication_bytes: bytes | None = None,
    expected_candidate_sha256: str | None = None,
    header_comment: str | None = None,
) -> tuple[Path | None, str]:
    """Publish a recording, or a verified host-safe derivative of a recovered recording."""
    recovered = publication_bytes is not None
    if recovered != (expected_candidate_sha256 is not None):
        raise ConfigurationError("Recovered publication requires both a candidate digest and publication bytes.")
    if recovered and (
        platform != "windows"
        or candidate_path.name != f"recorded{FSQ_CASE_SUFFIX}"
        or candidate_path.parent.parent.parts[-3:] != (".fsq", "runs", "windows")
        or candidate_path.resolve() != candidate_path.absolute()
        or candidate_path.is_symlink()
    ):
        raise ConfigurationError("Recovered recording is not a contained Windows Run candidate.")
    name = _valid_case_name(case_name)
    root = destination_directory.resolve()
    destination = root / f"{name}{FSQ_CASE_SUFFIX}"
    if destination.is_symlink() or destination.resolve().parent != root:
        raise ConfigurationError("Case publication must remain in its directory.")
    candidate_bytes = candidate_path.read_bytes()
    candidate_digest = hashlib.sha256(candidate_bytes).hexdigest()
    if recovered and candidate_digest != expected_candidate_sha256:
        raise ConfigurationError("Recovered recording digest does not match the candidate.")
    if not is_fsq_case_file(candidate_path):
        raise ConfigurationError(f"FSQ case files must use the {FSQ_CASE_SUFFIX} suffix.")
    try:
        case = FsqCaseLoader().load_text(candidate_bytes.decode("utf-8"), candidate_path)
    except UnicodeError as exc:
        raise ConfigurationError("Recording is not valid UTF-8.") from exc
    if case.config.platform != platform:
        raise ConfigurationError("Case platform mismatch.")
    mapping = _publication_mapping(candidate_path, case, recovered=recovered)
    if publication_bytes is not None:
        case = _recovered_publication_case(candidate_path, case, publication_bytes)
    coordinate_violations = _find_absolute_coordinate_commands(list(case.commands))
    if coordinate_violations:
        summary_items = ", ".join(f"step {item['command_index'] + 1} ({item['alias']}: {', '.join(item['fields'])})" for item in coordinate_violations[:5])
        raise ConfigurationError(
            f"{ABSOLUTE_COORDINATE_RECORDING_MESSAGE} Detected: {summary_items}.",
            context={"code": ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE},
        )
    case = case.model_copy(update={"config": case.config.model_copy(update={"name": name})})
    content = FsqCaseSerializer(build_capability_registry(platform=platform).snapshot()).serialize(case, header_comment=header_comment)
    if candidate_path.read_bytes() != candidate_bytes:
        raise ConfigurationError("Recording source changed during publication.")
    outcome = "created"
    try:
        root.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if destination.read_bytes() != content:
                return None, "conflict"
            outcome = "unchanged"
        else:
            try:
                _atomic_bytes(destination, content, create_only=True)
            except FileExistsError:
                if destination.read_bytes() != content:
                    return None, "conflict"
                outcome = "unchanged"
        if mapping is not None:
            _append_publication_lineage(candidate_path, candidate_digest, destination, content, mapping)
    except OSError:
        return None, "failed"
    return destination, outcome


def _publication_mapping(candidate_path: Path, case: FsqCase, *, recovered: bool) -> list[dict[str, Any]] | None:
    from .runs import RunLifecycleService, load_run_metadata

    root = candidate_path.parent.resolve()
    recording_path = root / "recording.json"
    if not recovered and not recording_path.is_file():
        return None
    if candidate_path.is_symlink() or recording_path.is_symlink():
        raise ConfigurationError("Recording source changed during publication.")
    try:
        recording = json.loads(recording_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigurationError("Recording manifest is unavailable or invalid.") from exc
    if not isinstance(recording, dict):
        raise ConfigurationError("Recording manifest is invalid.")
    if not recovered and not recording.get("source_run_id") and not recording.get("command_mapping"):
        return None
    mapping = recording.get("command_mapping")
    if recording.get("source_run_id") != root.name or not isinstance(mapping, list):
        raise ConfigurationError("Recording source identity is invalid.")
    if (recovered or mapping) and (
        len(mapping) != len(case.commands) or any(not isinstance(item, dict) or type(item.get("command_index")) is not int or item["command_index"] != index for index, item in enumerate(mapping))
    ):
        raise ConfigurationError("Recording command mapping is invalid.")
    if recovered:
        if any(
            not all(isinstance(item.get(key), str) and 0 < len(item[key]) <= 2000 for key in ("source_step_id", "step_execution_id"))
            or not isinstance(item.get("invocation_path"), list)
            or not item["invocation_path"]
            or any(not isinstance(part, str) or len(part) > 2000 for part in item["invocation_path"])
            for item in mapping
        ):
            raise ConfigurationError("Recovered recording is missing valid command-to-execution links.")
        facts = (recording.get("status"), recording.get("source_status"), recording.get("validation_status"), recording.get("draft"))
        if facts[:3] != ("recorded", "success", "passed") or facts[3] is not False:
            raise ConfigurationError("Recovered recording is not a validated passing candidate.")
        if (root / "run.json").is_symlink() or (root / "execution-result.json").is_symlink():
            raise ConfigurationError("Recovered Run execution facts must remain inside the Run.")
        try:
            metadata = load_run_metadata(root)
            frozen = RunLifecycleService.load_result(root)
        except (OSError, ValueError) as exc:
            raise ConfigurationError("Recovered Run execution facts are unavailable or invalid.") from exc
        expected = (root.name, case.config.platform, "explore", "success")
        if (
            (metadata.run_id, metadata.platform, metadata.mode, metadata.status) != expected
            or (frozen.run_id, frozen.platform, frozen.mode, frozen.outcome) != expected
            or metadata.source.kind != "goal"
            or metadata.execution_result != "execution-result.json"
            or metadata.artifacts.candidate_case != candidate_path.name
        ):
            raise ConfigurationError("Recovered recording is not bound to a passing Explore Run.")
        steps = {step_id: step for step in frozen.steps if isinstance((step_id := step.get("step_execution_id") or step.get("step_id")), str)}
        for item in mapping:
            step = steps.get(item["step_execution_id"])
            if step is None or step.get("source_step_id") != item["source_step_id"] or step.get("invocation_path") != item["invocation_path"]:
                raise ConfigurationError("Recovered recording command links do not match the frozen execution.")
        mapping = [{key: item[key] for key in ("command_index", "source_step_id", "step_execution_id", "invocation_path")} for item in mapping]
    if (root / "saved-cases").is_symlink() or (root / "lineage.jsonl").is_symlink():
        raise ConfigurationError("Saved Case provenance must remain inside its Run.")
    return mapping


def _recovered_publication_case(candidate_path: Path, candidate: FsqCase, content: bytes) -> FsqCase:
    try:
        published = FsqCaseLoader().load_text(content.decode("utf-8"), candidate_path)
    except UnicodeError as exc:
        raise ConfigurationError("Recovered publication is not valid UTF-8.") from exc
    config = candidate.config
    app_id = config.app_id
    if app_id and (PureWindowsPath(app_id).drive or "\\" in app_id or "/" in app_id):
        config = config.model_copy(update={"app_id": None})
    expected = yaml.safe_dump({"config": config.model_dump(mode="json"), "commands": candidate.commands}, sort_keys=True)
    actual = yaml.safe_dump({"config": published.config.model_dump(mode="json"), "commands": published.commands}, sort_keys=True)
    if expected != actual:
        raise ConfigurationError("Recovered publication may only remove a Sandbox application path; it cannot change the Case commands or other metadata.")
    return published


def _append_publication_lineage(candidate_path: Path, candidate_digest: str, destination: Path, content: bytes, mapping: list[dict[str, Any]]) -> None:
    from .runs import RunLifecycleService

    root = candidate_path.parent.resolve()
    digest = hashlib.sha256(content).hexdigest()
    snapshot_dir = root / "saved-cases"
    if snapshot_dir.is_symlink():
        raise ConfigurationError("Saved Case snapshots must remain in the Run.")
    snapshot_dir.mkdir(exist_ok=True)
    snapshot = snapshot_dir / f"{digest}{FSQ_CASE_SUFFIX}"
    if snapshot.is_symlink():
        raise ConfigurationError("Saved Case snapshot is unsafe.")
    try:
        _atomic_bytes(snapshot, content, create_only=True)
    except FileExistsError:
        if snapshot.read_bytes() != content:
            raise ConfigurationError("Saved Case snapshot identity conflicts.") from None
    RunLifecycleService.append_lineage(
        root,
        {
            "kind": "recording",
            "originating_run_id": root.name,
            "candidate_digest": candidate_digest,
            "candidate_path": candidate_path.name,
            "case_digest": digest,
            "saved_case_path": destination.name,
            "saved_snapshot_path": snapshot.relative_to(root).as_posix(),
            "command_mapping": mapping,
            "validation_status": "passed",
            "review_status": "unknown",
        },
    )


def _ai_assertion_metadata(metadata: Any) -> dict[str, Any]:
    harness_metadata = metadata.get("harness_metadata") if isinstance(metadata, dict) else None
    assertion = harness_metadata.get("ai_assertion") if isinstance(harness_metadata, dict) else None
    return assertion if isinstance(assertion, dict) else {}


def _commands_from_evidence(bundle, collector):
    commands = []
    mapping = []
    for result in bundle.steps:
        if result.metadata.get("lifecycle_phase") in {"onCaseStart", "onCaseComplete"} or result.metadata.get("hook_origin") in {"config", "case"}:
            continue
        invoke = next((phase for phase in result.phase_reports if phase.phase == "invoke"), None)
        if invoke is None:
            continue
        metadata = invoke.metadata
        assertion = _ai_assertion_metadata(metadata)
        unresolved = result.status == "incomplete" and assertion.get("outcome") == "inconclusive"
        if result.status != "passed" and not unresolved:
            continue
        replay = metadata.get("replay")
        if not isinstance(replay, dict) or replay.get("kind") != "fsq_command" or metadata.get("step_kind") in {"observation", "diagnostic"}:
            continue
        params = metadata.get("safe_replay_params", {})
        if metadata.get("replay_unavailable_reason") == "sensitive_parameters_redacted":
            collector.skipped_tool_calls.append({"step_id": result.step_id, "reason": "sensitive_parameters_redacted"})
            collector.warnings.append("A recorded action has redacted parameters; the Case is an incomplete draft.")
            continue
        if not isinstance(params, dict):
            continue
        alias = replay.get("alias")
        if not isinstance(alias, str) or not alias:
            continue
        collector._collect_runtime_secret_names(params)
        if unresolved:
            collector._retain_unverified(assertion, result.step_execution_id or result.step_id)
        commands.append({alias: params})
        mapping.append(
            {"command_index": len(commands) - 1, "source_step_id": result.source_step_id, "step_execution_id": result.step_execution_id or result.step_id, "invocation_path": result.invocation_path}
        )
    return commands, mapping
