# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fsq_agent.agent import check_dynamic_agent_readiness
from fsq_agent.ai_services import check_case_suggestion_readiness
from fsq_agent.application.contracts import (
    SANDBOX_BACKEND_PLATFORMS,
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    DoctorChecks,
    DoctorCommands,
    DoctorPlatformResult,
    DoctorPrerequisite,
    DoctorRequest,
    DoctorResult,
    DoctorStatusDetail,
    PlatformDiagnosticContext,
    SandboxBackend,
)
from fsq_agent.config import load_platform_settings, validate_strict_core_settings
from fsq_agent.core import CapabilityDefinitionFactory, CapabilityRegistry, CommonPlatformTools
from fsq_agent.environments import PlatformRuntimeService
from fsq_agent.providers import check_provider_readiness

_PLATFORMS = ("android", "web", "windows", "macos", "ios")
_CHECK_ORDER = ("configuration", "runtime", "target_configuration", "target_availability", "strict_core", "provider", "suggestion_analyzer", "dynamic_agent")
_COMMAND_DEPENDENCIES = {
    "case_test": ("configuration", "runtime", "target_configuration", "target_availability", "strict_core"),
    "case_test_suggest": ("configuration", "runtime", "target_configuration", "target_availability", "strict_core", "provider", "suggestion_analyzer"),
    "case_create": ("configuration", "runtime", "target_configuration", "target_availability", "strict_core", "provider", "dynamic_agent"),
}


def _default_host_platforms() -> tuple[str, ...]:
    if sys.platform == "win32":
        applicable = {"android", "web", "windows"}
    elif sys.platform == "darwin":
        applicable = {"android", "web", "macos", "ios"}
    else:
        applicable = {"android", "web"}
    return tuple(platform for platform in _PLATFORMS if platform in applicable)


def _diagnose_host_platform(
    platform: str,
    *,
    user_config_root: Path | None = None,
    sandbox: SandboxBackend | None = None,
) -> DoctorPlatformResult:
    context = PlatformDiagnosticContext(
        platform=platform,  # type: ignore[arg-type]
        application_pending=True,
        require_explicit_selection=True,
        sandbox=sandbox,
    )
    try:
        settings = load_platform_settings(platform, user_config_root=user_config_root, initialize_missing=False)
    except Exception:  # noqa: BLE001 - diagnostic isolation returns a safe check result.
        settings = None
    return diagnose_platform_settings(settings, context=context, sandbox=sandbox)


def diagnose_host(request: DoctorRequest) -> DoctorResult:
    """Report host and Provider health without selecting a project target."""
    if request.sandbox is not None and request.platform is not None:
        owning_platform = SANDBOX_BACKEND_PLATFORMS[request.sandbox]
        if request.platform != owning_platform:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"--sandbox {request.sandbox} is supported only with --platform {owning_platform}.",
                action=f"Use --platform {owning_platform} with --sandbox {request.sandbox}, or omit --sandbox.",
                details={"platform": request.platform, "sandbox": request.sandbox},
            )
    if request.platform is not None:
        target_platforms: tuple[str, ...] = (request.platform,)
    elif request.sandbox is not None:
        target_platforms = (SANDBOX_BACKEND_PLATFORMS[request.sandbox],)
    else:
        target_platforms = _default_host_platforms()

    platforms = tuple(
        _diagnose_host_platform(
            platform,
            user_config_root=request.user_config_root,
            sandbox=(request.sandbox if request.sandbox is not None and SANDBOX_BACKEND_PLATFORMS[request.sandbox] == platform else None),
        )
        for platform in _PLATFORMS
        if platform in target_platforms
    )
    result_status = _summary_status([command.status for item in platforms for command in (item.commands.case_test, item.commands.case_test_suggest, item.commands.case_create)])
    actions = tuple(dict.fromkeys(detail.action for item in platforms for detail in _details(item) if detail.action))
    warnings = _detect_fsq_path_shadowing_warnings()
    return DoctorResult(
        status=result_status,
        platforms=platforms,
        actions=actions,
        warnings=warnings,
    )


