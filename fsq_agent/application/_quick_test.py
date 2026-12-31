# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, get_args

from fsq_agent.ai_services import build_quick_test_intent_analyzer, validate_quick_test_web_url
from fsq_agent.application.contracts.quick_test import QuickTestCheck, QuickTestChoice, QuickTestContextRequest, QuickTestContextResult, QuickTestPrepareRequest, QuickTestPrepareResult
from fsq_agent.application.contracts.shared import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.application.doctor import PlatformDiagnosticContext, diagnose_platform_settings
from fsq_agent.case_dsl import FSQ_CASE_SUFFIX, format_inherited_lifecycle_comment
from fsq_agent.config import (
    ProjectConfig,
    Settings,
    load_ios_signing,
    load_platform_settings,
    load_project_config,
    load_windows_application_catalogue,
    merge_launch_args,
    populate_runtime_secrets_from_env,
    resolve_run_store_root,
    validate_runtime_settings,
)
from fsq_agent.environments import AndroidDeviceDiscovery, IOSDeviceDiscovery, PlatformRuntimeService
from fsq_agent.execution import merge_platform_case_lifecycle
from fsq_agent.models import (
    AndroidTarget,
    ConfigurationError,
    ExternalPopupSettings,
    IOSTarget,
    MacOSTarget,
    WebTarget,
    WindowsApplicationConfig,
    WindowsTarget,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from fsq_agent.models import ApplicationCandidate

_ERRORS = {
    "insufficient": ("The goal does not supply sufficient test intent.", "State an action and a checkable outcome."),
    "application_missing": ("The goal does not identify an application.", "Identify the intended application in the current goal."),
    "application_not_found": ("No matching application was found in supported local discovery.", "Use an installed application's exact identity or path in the goal."),
    "application_ambiguous": ("The goal matches multiple applications.", "Use the intended application's exact identity or path in a new goal."),
    "target_not_found": ("The explicitly specified application target was not found.", "Verify the --app preset ID, package/bundle ID, or executable path."),
    "case_naming_failed": ("Automatic Case naming could not be completed.", "Retry saving with an explicit --save <module>/<slug>."),
    "invalid_web_address": ("The goal contains an invalid or unresolved Web address.", "Use valid HTTP(S) addresses, or state a clear address-free search goal."),
    "discovery_failed": ("Application discovery could not be completed.", "Check the selected host/device and use a supported explicit application identity."),
    "inference_failed": ("Quick Test intent analysis could not be completed.", "Check Provider availability and submit a new request."),
    "prerequisites": ("Quick Test prerequisites are not ready.", "Check Provider, platform, and device or browser readiness."),
    "persistence_failed": ("The Quick Test Run store is unsafe or unavailable.", "Check local Run storage and permissions, then retry."),
}
_IOS_SIGNING_ACTION = "Configure xcode_org_id and xcode_signing_id in the local user configuration's ios-signing.yaml."
_IOS_SIGNING_FIELDS = ("xcode_org_id", "xcode_signing_id", "updated_wda_bundle_id")
_IOS_EXPLICIT_BUNDLE_ACTION = "Put the exact installed application's iOS bundle ID in the goal; this host cannot verify installation on the selected physical device."


def _safe_url_diagnostic(url: str) -> str | None:
    # Never echo userinfo/credentials or control characters in diagnostic details.
    if "@" in url or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return None
    return url[:256]


def _safe_candidate_diagnostics(candidates: Sequence[ApplicationCandidate], *, limit: int = 8) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for candidate in candidates[:limit]:
        entry: dict[str, str] = {"label": candidate.label}
        if candidate.candidate_id:
            entry["candidate_id"] = candidate.candidate_id
        if candidate.app_id:
            entry["app_id"] = candidate.app_id
        elif candidate.bundle_id:
            entry["bundle_id"] = candidate.bundle_id
        elif candidate.app_path is not None:
            entry["app_path"] = str(candidate.app_path)
        items.append(entry)
    return items


def _safe_choice_diagnostics(choices: Sequence[QuickTestChoice], *, limit: int = 8) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for choice in choices[:limit]:
        entry: dict[str, str] = {"id": choice.id, "label": choice.label}
        if choice.kind:
            entry["kind"] = choice.kind
        if choice.state:
            entry["state"] = choice.state
        items.append(entry)
    return items


def _error(
    kind: str,
    *,
    reason: str | None = None,
    stage: str | None = None,
    target_name: str | None = None,
    candidates: Sequence[ApplicationCandidate] | None = None,
    choice_candidates: Sequence[QuickTestChoice] | None = None,
    url: str | None = None,
    action: str | None = None,
) -> ApplicationError:
    message, default_action = _ERRORS[kind]
    details: dict[str, object] = {}
    if stage:
        details["stage"] = stage
    if target_name:
        details["target_name"] = target_name
    if reason:
        details["reason"] = reason
    if url:
        safe_url = _safe_url_diagnostic(url)
        if safe_url:
            details["url"] = safe_url
    if candidates:
        details["candidates"] = _safe_candidate_diagnostics(candidates)
    elif choice_candidates:
        details["candidates"] = _safe_choice_diagnostics(choice_candidates)
    return ApplicationError(
        code=ApplicationErrorCode(f"quick_test.{kind}"),
        category=ApplicationErrorCategory.UNAVAILABLE if kind == "persistence_failed" else ApplicationErrorCategory.REQUEST_VALIDATION,
        message=message,
        action=action or default_action,
        details=details or None,
    )


def get_quick_test_context(request: QuickTestContextRequest) -> QuickTestContextResult:
    try:
        settings = load_platform_settings(request.platform, user_config_root=request.user_config_root, initialize_missing=False)
    except Exception:  # noqa: BLE001 -- never expose provider credentials or host probe output.
        settings = None
    return _context(request, settings)


def _context(request: QuickTestContextRequest | QuickTestPrepareRequest, settings: Settings | None) -> QuickTestContextResult:
    runtime = PlatformRuntimeService()
    choices = []
    if settings is not None and request.platform == "android":
        settings.harness.android.serial = request.target_id
        try:
            discovery = AndroidDeviceDiscovery().discover()
            choices.extend(
                QuickTestChoice(id=device.serial, label=device.metadata.get("model", device.serial), selectable=device.state == "device", status="ready" if device.state == "device" else "unavailable")
                for device in discovery.devices
            )
        except Exception:  # noqa: BLE001 -- shared diagnosis supplies the failure facts; choices are only selection data.
            choices = []
    elif request.platform == "ios":
        choices = _ios_choices()
        if settings is not None:
            settings.harness.ios.udid = request.target_id
            if any(choice.id == request.target_id and choice.selectable and choice.kind == "device" for choice in choices):
                try:
                    _bind_ios_signing(settings, request.user_config_root)
                except ConfigurationError:
                    # The shared signing fact reports missing/invalid configuration without input values.
                    pass
    elif settings is not None and request.platform == "web":
        settings.harness.web.browser_executable_path = None
        if request.target_id is not None:
            settings.harness.web.channel = request.target_id
        for channel in get_args(WebTarget.model_fields["browser_channel"].annotation):
            try:
                paths = runtime.discover_web_executables(channel)
                valid = len(paths) == 1 and runtime.web_executable_matches_channel(channel, paths[0])
                choices.append(QuickTestChoice(id=channel, label=channel, selectable=valid, status="ready" if valid else "unavailable"))
                if valid and channel == request.target_id:
                    settings.harness.web.browser_executable_path = paths[0]
            except Exception:  # noqa: BLE001 -- isolate channel discovery.
                choices.append(QuickTestChoice(id=channel, label=channel, selectable=False, status="error"))
    diagnosis = diagnose_platform_settings(
        settings,
        context=PlatformDiagnosticContext(
            platform=request.platform,
            application_pending=True,
            require_explicit_selection=True,
            sandbox=getattr(request, "sandbox", None),
            target_id=request.target_id if request.platform in {"android", "ios"} else None,
        ),
    )
    if request.platform == "ios":
        prerequisites = tuple(
            item.model_copy(update={"action": _IOS_SIGNING_ACTION}) if item.identifier == "wda_signing" and item.status in {"unavailable", "error"} else item for item in diagnosis.prerequisites
        )
        diagnosis = diagnosis.model_copy(update={"prerequisites": prerequisites})
    checks = [
        QuickTestCheck(id=name, status=detail.status, message=detail.message or "", action=detail.action or "")
        for name in type(diagnosis.checks).model_fields
        for detail in (getattr(diagnosis.checks, name),)
    ]
    checks.extend(QuickTestCheck(id=item.identifier, status=item.status, message=item.message, action=item.action or "") for item in diagnosis.prerequisites)
    if diagnosis.identification is not None:
        detail = diagnosis.identification
        checks.append(QuickTestCheck(id="application", status=detail.status, message=detail.message or "", action=detail.action or ""))
    return QuickTestContextResult(
        platform=request.platform,
        target_id=request.target_id,
        can_start=(
            diagnosis.preparation is not None
            and diagnosis.preparation.status == "ready"
            and (request.platform not in {"android", "ios", "web"} or any(choice.id == request.target_id and choice.selectable for choice in choices))
        ),
        choices=tuple(choices),
        checks=tuple(checks),
        diagnosis=diagnosis,
    )


def _ios_choices() -> list[QuickTestChoice]:
    try:
        discovery = IOSDeviceDiscovery().discover()
    except Exception:  # noqa: BLE001 -- shared diagnosis owns the safe discovery failure.
        return []
    if discovery.error_code:
        return []
    choices = []
    for device in discovery.devices:
        selectable = (device.kind, device.state) in {("simulator", "booted"), ("device", "connected")}
        choices.append(QuickTestChoice(id=device.udid, label=device.name, kind=device.kind, state=device.state, selectable=selectable, status="ready" if selectable else "unavailable"))
    return choices


def _build_native_target(platform: str, candidate: ApplicationCandidate):
    if platform == "android":
        return AndroidTarget(app_id=candidate.app_id)
    if platform == "macos":
        return MacOSTarget(app_path=candidate.app_path, bundle_id=candidate.bundle_id)
    if platform == "ios":
        return IOSTarget(bundle_id=candidate.bundle_id, app_path=candidate.app_path)
    return WindowsTarget(app_path=candidate.app_path, window_title_re=candidate.window_title_re)


def _selected_candidates(inventory: Sequence[ApplicationCandidate], candidate_ids: Sequence[str]) -> list[ApplicationCandidate]:
    if not candidate_ids:
        return []
    by_id = {item.candidate_id: item for item in inventory if item.candidate_id}
    return [by_id[cid] for cid in candidate_ids if cid in by_id]


def _match_windows_preset_id(app_path: Path | None, catalogue: Sequence[WindowsApplicationConfig] | None) -> str | None:
    if app_path is None or not catalogue:
        return None
    try:
        resolved_target = app_path.resolve(strict=False)
    except OSError:
        resolved_target = app_path
    for entry in catalogue:
        for raw_candidate in entry.path_candidates:
            expanded = Path(os.path.expandvars(raw_candidate))
            try:
                resolved_candidate = expanded.resolve(strict=False)
            except OSError:
                resolved_candidate = expanded
            if resolved_candidate == resolved_target or str(expanded).casefold() == str(app_path).casefold():
                return entry.id
    return None


def _resolve_explicit_windows_app(
    raw_app: str,
    *,
    catalogue: Sequence[WindowsApplicationConfig],
    base_dir: Path,
    from_project_config: bool,
    project_config: ProjectConfig | None,
) -> tuple[WindowsTarget, str, str | None]:
    by_id = {entry.id: entry for entry in catalogue}
    preset = by_id.get(raw_app)
    if preset is not None:
        for raw_candidate in preset.path_candidates:
            expanded = Path(os.path.expandvars(raw_candidate))
            if expanded.is_file():
                return (
                    WindowsTarget(app_path=expanded.resolve(), window_title_re=preset.window_title_re),
                    preset.name,
                    preset.id,
                )
        raise _error(
            "target_not_found",
            target_name=preset.id,
            reason=f"windows_preset_not_installed:{preset.id}",
            action=f"Install {preset.name} ({preset.id}) or provide an explicit executable path with --app.",
        )

    if from_project_config and project_config is not None:
        resolved = project_config.resolve_app_path(raw_app)
    else:
        candidate_path = Path(os.path.expandvars(raw_app))
        resolved = candidate_path if candidate_path.is_absolute() else (base_dir / candidate_path).resolve()
    if not resolved.is_file():
        raise _error(
            "target_not_found",
            target_name=raw_app,
            reason="explicit_app_path_not_found",
            action="Verify the executable path exists before running Quick Test.",
        )
    return WindowsTarget(app_path=resolved), resolved.stem, None


def _resolve_explicit_native_app(
    *,
    platform: str,
    raw_app: str,
    physical_ios: bool,
    base_dir: Path,
    from_project_config: bool,
    project_config: ProjectConfig | None,
    catalogue: Sequence[WindowsApplicationConfig] | None,
    bundle_id_only: bool = False,
) -> tuple[AndroidTarget | MacOSTarget | IOSTarget | WindowsTarget, str, str | None]:
    if platform == "windows":
        return _resolve_explicit_windows_app(
            raw_app,
            catalogue=catalogue or (),
            base_dir=base_dir,
            from_project_config=from_project_config,
            project_config=project_config,
        )
    if platform == "android":
        return AndroidTarget(app_id=raw_app), raw_app, None
    if platform == "macos":
        if "/" in raw_app or "\\" in raw_app or raw_app.casefold().endswith(".app") or raw_app.startswith("."):
            if from_project_config and project_config is not None:
                resolved = project_config.resolve_app_path(raw_app)
            else:
                candidate_path = Path(raw_app).expanduser()
                resolved = candidate_path if candidate_path.is_absolute() else (base_dir / candidate_path).resolve()
            if not resolved.exists():
                raise _error("target_not_found", target_name=raw_app, reason="explicit_app_path_not_found")
            return MacOSTarget(app_path=resolved), resolved.name, None
        return MacOSTarget(bundle_id=raw_app), raw_app, None
    # Physical iOS and Case appId use exact bundle identities, including IDs ending in .app.
    if physical_ios or bundle_id_only:
        try:
            target = IOSTarget(bundle_id=raw_app)
        except ValueError:
            reason = "ios_physical_bundle_id_required" if physical_ios else "ios_bundle_id_invalid"
            raise _error("target_not_found", target_name=raw_app, reason=reason, action="Supply the exact installed application's bundle ID, not a local path.") from None
        return target, raw_app, None
    explicit_path = "/" in raw_app or "\\" in raw_app or raw_app.startswith(".")
    if explicit_path or (raw_app.casefold().endswith((".app", ".ipa")) and (base_dir / raw_app).exists()):
        if from_project_config and project_config is not None:
            resolved = project_config.resolve_app_path(raw_app)
        else:
            candidate_path = Path(raw_app).expanduser()
            resolved = candidate_path if candidate_path.is_absolute() else (base_dir / candidate_path).resolve()
        if not resolved.exists():
            raise _error("target_not_found", target_name=raw_app, reason="explicit_app_path_not_found")
        return IOSTarget(app_path=resolved), resolved.name, None
    return IOSTarget(bundle_id=raw_app), raw_app, None


def _validate_windows_target_options(
    platform: str,
    *,
    launch_args: Sequence[str],
    window_title_re: str | None,
    external_popups: ExternalPopupSettings | None = None,
) -> None:
    if (launch_args or window_title_re is not None or external_popups is not None) and platform != "windows":
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message="'launch_args', 'window_title_re', and 'external_popups' are supported only for Windows targets.",
            action="Omit Windows-only target options or target the Windows platform.",
        )
    if window_title_re is not None:
        try:
            re.compile(window_title_re)
        except re.error as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Invalid window_title_re regular expression: {exc}",
                action="Provide a valid Python regular expression for window_title_re.",
            ) from None


