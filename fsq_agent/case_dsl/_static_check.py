# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fsq_agent.case_dsl._hygiene import check_case_hygiene
from fsq_agent.case_dsl._lifecycle_validation import validate_case_lifecycle_references
from fsq_agent.case_dsl._loader import FsqCaseLoader, is_fsq_case_file
from fsq_agent.case_dsl._serializer import FsqCaseSerializer
from fsq_agent.case_dsl._step_adapter import FsqExecutableStepAdapter
from fsq_agent.case_dsl._validation import FsqCaseValidator
from fsq_agent.models import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from fsq_agent.models import CapabilityRegistrySnapshot, FsqCase

SUPPORTED_CASE_PLATFORMS = frozenset({"web", "android", "windows", "macos", "ios"})
ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE = "recording.absolute_coordinates_unsupported"
ABSOLUTE_COORDINATE_RECORDING_MESSAGE = (
    "Automatically recorded Cases cannot persist absolute screen coordinates or pixel regions; the Explore Run result and evidence are preserved without publishing a Case."
)
SENSITIVE_PARAMETERS_REDACTED_ERROR_CODE = "case.sensitive_parameters_redacted"
SENSITIVE_PARAMETERS_REDACTED_MESSAGE = "Case contains steps whose sensitive parameters were redacted and cannot be replayed safely."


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


def find_absolute_coordinate_commands(commands: Sequence[Any]) -> list[dict[str, Any]]:
    """Return every command index/alias/fields carrying absolute screen coordinates or pixel regions."""
    violations: list[dict[str, Any]] = []
    for index, command in enumerate(commands):
        if not isinstance(command, dict) or not command:
            continue
        alias, params = next(iter(command.items()))
        fields = _find_absolute_coordinate_fields(params)
        if fields:
            violations.append({"command_index": index, "alias": str(alias), "fields": fields})
    return violations


def _find_sensitive_redacted_violations(
    case: FsqCase,
    *,
    recording_skipped_calls: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = [
        {"source": "recording", "step_id": item.get("step_id")} for item in recording_skipped_calls if isinstance(item, Mapping) and item.get("reason") == "sensitive_parameters_redacted"
    ]

    props = case.config.properties if isinstance(case.config.properties, dict) else {}
    rec_meta = props.get("recording")
    if isinstance(rec_meta, dict):
        skipped = rec_meta.get("skipped_tool_calls")
        if isinstance(skipped, list):
            violations.extend(
                {"source": "properties.recording", "step_id": item.get("step_id")} for item in skipped if isinstance(item, dict) and item.get("reason") == "sensitive_parameters_redacted"
            )

    for index, command in enumerate(case.commands):
        if not isinstance(command, dict) or len(command) != 1:
            continue
        alias, params = next(iter(command.items()))
        if isinstance(params, dict) and (params.get("replay_unavailable_reason") == "sensitive_parameters_redacted" or params.get("reason") == "sensitive_parameters_redacted"):
            violations.append({"source": "command", "command_index": index, "alias": str(alias)})
    return violations


@dataclass(frozen=True)
class CaseStaticCheckDiagnostic:
    code: str
    message: str
    file: str
    step_index: int | None = None
    field_path: tuple[str | int, ...] = ()


@dataclass(frozen=True)
class CaseStaticCheckResult:
    valid: bool
    case: FsqCase | None = None
    canonical_bytes: bytes | None = None
    errors: tuple[CaseStaticCheckDiagnostic, ...] = ()
    warnings: tuple[str, ...] = ()


def run_case_static_check(
    *,
    text: str,
    path: Path,
    registry_snapshot_factory: Callable[[str], CapabilityRegistrySnapshot],
    project_root: Path | None = None,
    include_warnings: bool = True,
    header_comment: str | None = None,
    recording_skipped_calls: Sequence[Mapping[str, Any]] = (),
) -> CaseStaticCheckResult:
    """Unified Stage A static check shared by `case create` and `case format --check`.

    Enforces all 6 hard-blocking Errors:
      1. FsqCaseLoader YAML/Schema (and suffix / supported platform)
      2. FsqCaseValidator command & parameter validation (via validator + serializer)
      3. FsqExecutableStepAdapter executable compilation
      4. validate_case_lifecycle_references hook containment / existence / cycle check
      5. find_absolute_coordinate_commands absolute pixel coordinate / region rejection
      6. sensitive_parameters_redacted rejection

    Optionally collects the 7 non-blocking `case.hygiene.*` warnings when `include_warnings=True`.
    Disabling `include_warnings` never bypasses hard Errors. Pure-action/hook Cases with zero
    assertions are always permitted.
    """

    def _fail(message: str, *, code: str, step_index: int | None = None, field_path: list[Any] | None = None) -> None:
        context: dict[str, Any] = {"code": code, "field_path": field_path or []}
        if step_index is not None:
            context["step_index"] = step_index
        raise ConfigurationError(message, context=context)

    try:
        if not is_fsq_case_file(path):
            _fail("Unsupported Case filename.", code="case.suffix")
        case = FsqCaseLoader().load_text(text, path)
        if case.config.platform not in SUPPORTED_CASE_PLATFORMS:
            _fail("Unsupported platform.", code="case.platform", field_path=["platform"])

        snapshot = registry_snapshot_factory(case.config.platform)
        FsqCaseValidator(snapshot).validate(case)
        canonical = FsqCaseSerializer(snapshot).serialize(case, header_comment=header_comment)
        FsqExecutableStepAdapter(snapshot).to_executable_steps(case)
        validate_case_lifecycle_references(case, project_root=project_root)

        coordinate_violations = find_absolute_coordinate_commands(list(case.commands))
        if coordinate_violations:
            summary_items = ", ".join(f"step {item['command_index'] + 1} ({item['alias']}: {', '.join(item['fields'])})" for item in coordinate_violations[:5])
            first = coordinate_violations[0]
            _fail(
                f"{ABSOLUTE_COORDINATE_RECORDING_MESSAGE} Detected: {summary_items}.",
                code=ABSOLUTE_COORDINATE_RECORDING_ERROR_CODE,
                step_index=first["command_index"],
                field_path=list(first["fields"][:1]),
            )

        redacted_violations = _find_sensitive_redacted_violations(case, recording_skipped_calls=recording_skipped_calls)
        if redacted_violations:
            first_redacted = redacted_violations[0]
            _fail(
                SENSITIVE_PARAMETERS_REDACTED_MESSAGE,
                code=SENSITIVE_PARAMETERS_REDACTED_ERROR_CODE,
                step_index=first_redacted.get("command_index"),
            )

        warnings = tuple(check_case_hygiene(case)) if include_warnings else ()
        return CaseStaticCheckResult(valid=True, case=case, canonical_bytes=canonical, errors=(), warnings=warnings)
    except ConfigurationError as exc:
        context = exc.context if isinstance(exc.context, dict) else {}
        raw_errors = context.get("validation_errors") or [{"loc": context.get("field_path", []), "msg": str(exc)}]
        diagnostics = tuple(
            CaseStaticCheckDiagnostic(
                code=str(context.get("code", "case.invalid")),
                message=str(item.get("msg", str(exc))),
                file=str(path),
                step_index=context.get("step_index") if isinstance(context.get("step_index"), int) else None,
                field_path=tuple(item.get("loc") or ()),
            )
            for item in raw_errors
        )
        return CaseStaticCheckResult(valid=False, case=None, canonical_bytes=None, errors=diagnostics, warnings=())
