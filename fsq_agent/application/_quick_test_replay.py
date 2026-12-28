# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args
from xml.etree import ElementTree as ET

from fsq_agent.ai_services import validate_quick_test_web_url
from fsq_agent.application._case_suggestion import suggest_case
from fsq_agent.application._quick_test import (
    _bind_runtime_paths,
    _bind_runtime_secrets,
    _bind_target,
    _require_ios_signing,
    _resolve_explicit_native_app,
    _run_store_root,
    _validate_windows_target_options,
)
from fsq_agent.application._quick_test_diagnosis import build_quick_test_error_diagnosis, build_quick_test_run_diagnosis
from fsq_agent.application._strict_replay_core import (
    collect_strict_secret_values,
    execute_strict_replay_core,
    load_strict_case,
    resolve_android_run_serial,
    resolve_ios_run_device,
)
from fsq_agent.application.contracts import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    QuickTestReplayRequest,
    QuickTestReplayResult,
    QuickTestSuiteReplayRequest,
    QuickTestSuiteReplayResult,
)
from fsq_agent.application.doctor import diagnose_platform_settings
from fsq_agent.application.runs import _contained_existing
from fsq_agent.case_dsl import FsqCaseLoader, is_fsq_case_file
from fsq_agent.config import ProjectConfig, Settings, load_platform_settings, load_project_config, load_windows_application_catalogue, merge_launch_args
from fsq_agent.environments import PlatformRuntimeService
from fsq_agent.execution import RunLifecycleService, load_run_metadata
from fsq_agent.models import (
    AndroidTarget,
    ConfigurationError,
    ExternalPopupSettings,
    IOSTarget,
    MacOSTarget,
    WebTarget,
    WindowsTarget,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from fsq_agent.models import AndroidVisualAssertionPolicy, HarnessContext


def _resolve_replay_case_path(case_path: Path, current_directory: Path) -> Path:
    candidate = case_path if case_path.is_absolute() else (current_directory / case_path)
    if not candidate.is_file():
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_NOT_FOUND,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Case not found: {case_path}",
            action="Provide an existing *.fsq.yaml Case path.",
        )
    resolved = candidate.resolve()
    if not is_fsq_case_file(resolved):
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="Unsupported Case filename.",
            action="Provide an existing *.fsq.yaml Case path.",
        )
    return resolved


def _resolve_web_channel_and_executable(explicit_channel: str | None) -> tuple[str, Path]:
    runtime = PlatformRuntimeService()
    supported = get_args(WebTarget.model_fields["browser_channel"].annotation)
    if explicit_channel is not None:
        if explicit_channel not in supported:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Unsupported Web browser channel: {explicit_channel}",
                action=f"Pass one of: {', '.join(supported)}.",
            )
        candidates = runtime.discover_web_executables(explicit_channel)
        valid = [path for path in candidates if runtime.web_executable_matches_channel(explicit_channel, path)]
        if len(valid) == 1:
            return explicit_channel, valid[0]
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message=f"Browser channel '{explicit_channel}' is not unambiguously installed on this host.",
            action="Install the selected browser channel or omit --device to auto-detect a single available browser.",
        )

    available: list[tuple[str, Path]] = []
    for channel in supported:
        try:
            candidates = runtime.discover_web_executables(channel)
            valid = [path for path in candidates if runtime.web_executable_matches_channel(channel, path)]
            if len(valid) == 1:
                available.append((channel, valid[0]))
        except Exception:  # noqa: BLE001, S112 - isolate channel discovery.
            continue
    if len(available) == 1:
        return available[0]
    if not available:
        raise ApplicationError(
            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message="No supported Web browser channel is available on this host.",
            action="Install Chrome, Edge, or Chromium before running Web replay.",
        )
    raise ApplicationError(
        code=ApplicationErrorCode.QUICK_TEST_INSUFFICIENT,
        category=ApplicationErrorCategory.REQUEST_VALIDATION,
        message=f"Multiple Web browser channels are available: {', '.join(channel for channel, _ in available)}.",
        action="Pass --device <chrome|msedge|chromium> or configure web.target_id in fsq.yaml.",
        details={"available_channels": [channel for channel, _ in available]},
    )


def _resolve_replay_web_url(raw_url: str) -> str:
    try:
        return validate_quick_test_web_url(raw_url)
    except ValueError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_INVALID_WEB_ADDRESS,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=str(exc),
            action="Provide a complete http:// or https:// URL without credentials.",
        ) from exc