def _bind_runtime_secrets(
    settings: Settings,
    *,
    project_config: ProjectConfig | None,
    request_secret_env: Sequence[str],
    user_config_root: Path | None,
) -> None:
    existing_values = settings.runtime_secrets.private_values()
    merged = list(
        dict.fromkeys(
            [
                *settings.runtime_secrets.allowed_names,
                *(project_config.secret_env if project_config is not None else ()),
                *request_secret_env,
            ]
        )
    )
    if not merged:
        return
    settings.runtime_secrets.allowed_env_names = merged
    try:
        populate_runtime_secrets_from_env(settings.runtime_secrets, user_config_root=user_config_root)
    except ConfigurationError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Repair or remove ~/.fsq/secrets.json and retry.",
            details={"reason": exc.context.get("reason", "invalid_secrets_store")} if exc.context else None,
        ) from None
    if existing_values:
        settings.runtime_secrets.populate_values({**existing_values, **settings.runtime_secrets.private_values()})


def prepare_quick_test(request: QuickTestPrepareRequest, *, check_cancelled: Callable[[], None] | None = None) -> QuickTestPrepareResult:
    cancel = check_cancelled or (lambda: None)
    cancel()
    _validate_windows_target_options(
        request.platform,
        launch_args=request.launch_args,
        window_title_re=request.window_title_re,
        external_popups=request.external_popups,
    )

    project_base_dir = (request.project_directory or Path.cwd()).expanduser().resolve()
    try:
        project_config = load_project_config(project_base_dir)
    except ConfigurationError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Fix or remove the invalid project fsq.yaml and retry.",
            details={"reason": exc.context.get("reason", "invalid_project_config")} if exc.context else None,
        ) from None

    project_platform = project_config.platform_config(request.platform) if project_config is not None else None
    effective_app = request.app if request.app is not None else (project_platform.app if project_platform is not None else None)
    app_from_project_config = request.app is None and effective_app is not None
    effective_url_input = request.url if request.url is not None else (project_platform.url if project_platform is not None else None)
    requested_target_id = request.target_id if request.target_id is not None else (project_platform.target_id if project_platform is not None else None)
    resolved_project_root = project_config.root_dir if project_config is not None else project_base_dir

    if isinstance(request.save_case, str):
        try:
            resolve_explicit_save_destination(
                save_spec=request.save_case,
                project_root=resolved_project_root or Path.cwd(),
                platform=request.platform,
            )
        except (ConfigurationError, ValueError) as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=str(exc),
                action="Provide --save as <module>/<slug> or a project-relative *.fsq.yaml path inside the project root.",
            ) from None
    address = None
    if request.platform == "web" and effective_url_input is not None:
        try:
            address = validate_quick_test_web_url(effective_url_input)
        except ValueError:
            raise _error("invalid_web_address", reason="invalid_explicit_url", url=effective_url_input) from None
    effective_request = request.model_copy(update={"target_id": requested_target_id, "url": effective_url_input})
    try:
        settings = load_platform_settings(request.platform, user_config_root=request.user_config_root, initialize_missing=False)
        context = _context(effective_request, settings)
    except Exception:  # noqa: BLE001 -- configuration and host errors become safe prerequisite facts.
        raise _error("prerequisites", reason="context_unavailable") from None
    effective_target_id = requested_target_id
    if request.platform in {"android", "ios", "web"} and effective_target_id is None:
        selectable = [choice for choice in context.choices if choice.selectable and choice.status == "ready"]
        if len(selectable) == 1:
            effective_target_id = selectable[0].id
            resolved_request = effective_request.model_copy(update={"target_id": effective_target_id})
            context = _context(resolved_request, settings)
        elif len(selectable) > 1:
            noun = "browser channels" if request.platform == "web" else "devices"
            raise _error(
                "prerequisites",
                reason="target_ambiguous",
                choice_candidates=selectable,
                action=f"Multiple available {request.platform} {noun} were found. Specify an explicit target_id.",
            )
        else:
            noun = "browser channel" if request.platform == "web" else "device"
            raise _error(
                "prerequisites",
                reason="target_unavailable",
                action=f"No available {request.platform} {noun} was found. Connect or start one, or check host prerequisites.",
            )
    if not context.can_start:
        if request.platform == "ios":
            signing = next((item for item in context.checks if item.id == "wda_signing" and item.status in {"unavailable", "error"}), None)
            if signing is not None:
                raise _error("prerequisites", reason="ios_wda_signing_required", action=signing.action)
        raise _error("prerequisites", reason="prerequisites_not_ready")
    physical_ios = request.platform == "ios" and any(choice.id == effective_target_id and choice.kind == "device" for choice in context.choices)
    if physical_ios:
        _check_ios_signing(settings, request.goal)
    cancel()

    runtime = PlatformRuntimeService()
    catalogue: Sequence[WindowsApplicationConfig] | None = None
    inventory_result = None
    installation_unverified = False
    windows_preset_id: str | None = None
    requires_web_search_evidence = False

    if request.platform == "windows":
        try:
            catalogue = load_windows_application_catalogue()
        except ConfigurationError:
            raise _error("discovery_failed", reason="windows_catalogue_invalid") from None

    if request.platform != "web" and effective_app is not None:
        base_dir = resolved_project_root or Path.cwd()
        target, application, windows_preset_id = _resolve_explicit_native_app(
            platform=request.platform,
            raw_app=effective_app,
            physical_ios=physical_ios,
            base_dir=base_dir,
            from_project_config=app_from_project_config,
            project_config=project_config,
            catalogue=catalogue,
        )
    else:
        if request.platform != "web":
            inventory_result = runtime.list_applications(
                platform=request.platform,
                target_id=effective_target_id,
                windows_catalogue=catalogue,
                force_refresh=False,
            )
            installation_unverified = physical_ios and inventory_result.status == "unsupported"
            if inventory_result.status != "complete" and not installation_unverified:
                raise _error("discovery_failed", reason=inventory_result.code)
            cancel()

        def _analyze_once(candidates: Sequence[ApplicationCandidate] | None):
            try:
                options: dict[str, object] = {}
                if effective_url_input is not None:
                    options["url"] = address
                if candidates is not None:
                    options["candidates"] = candidates
                return build_quick_test_intent_analyzer(settings).analyze(platform=request.platform, goal=request.goal, **options)
            except ValueError:
                if request.platform == "web":
                    raise _error("invalid_web_address", reason="invalid_extracted_web_url") from None
                raise _error("inference_failed", reason="intent_analysis_failed") from None
            except Exception:  # noqa: BLE001 -- preserve failure, never return raw provider/model output.
                raise _error("inference_failed", reason="intent_analysis_failed") from None

        intent = _analyze_once(inventory_result.candidates if inventory_result is not None else None)
        cancel()

        # A cached miss earns one live refresh, except on physical iOS devices.
        if not physical_ios and inventory_result is not None and inventory_result.from_cache and not intent.sufficient and intent.reason == "application_not_found":
            refreshed = runtime.list_applications(
                platform=request.platform,
                target_id=effective_target_id,
                windows_catalogue=catalogue,
                force_refresh=True,
            )
            if refreshed.status != "complete":
                raise _error("discovery_failed", reason=refreshed.code)
            cancel()
            if refreshed.fingerprint != inventory_result.fingerprint:
                inventory_result = refreshed
                intent = _analyze_once(inventory_result.candidates)
                cancel()

        if not intent.sufficient:
            if installation_unverified and intent.reason in {"missing_application", "application_not_found", "ambiguous_application"}:
                raise _error("application_missing", reason="ios_physical_inventory_unsupported", action=_IOS_EXPLICIT_BUNDLE_ACTION)
            kind = {
                "insufficient": "insufficient",
                "missing_application": "application_missing",
                "application_not_found": "application_not_found",
                "ambiguous_application": "application_ambiguous",
            }[intent.reason]
            diag_candidates = _selected_candidates(inventory_result.candidates, intent.candidate_ids) if inventory_result is not None else []
            raise _error(
                kind,
                target_name=intent.target_name,
                reason=intent.explanation or intent.reason,
                candidates=diag_candidates or None,
            )

        if request.platform == "web":
            if effective_url_input is not None:
                application = address
            elif intent.reason == "web_search":
                if not intent.target_name or intent.base_url is not None:
                    raise _error("invalid_web_address", reason="invalid_web_search_decision")
                address = None
                application = intent.target_name
                requires_web_search_evidence = True
            else:
                if not intent.base_url:
                    raise _error("invalid_web_address", target_name=intent.target_name, reason="missing_web_url")
                try:
                    address = validate_quick_test_web_url(intent.base_url)
                except ValueError:
                    raise _error(
                        "invalid_web_address",
                        target_name=intent.target_name,
                        reason="invalid_extracted_url",
                        url=intent.base_url,
                    ) from None
                application = address
            paths = runtime.discover_web_executables(effective_target_id)
            if len(paths) != 1 or not runtime.web_executable_matches_channel(effective_target_id, paths[0]):
                raise _error("prerequisites", reason="browser_executable_unavailable")
            target = WebTarget(browser_channel=effective_target_id, browser_executable_path=paths[0])
            settings.harness.web.base_url = address
        else:
            if inventory_result is None:
                raise _error("discovery_failed", reason="inventory_unavailable")
            if intent.candidate_id is not None:
                by_id = {item.candidate_id: item for item in inventory_result.candidates if item.candidate_id}
                candidate = by_id.get(intent.candidate_id)
                if candidate is None:
                    raise _error("inference_failed", target_name=intent.target_name, reason="unknown_candidate_id")
                try:
                    target = _build_native_target(request.platform, candidate)
                except ValueError:
                    raise _error("discovery_failed", target_name=intent.target_name or candidate.label, reason="invalid_candidate_target") from None
                application = candidate.label
                if request.platform == "windows" and candidate.source == "windows_preset":
                    windows_preset_id = _match_windows_preset_id(candidate.app_path, catalogue)
            elif intent.explicit_reference is not None:
                if physical_ios and intent.explicit_reference.startswith("/"):
                    raise _error("application_not_found", reason="ios_physical_bundle_id_required", action=_IOS_EXPLICIT_BUNDLE_ACTION)
                name = intent.target_name or intent.explicit_reference
                lookup = runtime.lookup_application(
                    platform=request.platform,
                    name=name,
                    explicit_reference=intent.explicit_reference,
                    target_id=effective_target_id,
                )
                if lookup.status != "complete":
                    raise _error("discovery_failed", target_name=name, reason=lookup.code)
                if not lookup.candidates:
                    raise _error(
                        "application_not_found",
                        target_name=name,
                        reason=intent.explanation or "explicit_reference_not_found",
                    )
                if len(lookup.candidates) != 1:
                    raise _error(
                        "application_ambiguous",
                        target_name=name,
                        reason="multiple_candidates_matched",
                        candidates=lookup.candidates,
                    )
                candidate = lookup.candidates[0]
                try:
                    target = _build_native_target(request.platform, candidate)
                except ValueError:
                    raise _error("discovery_failed", target_name=name, reason="invalid_candidate_target") from None
                application = candidate.label
                if request.platform == "windows" and candidate.source == "windows_preset":
                    windows_preset_id = _match_windows_preset_id(candidate.app_path, catalogue)
            else:
                raise _error("application_missing", target_name=intent.target_name, reason=intent.explanation or "missing_application")

    effective_launch_args = (
        merge_launch_args(
            project_platform.launch_args if project_platform is not None else None,
            None,
            request.launch_args,
        )
        if request.platform == "windows"
        else list(request.launch_args)
    )
    if request.platform == "windows" and isinstance(target, WindowsTarget):
        target_updates: dict[str, object] = {}
        if request.window_title_re is not None:
            target_updates["window_title_re"] = request.window_title_re
        if effective_launch_args:
            target_updates["launch_args"] = subprocess.list2cmdline(effective_launch_args)
        if target_updates:
            target = target.model_copy(update=target_updates)

    cancel()
    effective_external_popups = (
        request.external_popups
        if request.external_popups is not None
        else (project_platform.external_popups if project_platform is not None and project_platform.external_popups is not None else ExternalPopupSettings())
    )
    _bind_target(
        settings,
        target,
        effective_target_id,
        launch_args=effective_launch_args,
        external_popups=effective_external_popups if request.platform == "windows" else None,
    )
    _bind_runtime_secrets(
        settings,
        project_config=project_config,
        request_secret_env=request.secret_env,
        user_config_root=request.user_config_root,
    )
    try:
        validate_runtime_settings(settings)
        available, _, _ = runtime.check_target_availability(settings)
    except Exception:  # noqa: BLE001 -- target checks never leak host or credential values.
        raise _error("prerequisites", target_name=application, reason="target_validation_failed") from None
    if not available:
        raise _error("prerequisites", target_name=application, reason="target_unavailable")
    cancel()
    try:
        project_knowledge_dirs = _resolve_project_knowledge_dirs(resolved_project_root, request.platform)
    except ConfigurationError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Fix or remove the invalid fsq-tests/knowledge path and retry.",
        ) from None
    _bind_runtime_paths(
        settings,
        _run_store_root(request.user_config_root),
        resolved_project_root / "fsq-tests" / request.platform,
        knowledge_dirs=project_knowledge_dirs,
    )
    if project_platform is not None and project_platform.case_lifecycle is not None:
        settings.case_lifecycle = merge_platform_case_lifecycle(settings.case_lifecycle, project_platform.case_lifecycle)  # type: ignore[assignment]
    inherited_lifecycle_comment = format_inherited_lifecycle_comment(
        request.platform,
        project_platform.case_lifecycle if project_platform is not None else None,
    )
    cancel()
    return QuickTestPrepareResult(
        platform=request.platform,
        target_id=effective_target_id or f"{request.platform}-app",
        target=target,
        application=application,
        settings=settings,
        requires_web_search_evidence=requires_web_search_evidence,
        installation_unverified=installation_unverified,
        windows_preset_id=windows_preset_id,
        project_root=resolved_project_root,
        save_case=request.save_case,
        platform_isolation=project_platform.isolation if project_platform is not None else None,
        allow_shell_hooks=request.allow_shell_hooks,
        inherited_lifecycle_comment=inherited_lifecycle_comment,
        static_check=request.static_check,
        verify_on_save=request.verify_on_save or request.auto_repair,
        auto_repair=request.auto_repair,
        request_app=request.app,
        request_url=request.url,
        request_launch_args=list(request.launch_args),
        request_window_title_re=request.window_title_re,
        request_external_popups=request.external_popups,
        request_secret_env=list(request.secret_env),
        user_config_root=request.user_config_root,
    )