def diagnose_platform_settings(
    settings,
    *,
    context: PlatformDiagnosticContext | None = None,
    provider_checks: bool = True,
    sandbox: SandboxBackend | None = None,
) -> DoctorPlatformResult:
    if settings is None:
        if context is None:
            raise ValueError("A platform diagnostic context is required when settings are unavailable.")
        unavailable = DoctorStatusDetail(
            status="error", code="doctor.configuration_invalid", message="Platform configuration could not be loaded.", action="Check the saved Provider and platform installation."
        )
        checks = DoctorChecks(configuration=unavailable, **{name: _blocked("configuration") for name in _CHECK_ORDER[1:]})
        return DoctorPlatformResult(
            platform=context.platform,
            target_id=context.target_id,
            status="unavailable",
            checks=checks,
            commands=_commands(checks),
            identification=_pending("application") if context.application_pending else None,
            preparation=unavailable,
            checked_at=datetime.now(UTC).isoformat(),
        )
    platform = settings.harness.platform
    if context is not None and platform != context.platform:
        raise ValueError("Diagnostic context does not match the selected platform.")
    effective_sandbox = sandbox if sandbox is not None else (context.sandbox if context is not None else None)
    environment = PlatformRuntimeService()
    prerequisite_facts = _safe_prerequisites(environment, settings, context, sandbox=effective_sandbox) if effective_sandbox is not None else _safe_prerequisites(environment, settings, context)
    prerequisites = tuple(DoctorPrerequisite.model_validate(item.model_dump(exclude={"target_id"})) for item in prerequisite_facts)
    runtime_check = _safe_check("runtime", lambda: _runtime(environment, platform))
    configuration = _ready("Platform configuration is ready.")
    target_pending = context is not None and context.application_pending and (platform != "web" or settings.harness.web.browser_executable_path is None)
    if target_pending:
        target_configuration = _pending("application")
        failed = next(
            (item for item in prerequisite_facts if item.status in {"unavailable", "error"} or (item.status == "not_applicable" and item.code == "windows.dependency_unavailable")),
            None,
        )
        target_availability = (
            DoctorStatusDetail(
                status="unavailable" if failed.status == "not_applicable" else failed.status,
                code=failed.code,
                message=failed.message,
                action=failed.action,
            )
            if failed
            else _pending("application")
        )
    else:
        target_configuration = _configuration_check("target_configuration", lambda: environment.check_target_configuration(settings))
        if effective_sandbox is not None and platform == SANDBOX_BACKEND_PLATFORMS[effective_sandbox]:
            target_availability = _safe_check("target_availability", lambda: environment.check_target_availability(settings, prerequisite_facts, sandbox=effective_sandbox))
        else:
            target_availability = _safe_check("target_availability", lambda: environment.check_target_availability(settings, prerequisite_facts))
    foundation = (runtime_check, target_configuration, target_availability)
    strict_core = _dependent_check("strict_core", (configuration, *foundation), lambda: _strict(settings))
    if provider_checks:
        provider = _safe_check("provider", lambda: _provider_readiness(settings))
        suggestion = _safe_check("suggestion_analyzer", lambda: check_case_suggestion_readiness(settings))
        dynamic = _dependent_check("dynamic_agent", (*foundation, strict_core, provider), lambda: check_dynamic_agent_readiness(settings))
    else:
        provider = DoctorStatusDetail(status="not_applicable", code="doctor.provider_not_requested", message="Provider readiness is not requested for Strict startup.")
        suggestion = provider
        dynamic = provider
    checks = DoctorChecks(
        configuration=configuration,
        runtime=runtime_check,
        target_configuration=target_configuration,
        target_availability=target_availability,
        strict_core=strict_core,
        provider=provider,
        suggestion_analyzer=suggestion,
        dynamic_agent=dynamic,
    )
    commands = _commands(checks)
    return DoctorPlatformResult(
        platform=platform,
        target_id=(
            getattr(getattr(settings.harness, "android", None), "serial", None)
            if platform == "android"
            else getattr(getattr(settings.harness, "ios", None), "udid", None)
            if platform == "ios"
            else None
        )
        or (next((item.target_id for item in prerequisite_facts if item.identifier == "device_selection"), None) if platform in {"android", "ios"} else None),
        status=_summary_status([commands.case_test.status, commands.case_test_suggest.status, commands.case_create.status]),
        prerequisites=prerequisites,
        checks=checks,
        commands=commands,
        identification=_pending("application") if context is not None and context.application_pending else None,
        preparation=_preparation(checks, prerequisites) if context is not None else None,
        checked_at=datetime.now(UTC).isoformat() if context is not None else None,
    )


def _runtime(environment: PlatformRuntimeService, platform: str) -> tuple[bool, str, str]:
    result = environment.check(platform)
    return result.ready, result.message, result.action or ""