def _resolve_native_app_source(
    *,
    request_app: str | None,
    project_app: str | None,
    case_app_id: str | None,
) -> tuple[str | None, bool, str | None]:
    """Apply strict 3-tier precedence: CLI --app > project fsq.yaml > Case header appId."""
    if request_app is not None:
        return request_app, False, "cli"
    if project_app is not None:
        return project_app, True, "project_config"
    if case_app_id is not None and case_app_id.strip():
        return case_app_id.strip(), False, "case_header"
    return None, False, None


def _bind_native_replay_target(
    *,
    target: AndroidTarget | MacOSTarget | IOSTarget | WindowsTarget,
    settings: Settings,
    android_serial: str | None,
    ios_udid: str | None,
    preset_id: str | None,
    source: str,
    launch_args: Sequence[str] = (),
) -> dict[str, object]:
    _bind_target(settings, target, android_serial or ios_udid, launch_args=launch_args)
    if isinstance(target, AndroidTarget):
        return {"platform": "android", "app_id": target.app_id, "device": android_serial, "source": source}
    if isinstance(target, IOSTarget):
        resolved: dict[str, object] = {"platform": "ios", "device": ios_udid, "source": source}
        if target.bundle_id:
            resolved["bundle_id"] = target.bundle_id
        if target.app_path is not None:
            resolved["app_path"] = str(target.app_path)
        return resolved
    if isinstance(target, MacOSTarget):
        resolved = {"platform": "macos", "source": source}
        if target.bundle_id:
            resolved["bundle_id"] = target.bundle_id
        if target.app_path is not None:
            resolved["app_path"] = str(target.app_path)
        return resolved
    # Windows
    resolved = {"platform": "windows", "app_path": str(target.app_path), "source": source}
    if target.window_title_re:
        resolved["window_title_re"] = target.window_title_re
    if launch_args:
        resolved["launch_args"] = list(launch_args)
    if preset_id:
        resolved["preset_id"] = preset_id
    return resolved