def _bind_target(
    settings,
    target,
    target_id,
    *,
    launch_args: Sequence[str] = (),
    external_popups: ExternalPopupSettings | None = None,
):
    if isinstance(target, AndroidTarget):
        settings.harness.android.app_id = target.app_id
        settings.harness.android.serial = target_id
    elif isinstance(target, WebTarget):
        settings.harness.web.channel = target.browser_channel
        settings.harness.web.browser_executable_path = target.browser_executable_path
    elif isinstance(target, MacOSTarget):
        settings.harness.macos.app_path = target.app_path
        settings.harness.macos.bundle_id = target.bundle_id
    elif isinstance(target, IOSTarget):
        settings.harness.ios.app_path = target.app_path
        settings.harness.ios.bundle_id = target.bundle_id
        settings.harness.ios.udid = target_id
    else:
        settings.harness.windows.app_path = target.app_path
        settings.harness.windows.window_title_re = target.window_title_re
        settings.harness.windows.launch_args = list(launch_args)
        if external_popups is not None:
            settings.harness.windows.external_popups = external_popups


def _check_ios_signing(settings: Settings, goal: str) -> None:
    ios = settings.harness.ios
    if not ios.xcode_org_id or not ios.xcode_signing_id:
        raise _error("prerequisites", reason="ios_wda_signing_required", action=_IOS_SIGNING_ACTION)
    if any((value := getattr(ios, field)) and value in goal for field in _IOS_SIGNING_FIELDS):
        raise _error("insufficient", reason="ios_signing_in_goal", action="Remove WDA signing values from the goal and keep them in local configuration.")