def _safe_prerequisites(
    environment: PlatformRuntimeService,
    settings,
    context: PlatformDiagnosticContext | None = None,
    *,
    sandbox: SandboxBackend | None = None,
):
    try:
        kwargs: dict[str, object] = {}
        if context is not None and (context.application_pending or context.require_explicit_selection):
            kwargs["application_pending"] = context.application_pending
            kwargs["require_explicit_selection"] = context.require_explicit_selection
        if sandbox is not None:
            kwargs["sandbox"] = sandbox
        return environment.check_prerequisites(settings, **kwargs)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - diagnostic isolation returns one safe prerequisite fact.
        from fsq_agent.models import PlatformPrerequisiteCheck

        return (
            PlatformPrerequisiteCheck(
                identifier="prerequisite_diagnostics",
                status="error",
                message="Platform prerequisite diagnostics could not be completed safely.",
                action="Inspect the platform prerequisite installation manually.",
            ),
        )


def _strict(settings) -> tuple[bool, str, str]:
    validate_strict_core_settings(settings)
    definitions = [
        *CommonPlatformTools.capability_definitions(),
        *CapabilityDefinitionFactory().platform_definitions(platform=settings.harness.platform),
    ]
    CapabilityRegistry.from_definitions(definitions)
    return True, "Strict Core prerequisites are ready.", ""


def _safe_check(name: str, operation: Callable[[], tuple[bool, str, str]]) -> DoctorStatusDetail:
    try:
        ready, message, action = operation()
    except Exception:  # noqa: BLE001 - diagnostic isolation returns a safe check result.
        return DoctorStatusDetail(
            status="error",
            code=f"doctor.{name}_check_failed",
            message=f"The {name.replace('_', ' ')} check could not be completed safely.",
            action=f"Inspect detailed {name.replace('_', ' ')} diagnostics.",
        )
    if ready:
        return _ready(message)
    return DoctorStatusDetail(status="unavailable", code=f"doctor.{name}_unavailable", message=message, action=action or None)


def _provider_readiness(settings) -> tuple[bool, str, str]:
    readiness = check_provider_readiness(settings)
    return readiness.ready, readiness.message, readiness.action


def _configuration_check(name: str, operation: Callable[[], tuple[bool, str, str]]) -> DoctorStatusDetail:
    detail = _safe_check(name, operation)
    if detail.status != "unavailable":
        return detail
    return DoctorStatusDetail(status="error", code=f"doctor.{name}_invalid", message=detail.message, action=detail.action)


def _dependent_check(name: str, dependencies: tuple[DoctorStatusDetail, ...], operation: Callable[[], tuple[bool, str, str]]) -> DoctorStatusDetail:
    failed = _first_unready(dependencies)
    if failed is not None:
        return DoctorStatusDetail(status="pending" if failed.status == "pending" else "unavailable", code=failed.code, message=failed.message, action=failed.action)
    return _safe_check(name, operation)


def _commands(checks: DoctorChecks) -> DoctorCommands:
    values = checks.model_dump()
    results = {}
    for command, dependencies in _COMMAND_DEPENDENCIES.items():
        failed = _first_unready(tuple(DoctorStatusDetail.model_validate(values[name]) for name in dependencies))
        results[command] = (
            _ready("Command prerequisites are ready.")
            if failed is None
            else DoctorStatusDetail(status="pending" if failed.status == "pending" else "unavailable", code=failed.code, message=failed.message, action=failed.action)
        )
    return DoctorCommands.model_validate(results)


def _summary_status(statuses: list[str]) -> str:
    ready = statuses.count("ready")
    if ready == len(statuses):
        return "ready"
    if all(status in {"ready", "pending"} for status in statuses):
        return "partial" if ready else "pending"
    return "partial" if ready else "unavailable"


def _ready(message: str) -> DoctorStatusDetail:
    return DoctorStatusDetail(status="ready", message=message)


def _pending(dependency: str) -> DoctorStatusDetail:
    return DoctorStatusDetail(
        status="pending",
        code=f"doctor.{dependency}_pending",
        message="Application identification is pending." if dependency == "application" else "Workspace preparation awaits application identification.",
    )


def _first_unready(details: tuple[DoctorStatusDetail, ...]) -> DoctorStatusDetail | None:
    if any(item.status == "pending" for item in details):
        failed = next((item for item in details if item.status in {"unavailable", "error"}), None)
        return failed or next((item for item in details if item.status == "pending"), None)
    return next((item for item in details if item.status != "ready"), None)