def replay_quick_test(
    request: QuickTestReplayRequest,
    *,
    event_sink: Callable[[dict[str, object]], object] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    expected_source_sha256: str | None = None,
    visual_assertion_policy_resolver: Callable[[HarnessContext, int], AndroidVisualAssertionPolicy | None] | None = None,
) -> QuickTestReplayResult:
    """Deterministically replay one FSQ Case without model target inference."""

    def _emit_progress(payload: dict[str, object]) -> None:
        if event_sink is not None:
            event_sink(payload)

    _emit_progress({"phase": "preparing", "message": "Preparing Quick Test Case replay..."})

    current_directory = request.current_directory.expanduser().resolve()
    case_path = _resolve_replay_case_path(request.case_path, current_directory)
    case, source_before = load_strict_case(case_path)
    if expected_source_sha256 is not None and hashlib.sha256(source_before).hexdigest() != expected_source_sha256:
        raise ApplicationError(
            code=ApplicationErrorCode.RUN_SOURCE_CHANGED,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Case source changed after it was selected for replay.",
            action="Review the current Case and submit a new request.",
        )
    platform = case.config.platform

    _validate_windows_target_options(
        platform,
        launch_args=request.launch_args,
        window_title_re=request.window_title_re,
        external_popups=request.external_popups,
    )

    if platform == "web" and request.app is not None:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="--app is not supported for Web Cases.",
            action="Use --url to override the Web base URL or --device to select a browser channel.",
        )
    if platform != "web" and request.url is not None:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="--url is supported only for Web Cases.",
            action="Omit --url or replay a Web Case.",
        )
    if platform in {"windows", "macos"} and request.device is not None:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"--device is not supported for {platform} Cases.",
            action="Omit --device for desktop platforms.",
        )

    project_config: ProjectConfig | None = None
    try:
        project_config = load_project_config(current_directory)
    except ConfigurationError as exc:
        from fsq_agent.application._errors import sanitize_configuration_error_details

        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Fix or remove the invalid fsq.yaml configuration.",
            details=sanitize_configuration_error_details(getattr(exc, "context", None)),
        ) from exc
    platform_cfg = project_config.platform_config(platform) if project_config is not None else None

    quick_test_root = _run_store_root(request.user_config_root)
    settings = load_platform_settings(platform, user_config_root=request.user_config_root, load_provider=False)
    _bind_runtime_paths(settings, quick_test_root, case_path.parent)
    if platform_cfg is not None and platform_cfg.case_lifecycle is not None:
        settings.case_lifecycle = settings.case_lifecycle.model_copy(
            update={
                "on_case_start": [*settings.case_lifecycle.on_case_start, *platform_cfg.case_lifecycle.on_case_start],
                "on_case_complete": [*platform_cfg.case_lifecycle.on_case_complete, *settings.case_lifecycle.on_case_complete],
            }
        )
    physical_ios = False
    android_serial: str | None = None
    ios_udid: str | None = None
    resolved_target: dict[str, object]

    if platform == "web":
        raw_url = request.url if request.url is not None else (platform_cfg.url if platform_cfg is not None else None)
        validated_url = _resolve_replay_web_url(raw_url) if raw_url is not None else None
        effective_channel = request.device if request.device is not None else (platform_cfg.target_id if platform_cfg is not None else None)
        channel, executable = _resolve_web_channel_and_executable(effective_channel)
        settings.harness.web.channel = channel
        settings.harness.web.browser_executable_path = executable
        if validated_url is not None:
            settings.harness.web.base_url = validated_url
        url_source = "cli" if request.url is not None else ("project_config" if (platform_cfg is not None and platform_cfg.url is not None) else "default")
        device_source = "cli" if request.device is not None else ("project_config" if (platform_cfg is not None and platform_cfg.target_id is not None) else "default")
        resolved_target = {
            "platform": "web",
            "channel": channel,
            "browser_executable_path": str(executable),
            "source": url_source if validated_url is not None else device_source,
        }
        if validated_url is not None:
            resolved_target["url"] = validated_url
    else:
        raw_app, from_project_config, app_source = _resolve_native_app_source(
            request_app=request.app,
            project_app=platform_cfg.app if platform_cfg is not None else None,
            case_app_id=case.config.app_id,
        )
        if raw_app is None or app_source is None:
            raise ApplicationError(
                code=ApplicationErrorCode.QUICK_TEST_APPLICATION_MISSING,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"No target application resolved for {platform} Case '{case.id}'.",
                action="Provide --app <target> on the command line or configure the platform target in fsq.yaml.",
                details={"platform": platform, "case_id": case.id},
            )
        effective_device = request.device if request.device is not None else (platform_cfg.target_id if platform_cfg is not None else None)
        if platform == "android":
            android_serial = resolve_android_run_serial(settings, effective_device)
        elif platform == "ios":
            device = resolve_ios_run_device(effective_device)
            ios_udid = device.udid
            physical_ios = device.kind == "device"
            if physical_ios:
                _require_ios_signing(settings, request.user_config_root)
        windows_catalogue = load_windows_application_catalogue() if platform == "windows" else None
        base_dir = project_config.root_dir if (from_project_config and project_config is not None) else current_directory
        target, _display_name, preset_id = _resolve_explicit_native_app(
            bundle_id_only=platform == "ios" and app_source == "case_header",
            platform=platform,
            raw_app=raw_app,
            physical_ios=physical_ios,
            base_dir=base_dir,
            from_project_config=from_project_config,
            project_config=project_config,
            catalogue=windows_catalogue,
        )
        if isinstance(target, WindowsTarget) and request.window_title_re is not None:
            target = target.model_copy(update={"window_title_re": request.window_title_re})
        effective_launch_args = merge_launch_args(
            platform_cfg.launch_args if platform_cfg is not None else None,
            None,
            request.launch_args,
        )
        resolved_target = _bind_native_replay_target(
            target=target,
            settings=settings,
            android_serial=android_serial,
            ios_udid=ios_udid,
            preset_id=preset_id,
            source=app_source,
            launch_args=effective_launch_args,
        )
        if platform == "windows":
            settings.harness.windows.external_popups = (
                request.external_popups
                if request.external_popups is not None
                else (platform_cfg.external_popups if platform_cfg is not None and platform_cfg.external_popups is not None else ExternalPopupSettings())
            )

    _bind_runtime_secrets(
        settings,
        project_config=project_config,
        request_secret_env=request.secret_env,
        user_config_root=request.user_config_root,
    )

    diagnosis = diagnose_platform_settings(settings, provider_checks=False)
    if diagnosis.commands.case_test.status != "ready":
        blocked = diagnosis.commands.case_test
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_PREREQUISITES,
            category=ApplicationErrorCategory.UNAVAILABLE,
            message=blocked.message or "Strict replay prerequisites are not ready.",
            action=blocked.action,
            details={"platform": platform, "reason": blocked.code},
        )

    core_result = execute_strict_replay_core(
        case_path=case_path,
        case=case,
        source_before=source_before,
        settings=settings,
        run_store_root=quick_test_root,
        platform=platform,
        android_serial=android_serial,
        ios_udid=ios_udid,
        allow_shell_hooks=request.allow_shell_hooks,
        project_root=project_config.root_dir if project_config is not None else None,
        platform_isolation=platform_cfg.isolation if platform_cfg is not None else None,
        visual_assertion_policy_resolver=visual_assertion_policy_resolver,
        cancel_check=cancel_check,
        event_callback=_emit_progress if event_sink is not None else None,
    )
    _emit_progress({"phase": "finalizing", "run_id": core_result.run_id, "status": core_result.status, "message": "Finalizing Quick Test replay result..."})
    warnings = list(core_result.warnings)
    suggestion_path, candidate_case_path = None, None
    if request.suggest and core_result.status != "cancelled":
        suggestion_path, candidate_case_path = suggest_case(
            case_path=case_path,
            case=case,
            run_dir=core_result.run_dir,
            report_path=core_result.artifact.path,
            settings=settings,
            status=core_result.status,
            summary=core_result.summary,
            warnings=warnings,
        )
    replay_diagnosis = build_quick_test_run_diagnosis(
        status=core_result.status,
        summary=core_result.summary,
        execution_result_path=core_result.execution_result_path,
        evidence_manifest_path=core_result.evidence_manifest_path,
        repro_case_path=case_path,
        report_path=core_result.report_html_path,
        warnings=core_result.warnings,
        secrets=collect_strict_secret_values(settings),
    )
    return QuickTestReplayResult(
        run_id=core_result.run_id,
        platform=platform,
        case_id=case.id,
        case_path=case_path,
        status=core_result.status,
        summary=core_result.summary,
        duration_ms=core_result.duration_ms,
        report_path=core_result.report_html_path,
        execution_result_path=core_result.execution_result_path,
        evidence_manifest_path=core_result.evidence_manifest_path,
        suggestion_path=suggestion_path,
        candidate_case_path=candidate_case_path,
        resolved_target=resolved_target,
        diagnosis=replay_diagnosis,
        warnings=warnings,
    )