def _has_io_cause(error: BaseException) -> bool:
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, OSError):
            return True
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return False


def _bind_ios_signing(settings: Settings, user_config_root: Path | None) -> None:
    signing = load_ios_signing(user_config_root)
    if signing is None:
        return
    for field in _IOS_SIGNING_FIELDS:
        setattr(settings.harness.ios, field, getattr(signing, field))


def _require_ios_signing(settings: Settings, user_config_root: Path | None) -> None:
    reason = "ios_wda_signing_required"
    try:
        _bind_ios_signing(settings, user_config_root)
    except ConfigurationError:
        reason = "ios_wda_signing_invalid"
    else:
        if settings.harness.ios.xcode_org_id and settings.harness.ios.xcode_signing_id:
            return
    raise ApplicationError(
        code=ApplicationErrorCode.QUICK_TEST_PREREQUISITES,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message="The selected physical iOS device requires valid local WDA signing configuration.",
        action=_IOS_SIGNING_ACTION,
        details={"reason": reason},
    )


def _run_store_root(user_config_root: Path | None) -> Path:
    try:
        return resolve_run_store_root(user_config_root)
    except (ConfigurationError, OSError) as exc:
        raise _error("persistence_failed", reason="io_error" if _has_io_cause(exc) else "unsafe_run_store") from None