def _preparation(checks: DoctorChecks, prerequisites: tuple[DoctorPrerequisite, ...]) -> DoctorStatusDetail:
    # Identification may run while its own downstream dependencies are pending.
    # Unrelated failures retain their original facts; suggestion-only readiness
    # is not an Explore dependency, just as in the configured command graph.
    details = [*(getattr(checks, name) for name in _COMMAND_DEPENDENCIES["case_create"]), *prerequisites]
    failed = next(
        (item for item in details if item.status in {"unavailable", "error"} or (item.status == "not_applicable" and item.code == "windows.dependency_unavailable")),
        None,
    )
    if failed is not None:
        return DoctorStatusDetail(status="unavailable", code=failed.code, message=failed.message, action=failed.action)
    return _ready("Prerequisites for application identification and preparation are ready.")


def _blocked(dependency: str) -> DoctorStatusDetail:
    return DoctorStatusDetail(status="error", code="doctor.dependency_unavailable", message=f"Check blocked by {dependency}.")


def _details(platform: DoctorPlatformResult):
    return [
        *platform.prerequisites,
        *(getattr(platform.checks, name) for name in _CHECK_ORDER),
        *(getattr(platform.commands, name) for name in _COMMAND_DEPENDENCIES),
    ]


def _windows_pathext_entries(pathext: str | None) -> tuple[str, ...]:
    raw = pathext if pathext is not None else ".COM;.EXE;.BAT;.CMD"
    entries: list[str] = []
    seen: set[str] = set()
    for item in raw.split(";"):
        cleaned = item.strip()
        if not cleaned:
            continue
        if not cleaned.startswith("."):
            cleaned = f".{cleaned}"
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            entries.append(cleaned)
    return tuple(entries) or (".COM", ".EXE", ".BAT", ".CMD")


def _same_executable(first: Path, second: Path, *, is_windows: bool) -> bool:
    try:
        if first.samefile(second):
            return True
    except OSError:
        pass
    try:
        first_real = os.path.realpath(first)
        second_real = os.path.realpath(second)
    except OSError:
        first_real = str(first)
        second_real = str(second)
    if is_windows:
        return os.path.normcase(first_real) == os.path.normcase(second_real)
    return first_real == second_real


def _is_windows_host() -> bool:
    return os.name == "nt"


def _find_fsq_executables_on_path(
    *,
    path_env: str | None = None,
    pathext_env: str | None = None,
    is_windows: bool | None = None,
) -> tuple[Path, ...]:
    windows = _is_windows_host() if is_windows is None else is_windows
    raw_path = os.environ.get("PATH", "") if path_env is None else path_env
    if not raw_path:
        return ()
    pathsep = ";" if windows else ":"
    extensions = _windows_pathext_entries(os.environ.get("PATHEXT") if pathext_env is None else pathext_env) if windows else ()
    found: list[Path] = []
    for raw_dir in raw_path.split(pathsep):
        if windows:
            cleaned = raw_dir.strip().strip('"')
            if not cleaned:
                continue
            directory = Path(cleaned)
        else:
            directory = Path(raw_dir) if raw_dir else Path()
        try:
            if not directory.is_dir():
                continue
        except OSError:
            continue
        if windows:
            try:
                entries_by_name = {entry.name.casefold(): entry for entry in directory.iterdir()}
            except OSError:
                continue
            candidates = [entries_by_name[name] for ext in extensions if (name := f"fsq{ext}".casefold()) in entries_by_name]
        else:
            candidates = [directory / "fsq"]
        for candidate in candidates:
            try:
                if not candidate.is_file():
                    continue
                if not windows and not os.access(candidate, os.X_OK):
                    continue
            except OSError:
                continue
            try:
                display_path = candidate.resolve() if windows else candidate
            except OSError:
                display_path = candidate
            if any(_same_executable(display_path, existing, is_windows=windows) for existing in found):
                continue
            found.append(display_path)
    return tuple(found)


def _detect_fsq_path_shadowing_warnings(
    *,
    path_env: str | None = None,
    pathext_env: str | None = None,
    is_windows: bool | None = None,
) -> tuple[str, ...]:
    executables = _find_fsq_executables_on_path(path_env=path_env, pathext_env=pathext_env, is_windows=is_windows)
    if len(executables) <= 1:
        return ()
    active = str(executables[0])
    shadowed = ", ".join(str(item) for item in executables[1:])
    return (
        (
            f"Multiple 'fsq' executables found on PATH (shadowing detected): active={active}; shadowed={shadowed}. "
            "Keep a single installation (recommended: `uv tool install fsq-agent`) or remove shadowed copies from PATH."
        ),
    )


__all__ = ["diagnose_host", "diagnose_platform_settings"]