@dataclass(frozen=True)
class _DiscoveredSuiteCase:
    case_path: Path
    relative_path: str
    case_id: str
    case_name: str
    platform: Literal["android", "web", "windows", "macos", "ios"]
    tags: tuple[str, ...]


def _atomic_write_text(destination: Path, content: str) -> Path:
    resolved = destination.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=resolved.parent, prefix=f".{resolved.name}.", delete=False) as handle:
            tmp_path = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp_path).replace(resolved)
    finally:
        if tmp_path is not None and Path(tmp_path).exists():
            Path(tmp_path).unlink()
    return resolved


def _scan_directory_for_cases(root_dir: Path) -> list[Path]:
    resolved_root = root_dir.resolve()
    discovered: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        safe_dirnames: list[str] = []
        for dirname in sorted(dirnames):
            child_dir = current / dirname
            if dirname == "hooks" and current.name == "fsq-tests":
                continue
            if child_dir.is_symlink():
                target = child_dir.resolve()
                if not target.is_relative_to(resolved_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CASE_INVALID,
                        category=ApplicationErrorCategory.REQUEST_VALIDATION,
                        message=f"Symlink escapes Case directory root: {child_dir}",
                        action="Remove symlinks pointing outside the target directory.",
                    )
                continue
            safe_dirnames.append(dirname)
        dirnames[:] = safe_dirnames
        for filename in sorted(filenames):
            candidate = current / filename
            if not is_fsq_case_file(candidate):
                continue
            if candidate.is_symlink():
                target = candidate.resolve()
                if not target.is_relative_to(resolved_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CASE_INVALID,
                        category=ApplicationErrorCategory.REQUEST_VALIDATION,
                        message=f"Symlink escapes Case directory root: {candidate}",
                        action="Remove symlinks pointing outside the target directory.",
                    )
            resolved_file = candidate.resolve()
            if not resolved_file.is_relative_to(resolved_root):
                raise ApplicationError(
                    code=ApplicationErrorCode.CASE_INVALID,
                    category=ApplicationErrorCategory.REQUEST_VALIDATION,
                    message=f"Case file escapes directory root: {candidate}",
                    action="Keep Case files contained within the target directory.",
                )
            discovered.append((resolved_file.relative_to(resolved_root).as_posix(), resolved_file))
    discovered.sort(key=lambda item: item[0])
    return [item[1] for item in discovered]


def _relative_sort_key(case_path: Path, current_directory: Path) -> str:
    try:
        return case_path.relative_to(current_directory).as_posix()
    except ValueError:
        return case_path.as_posix()


def _matches_filter(item: _DiscoveredSuiteCase, pattern: str) -> bool:
    needle = pattern.casefold()
    has_glob = any(ch in needle for ch in ("*", "?", "["))
    haystacks = (item.case_name.casefold(), item.case_id.casefold(), item.relative_path.casefold())
    if has_glob:
        return any(fnmatch.fnmatchcase(hay, needle) for hay in haystacks)
    return any(needle in hay for hay in haystacks)