def _safe_resolve_knowledge_path(path: Path, *, message: str) -> Path:
    try:
        return path.resolve(strict=False)
    except (RuntimeError, OSError) as exc:
        raise ConfigurationError(message) from exc


def _resolve_project_knowledge_dirs(project_root: Path, platform: str) -> tuple[Path, Path] | None:
    resolved_root = project_root.resolve()
    fsq_tests_dir = resolved_root / "fsq-tests"
    if not fsq_tests_dir.exists() and not fsq_tests_dir.is_symlink():
        return None
    resolved_fsq_tests = _safe_resolve_knowledge_path(
        fsq_tests_dir,
        message="Project 'fsq-tests' path could not be resolved safely.",
    )
    if not resolved_fsq_tests.is_relative_to(resolved_root):
        raise ConfigurationError("Project 'fsq-tests' symlink must not escape the project root.")
    if not resolved_fsq_tests.is_dir():
        raise ConfigurationError("Project path 'fsq-tests' must be a directory.")
    knowledge_dir = resolved_fsq_tests / "knowledge"
    if not knowledge_dir.exists() and not knowledge_dir.is_symlink():
        return None
    resolved_knowledge = _safe_resolve_knowledge_path(
        knowledge_dir,
        message="Project knowledge path 'fsq-tests/knowledge' could not be resolved safely.",
    )
    if not resolved_knowledge.is_relative_to(resolved_root):
        raise ConfigurationError("Project knowledge directory must remain inside the project root.")
    if not resolved_knowledge.is_dir():
        raise ConfigurationError("Project knowledge path 'fsq-tests/knowledge' must be a directory.")
    platform_dir = resolved_knowledge / platform
    if platform_dir.exists() or platform_dir.is_symlink():
        resolved_platform = _safe_resolve_knowledge_path(
            platform_dir,
            message=f"Platform knowledge path 'fsq-tests/knowledge/{platform}' could not be resolved safely.",
        )
        if not resolved_platform.is_relative_to(resolved_knowledge):
            raise ConfigurationError(f"Platform knowledge directory 'fsq-tests/knowledge/{platform}' must remain inside fsq-tests/knowledge.")
        if not resolved_platform.is_dir():
            raise ConfigurationError(f"Platform knowledge path 'fsq-tests/knowledge/{platform}' must be a directory.")
    else:
        resolved_platform = resolved_knowledge / platform
    return resolved_knowledge, resolved_platform