def discover_quick_test_suite_cases(
    *,
    case_paths: Sequence[Path],
    current_directory: Path,
    platform: Literal["android", "web", "windows", "macos", "ios"] | None = None,
    tags: Sequence[str] = (),
    filter_pattern: str | None = None,
) -> tuple[Literal["android", "web", "windows", "macos", "ios"], list[_DiscoveredSuiteCase]]:
    resolved_cwd = current_directory.expanduser().resolve()
    raw_files: list[Path] = []
    for entry in case_paths:
        candidate = entry if entry.is_absolute() else (resolved_cwd / entry)
        if not candidate.exists():
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Case path not found: {entry}",
                action="Provide existing *.fsq.yaml Case file or directory paths.",
            )
        if candidate.is_dir():
            raw_files.extend(_scan_directory_for_cases(candidate))
        elif candidate.is_file():
            if not is_fsq_case_file(candidate):
                raise ApplicationError(
                    code=ApplicationErrorCode.CASE_INVALID,
                    category=ApplicationErrorCategory.REQUEST_VALIDATION,
                    message=f"Unsupported Case filename: {entry}",
                    action="Provide *.fsq.yaml Case files or directories containing them.",
                )
            raw_files.append(candidate.resolve())
        else:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Case path is not a regular file or directory: {entry}",
                action="Provide existing *.fsq.yaml Case file or directory paths.",
            )

    seen: set[Path] = set()
    unique_files: list[Path] = []
    for resolved_file in raw_files:
        if resolved_file not in seen:
            seen.add(resolved_file)
            unique_files.append(resolved_file)
    unique_files.sort(key=lambda p: _relative_sort_key(p, resolved_cwd))

    if not unique_files:
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_NO_CASES_MATCHED,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="No *.fsq.yaml Case files found in the specified paths.",
            action="Check the supplied paths or add at least one *.fsq.yaml Case.",
        )

    loader = FsqCaseLoader()
    discovered: list[_DiscoveredSuiteCase] = []
    for file_path in unique_files:
        try:
            parsed = loader.load_case(file_path)
        except ConfigurationError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Invalid Case '{file_path.name}': {exc}",
                action="Run 'fsq case format <path> --check' to inspect static Case errors.",
                details={"case_path": str(file_path)},
            ) from exc
        case_platform = parsed.config.platform
        if case_platform not in {"android", "web", "windows", "macos", "ios"}:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Unsupported platform '{case_platform}' in Case '{file_path.name}'.",
                action="Use one of android, web, windows, macos, ios.",
                details={"case_path": str(file_path), "platform": case_platform},
            )
        raw_tags = parsed.config.tags or []
        discovered.append(
            _DiscoveredSuiteCase(
                case_path=file_path,
                relative_path=_relative_sort_key(file_path, resolved_cwd),
                case_id=parsed.id,
                case_name=parsed.config.name or parsed.id,
                platform=case_platform,
                tags=tuple(str(tag) for tag in raw_tags if isinstance(tag, str)),
            )
        )

    found_platforms = sorted({item.platform for item in discovered})
    if platform is None and len(found_platforms) > 1:
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_PLATFORM_REQUIRED,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"Discovered Cases span multiple platforms ({', '.join(found_platforms)}); --platform is required.",
            action=f"Re-run with --platform <{'|'.join(found_platforms)}> or pass a single-platform subdirectory.",
            details={"platforms": found_platforms},
        )

    filtered = list(discovered)
    if platform is not None:
        filtered = [item for item in filtered if item.platform == platform]
    if tags:
        tag_set = {tag.casefold() for tag in tags}
        filtered = [item for item in filtered if any(t.casefold() in tag_set for t in item.tags)]
    if filter_pattern is not None:
        filtered = [item for item in filtered if _matches_filter(item, filter_pattern)]

    if not filtered:
        raise ApplicationError(
            code=ApplicationErrorCode.QUICK_TEST_NO_CASES_MATCHED,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="No Cases matched the supplied --platform / --tag / --filter criteria.",
            action="Adjust or remove filters and verify target Cases exist.",
            details={
                "discovered_total": len(discovered),
                "platform": platform,
                "tags": list(tags),
                "filter": filter_pattern,
            },
        )

    effective_platform = platform if platform is not None else filtered[0].platform
    return effective_platform, filtered


def render_suite_junit_xml(result: QuickTestSuiteReplayResult) -> str:
    testsuite = ET.Element(
        "testsuite",
        {
            "name": f"fsq-quick-test-{result.platform}",
            "tests": str(result.total),
            "failures": str(result.failed + result.inconclusive),
            "errors": str(result.error),
            "skipped": str(result.skipped),
            "time": f"{result.duration_ms / 1000.0:.3f}",
        },
    )
    for case in result.cases:
        case_time = f"{(case.duration_ms or 0) / 1000.0:.3f}"
        testcase = ET.SubElement(
            testsuite,
            "testcase",
            {
                "classname": f"fsq.{case.platform}",
                "name": case.case_id,
                "time": case_time,
            },
        )
        diag_summary = case.diagnosis.summary if case.diagnosis is not None else case.summary
        if case.status == "skipped":
            skipped_el = ET.SubElement(testcase, "skipped", {"message": case.summary})
            skipped_el.text = case.summary
        elif case.status in {"failed", "inconclusive"}:
            failure_type = case.diagnosis.failure_category if case.diagnosis is not None else case.status
            failure_el = ET.SubElement(testcase, "failure", {"type": failure_type, "message": diag_summary})
            details_lines = [diag_summary]
            if case.report_path is not None:
                details_lines.append(f"Report: {case.report_path}")
            failure_el.text = "\n".join(details_lines)
        elif case.status in {"error", "cancelled"}:
            error_type = case.diagnosis.failure_category if case.diagnosis is not None else case.status
            error_el = ET.SubElement(testcase, "error", {"type": error_type, "message": diag_summary})
            error_el.text = diag_summary
    ET.indent(testsuite, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(testsuite, encoding="unicode") + "\n"


def render_suite_markdown_summary(result: QuickTestSuiteReplayResult) -> str:
    duration_sec = result.duration_ms / 1000.0
    lines = [
        f"## FSQ Quick Test Replay Summary (`{result.platform}`)",
        "",
        f"- **Suite ID**: `{result.suite_id}`",
        f"- **Status**: `{result.status}`",
        f"- **Total**: {result.total} | **Passed**: {result.passed} | **Failed**: {result.failed} | **Inconclusive**: {result.inconclusive} | **Error**: {result.error} | **Skipped**: {result.skipped}",
        f"- **Duration**: {duration_sec:.2f}s",
        "",
        "| Case | Status | Duration | Summary |",
        "| --- | --- | --- | --- |",
    ]
    for case in result.cases:
        case_sec = f"{(case.duration_ms or 0) / 1000.0:.2f}s" if case.duration_ms is not None else "-"
        raw_summary = case.diagnosis.summary if case.diagnosis is not None else case.summary
        safe_summary = raw_summary.replace("|", "\\|").replace("\n", " ").strip()
        lines.append(f"| `{case.case_id}` | `{case.status}` | {case_sec} | {safe_summary} |")
    lines.append("")
    return "\n".join(lines)


def _aggregate_suite_status(cases: Sequence[QuickTestReplayResult], *, cancelled: bool) -> Literal["success", "failed", "inconclusive", "cancelled", "error"]:
    if cancelled or any(item.status == "cancelled" for item in cases):
        return "cancelled"
    if any(item.status == "error" for item in cases):
        return "error"
    if any(item.status == "failed" for item in cases):
        return "failed"
    if any(item.status == "inconclusive" for item in cases):
        return "inconclusive"
    return "success"


def _suite_error_result(item: _DiscoveredSuiteCase, error: ApplicationError, run_store: Path) -> QuickTestReplayResult:
    run_id = None
    duration_ms = None
    report_path = execution_result_path = evidence_manifest_path = None
    allocated_id = error.details.get("run_id")
    if isinstance(allocated_id, str) and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,255}", allocated_id, re.IGNORECASE | re.ASCII) and error.details.get("platform") == item.platform:
        run_dir = run_store / "runs" / item.platform / allocated_id
        try:
            if not run_dir.is_symlink() and run_dir.resolve() == run_dir and run_dir.is_dir():
                # Post-allocation errors retain identity even if persistence failed partway through.
                run_id = allocated_id
                if _contained_existing(run_dir, "run.json") is not None:
                    metadata = load_run_metadata(run_dir)
                    if (metadata.run_id, metadata.platform, metadata.mode, metadata.source.case_id) == (allocated_id, item.platform, "strict", item.case_id):
                        index = metadata.artifacts
                        report_names = (index.html_report, "report.html", index.report_markdown, index.report)
                        report_path = next(
                            (path for name in report_names if name and name != metadata.execution_result and (path := _contained_existing(run_dir, name)) is not None),
                            None,
                        )
                        evidence_manifest_path = _contained_existing(run_dir, index.evidence_manifest or "evidence-manifest.json")
                        duration_ms = metadata.duration_ms
                        candidate = _contained_existing(run_dir, "execution-result.json")
                        if candidate is not None:
                            frozen = RunLifecycleService.load_result(run_dir)
                            if (frozen.run_id, frozen.platform, frozen.mode) == (allocated_id, item.platform, "strict"):
                                execution_result_path = candidate
                                duration_ms = frozen.duration_ms if frozen.duration_ms is not None else duration_ms
                    else:
                        run_id = None
        except (OSError, ValueError, RuntimeError):
            # Artifact discovery must never replace a Case's original error.
            pass
    diagnosis = build_quick_test_error_diagnosis(error).model_copy(update={"repro_case_path": str(item.case_path), "report_path": str(report_path) if report_path is not None else None})
    return QuickTestReplayResult(
        run_id=run_id,
        platform=item.platform,
        case_id=item.case_id,
        case_path=item.case_path,
        status="error",
        summary=error.message,
        duration_ms=duration_ms if run_id is not None else 0,
        report_path=report_path,
        execution_result_path=execution_result_path,
        evidence_manifest_path=evidence_manifest_path,
        diagnosis=diagnosis,
    )