def _bind_runtime_paths(
    settings: Settings,
    run_store_root: Path,
    cases_dir: Path,
    *,
    knowledge_dirs: tuple[Path, Path] | None = None,
) -> None:
    # The low-level root also supplies the historical on-disk Run namespace.
    settings.workspace.root_dir = run_store_root
    settings.output.runs_dir = run_store_root / ".fsq" / "runs" / settings.harness.platform
    settings.cases.dir = cases_dir
    if knowledge_dirs is not None:
        knowledge_root, pre_plan_dir = knowledge_dirs
        settings.agent_context.knowledge.root_dir = knowledge_root
        settings.agent_context.knowledge.pre_plan.dir = pre_plan_dir


_SAVE_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_SAVE_MODULE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_SAVE_WINDOWS_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _validate_save_segment(value: str, *, kind: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ConfigurationError(f"Invalid --save {kind}: control characters are not allowed.")
    pattern = _SAVE_MODULE_RE if kind == "module" else _SAVE_SEGMENT_RE
    if not pattern.fullmatch(value) or value.casefold() in _SAVE_WINDOWS_RESERVED:
        raise ConfigurationError(f"Invalid --save {kind} '{value}'.")
    return value


def _ensure_no_symlink_escape(root: Path, relative_parts: tuple[str, ...]) -> None:
    current = root
    for part in relative_parts:
        current = current / part
        if current.is_symlink():
            resolved = current.resolve(strict=False)
            if not resolved.is_relative_to(root):
                raise ConfigurationError("Save destination symlink must not escape the project root.")


def resolve_explicit_save_destination(
    *,
    save_spec: str,
    project_root: Path,
    platform: str,
) -> tuple[Path, str]:
    normalized = save_spec.replace("\\", "/").strip()
    if not normalized or any(ord(char) < 32 or ord(char) == 127 for char in normalized):
        raise ConfigurationError("Invalid --save target.")
    if normalized.startswith("~") or PurePosixPath(normalized).is_absolute() or PureWindowsPath(save_spec).is_absolute() or bool(PureWindowsPath(save_spec).drive):
        raise ConfigurationError("Absolute paths are not allowed for --save; use <module>/<slug> or a project-relative .fsq.yaml path.")
    rel_parts = PurePosixPath(normalized).parts
    if ".." in rel_parts:
        raise ConfigurationError("Save destination must remain inside the project root.")
    resolved_root = project_root.resolve()
    if normalized.casefold().endswith(FSQ_CASE_SUFFIX):
        _ensure_no_symlink_escape(resolved_root, rel_parts)
        target = (resolved_root / normalized).resolve(strict=False)
        if not target.is_relative_to(resolved_root):
            raise ConfigurationError("Save destination must remain inside the project root.")
        stem = target.name[: -len(FSQ_CASE_SUFFIX)]
        if not stem or "." in stem:
            raise ConfigurationError("Invalid Case filename stem in --save path.")
        return target.parent, stem
    parts = [part for part in normalized.split("/") if part]
    if len(parts) != 2 or normalized.startswith("/") or normalized.endswith("/"):
        raise ConfigurationError("Explicit --save must be <module>/<slug> or a relative *.fsq.yaml path.")
    module = _validate_save_segment(parts[0], kind="module")
    slug = _validate_save_segment(parts[1], kind="slug")
    _ensure_no_symlink_escape(resolved_root, ("fsq-tests", platform, module))
    dest_dir = (resolved_root / "fsq-tests" / platform / module).resolve(strict=False)
    if not dest_dir.is_relative_to(resolved_root):
        raise ConfigurationError("Save destination must remain inside the project root.")
    return dest_dir, slug