def replay_quick_test_suite(
    request: QuickTestSuiteReplayRequest,
    *,
    event_sink: Callable[[dict[str, object]], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    visual_assertion_policy_resolver: Callable[[HarnessContext, int], AndroidVisualAssertionPolicy | None] | None = None,
) -> QuickTestSuiteReplayResult:
    """Discover, filter, and serially replay one or more FSQ Cases under the unified Suite contract."""
    started = time.monotonic()
    current_directory = request.current_directory.expanduser().resolve()
    if request.suggest:
        paths = request.case_paths
        if len(paths) != 1 or (current_directory / paths[0]).is_dir():
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message="--suggest requires exactly one explicit Case file.",
            )
    effective_platform, matched = discover_quick_test_suite_cases(
        case_paths=request.case_paths,
        current_directory=current_directory,
        platform=request.platform,
        tags=request.tags,
        filter_pattern=request.filter_pattern,
    )

    if effective_platform == "web" and request.app is not None:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="--app is not supported for Web replay.",
            action="Use --url and/or --device <browser-channel> for Web Cases.",
        )
    if effective_platform != "web" and request.url is not None:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"--url is supported only for Web replay, not {effective_platform}.",
            action="Remove --url or select a Web Case.",
        )
    _validate_windows_target_options(
        platform=effective_platform,
        launch_args=request.launch_args,
        window_title_re=request.window_title_re,
        external_popups=request.external_popups,
    )

    run_store = _run_store_root(request.user_config_root) / ".fsq"
    suites_root = run_store / "suites"
    source_paths = {item.case_path for item in matched}
    exports: list[Path | None] = []
    for path in (request.junit_xml_path, request.markdown_summary_path):
        if path is None:
            exports.append(None)
            continue
        try:
            destination = (current_directory / path.expanduser()).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message="A suite export destination could not be resolved.",
            ) from exc
        if destination in exports or destination in source_paths or is_fsq_case_file(destination) or destination.is_relative_to(run_store):
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message="Suite exports must use separate destinations outside Case files and persisted Run data.",
            )
        exports.append(destination)
    junit_target, md_target = exports
    suite_id = f"suite-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    total = len(matched)

    def _emit_suite_event(payload: dict[str, object]) -> None:
        if event_sink is None:
            return
        event_sink(payload)

    _emit_suite_event(
        {
            "phase": "suite_preparing",
            "suite_id": suite_id,
            "platform": effective_platform,
            "total": total,
            "message": f"Starting Quick Test replay suite ({total} case{'s' if total != 1 else ''}) on {effective_platform}...",
        }
    )

    results: list[QuickTestReplayResult] = []
    warnings: list[str] = []
    stop_reason: str | None = None
    cancelled = False

    for index, item in enumerate(matched, start=1):
        if cancel_check is not None and cancel_check():
            cancelled = True
            stop_reason = "Skipped because batch replay was cancelled."
        if stop_reason is not None:
            results.append(
                QuickTestReplayResult(
                    run_id=None,
                    platform=item.platform,
                    case_id=item.case_id,
                    case_path=item.case_path,
                    status="skipped",
                    summary=stop_reason,
                    duration_ms=0,
                )
            )
            _emit_suite_event(
                {
                    "phase": "suite_case_completed",
                    "suite_id": suite_id,
                    "case_index": index,
                    "total": total,
                    "case_id": item.case_id,
                    "case_path": str(item.case_path),
                    "status": "skipped",
                    "message": f"[{index}/{total}] Skipped {item.case_id}",
                }
            )
            continue

        _emit_suite_event(
            {
                "phase": "suite_case_started",
                "suite_id": suite_id,
                "case_index": index,
                "total": total,
                "case_id": item.case_id,
                "case_path": str(item.case_path),
                "message": f"[{index}/{total}] Replaying {item.case_id}...",
            }
        )

        def _case_event_sink(raw_event: dict[str, object], _idx: int = index, _cid: str = item.case_id) -> None:
            forwarded = dict(raw_event)
            forwarded.setdefault("suite_id", suite_id)
            forwarded.setdefault("case_index", _idx)
            forwarded.setdefault("total", total)
            forwarded.setdefault("case_id", _cid)
            _emit_suite_event(forwarded)

        single_request = QuickTestReplayRequest(
            case_path=item.case_path,
            current_directory=current_directory,
            app=request.app,
            device=request.device,
            url=request.url,
            launch_args=list(request.launch_args),
            window_title_re=request.window_title_re,
            external_popups=request.external_popups,
            secret_env=list(request.secret_env),
            user_config_root=request.user_config_root,
            suggest=request.suggest,
            allow_shell_hooks=request.allow_shell_hooks,
        )
        try:
            case_result = replay_quick_test(
                single_request,
                event_sink=_case_event_sink if event_sink is not None else None,
                cancel_check=cancel_check,
                visual_assertion_policy_resolver=visual_assertion_policy_resolver,
            )
        except ApplicationError as exc:
            case_result = _suite_error_result(item, exc, run_store)
            if (
                total == 1
                and case_result.run_id is None
                and exc.category in {ApplicationErrorCategory.REQUEST_VALIDATION, ApplicationErrorCategory.CONFIGURATION, ApplicationErrorCategory.UNAVAILABLE}
            ):
                raise
        results.append(case_result)
        warnings.extend(f"{case_result.case_id}: {w}" for w in case_result.warnings)
        _emit_suite_event(
            {
                "phase": "suite_case_completed",
                "suite_id": suite_id,
                "case_index": index,
                "total": total,
                "case_id": case_result.case_id,
                "case_path": str(case_result.case_path),
                "run_id": case_result.run_id,
                "status": case_result.status,
                "duration_ms": case_result.duration_ms,
                "message": f"[{index}/{total}] {case_result.case_id}: {case_result.status}",
            }
        )
        if case_result.status == "cancelled" or (cancel_check is not None and cancel_check()):
            cancelled = True
            stop_reason = "Skipped because batch replay was cancelled."
        elif request.fail_fast and case_result.status != "success":
            stop_reason = f"Skipped due to --fail-fast after '{case_result.case_id}' ended with status '{case_result.status}'."
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    passed = sum(1 for c in results if c.status == "success")
    failed = sum(1 for c in results if c.status == "failed")
    inconclusive = sum(1 for c in results if c.status == "inconclusive")
    error_count = sum(1 for c in results if c.status == "error")
    skipped = sum(1 for c in results if c.status == "skipped")
    suite_status = _aggregate_suite_status(results, cancelled=cancelled)

    suites_dir = suites_root / suite_id
    suite_result_path = suites_dir / "suite-result.json"
    junit_written: Path | None = None
    markdown_written: Path | None = None

    preliminary = QuickTestSuiteReplayResult(
        suite_id=suite_id,
        platform=effective_platform,
        status=suite_status,
        total=total,
        passed=passed,
        failed=failed,
        inconclusive=inconclusive,
        error=error_count,
        skipped=skipped,
        duration_ms=duration_ms,
        suite_result_path=suite_result_path,
        junit_xml_path=None,
        markdown_summary_path=None,
        cases=results,
        warnings=warnings,
    )

    if junit_target is not None:
        try:
            junit_written = _atomic_write_text(junit_target, render_suite_junit_xml(preliminary))
        except OSError:
            warnings.append("quick_test.junit_export_failed: completed Case results are preserved.")
    if md_target is not None:
        try:
            markdown_written = _atomic_write_text(md_target, render_suite_markdown_summary(preliminary))
        except OSError:
            warnings.append("quick_test.markdown_export_failed: completed Case results are preserved.")

    final_result = preliminary.model_copy(
        update={
            "warnings": warnings,
            "junit_xml_path": junit_written,
            "markdown_summary_path": markdown_written,
        }
    )
    try:
        _atomic_write_text(suite_result_path, json.dumps(final_result.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n")
    except OSError:
        warnings.append("quick_test.suite_persistence_failed: individual Runs are preserved.")
        final_result = final_result.model_copy(update={"suite_result_path": None, "warnings": warnings})

    _emit_suite_event(
        {
            "phase": "suite_finalizing",
            "suite_id": suite_id,
            "status": suite_status,
            "total": total,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "duration_ms": duration_ms,
            "message": f"Suite {suite_id} finished: {suite_status} ({passed}/{total} passed).",
        }
    )
    return final_result
