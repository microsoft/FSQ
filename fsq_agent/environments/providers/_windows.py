# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import os
import shutil
import site
import subprocess
import sys
import time
from pathlib import Path

from fsq_agent.environments.providers._runtime import RuntimeProvider
from fsq_agent.models import PlatformPrerequisiteCheck

WINDOWS_RUNTIME_PROVIDER = RuntimeProvider(platform="windows", module="pywinauto", required_host="Windows")

_REQUIRED_SANDBOX_RUNTIME_DLLS = (
    "mfc140u.dll",
    "msvcp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
_WSB_LIST_TIMEOUT_SECONDS = 15.0
_WSB_LIST_COLD_START_RETRY_DELAY_SECONDS = 1.0
_MAX_WSB_LIST_STDOUT_BYTES = 256 * 1024
_WINDOWS_24H2_MIN_BUILD = 26100
_ENABLE_SANDBOX_POWERSHELL_COMMAND = 'Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online'
_ENABLE_SANDBOX_ACTION = (
    "Enable 'Windows Sandbox' in Windows Features or run as Administrator in PowerShell: "
    f"`{_ENABLE_SANDBOX_POWERSHELL_COMMAND}`, restart Windows, then launch Windows Sandbox once from the Start menu (or run `WindowsSandbox.exe`) so Windows finishes initializing the CLI and close it before retrying. "
    "On a Cloud PC or VM, verify nested virtualization is supported and the host runs Windows 11 24H2 or newer."
)
_UNINITIALIZED_SANDBOX_COMMAND = "WindowsSandbox.exe"
_UNINITIALIZED_SANDBOX_ACTION = (
    "Launch Windows Sandbox once from the Start menu (or run `WindowsSandbox.exe`) so Windows 11 installs and registers the Windows Sandbox CLI (`wsb.exe`), "
    "wait for initialization to complete, close Windows Sandbox, and recheck."
)
_LEGACY_SANDBOX_ACTION = "Upgrade the host to Windows 11 24H2 or newer so the Windows Sandbox CLI (`wsb.exe`) is available for `--sandbox wsb`."


def _fact(
    identifier: str,
    status: str = "ready",
    message: str = "Requirement is ready.",
    *,
    code: str | None = None,
    action: str | None = None,
    commands: tuple[str, ...] = (),
) -> PlatformPrerequisiteCheck:
    return PlatformPrerequisiteCheck(
        identifier=identifier,
        status=status,
        message=message,
        code=code,
        action=action,
        commands=commands,
    )


def _blocked(identifier: str, dependency: str) -> PlatformPrerequisiteCheck:
    return _fact(
        identifier,
        "not_applicable",
        f"Check blocked by {dependency}.",
        code="windows.dependency_unavailable",
        action="Resolve the preceding Windows Sandbox requirement and recheck.",
    )


def _windows_build_number() -> int | None:
    get_version = getattr(sys, "getwindowsversion", None)
    if get_version is None:
        return None
    try:
        return int(get_version().build)
    except Exception:  # noqa: BLE001
        return None


def _locate_windows_system_executable(exe_name: str, bare_name: str, *, include_windows_apps: bool = False) -> Path | None:
    found = shutil.which(exe_name) or shutil.which(bare_name)
    if found:
        try:
            resolved = Path(found).resolve()
            if resolved.is_file():
                return resolved
        except OSError:
            pass
    candidates: list[Path] = []
    if include_windows_apps:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(Path(local_app_data) / "Microsoft" / "WindowsApps" / exe_name)
    windir = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
    candidates.append(Path(windir) / "System32" / exe_name)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def _locate_wsb_executable() -> Path | None:
    return _locate_windows_system_executable("wsb.exe", "wsb", include_windows_apps=True)


def _locate_legacy_windows_sandbox_executable() -> Path | None:
    return _locate_windows_system_executable("WindowsSandbox.exe", "WindowsSandbox")


def _probe_wsb_list(wsb_executable: Path) -> tuple[PlatformPrerequisiteCheck, PlatformPrerequisiteCheck]:
    completed: subprocess.CompletedProcess[str] | None = None
    for attempt in range(2):
        try:
            completed = subprocess.run(  # noqa: S603
                [str(wsb_executable), "list", "--raw"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_WSB_LIST_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            service = _fact(
                "windows_sandbox_service",
                "error",
                "Windows Sandbox status query timed out.",
                code="windows.sandbox_timeout",
                action="Ensure the Windows host desktop is unlocked, virtualization is healthy, and recheck.",
            )
            return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")
        except OSError:
            service = _fact(
                "windows_sandbox_service",
                "unavailable",
                "Unable to invoke Windows Sandbox CLI (wsb.exe).",
                code="windows.sandbox_invoke_failed",
                action="Verify Windows Sandbox is enabled and accessible from the current interactive user session.",
            )
            return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")

        if completed.returncode == 0:
            break
        if attempt == 0:
            time.sleep(_WSB_LIST_COLD_START_RETRY_DELAY_SECONDS)

    if completed is None or completed.returncode != 0:
        service = _fact(
            "windows_sandbox_service",
            "unavailable",
            "Windows Sandbox service check failed.",
            code="windows.sandbox_service_unavailable",
            action="Enable the Windows Sandbox optional feature and host virtualization, ensure the Windows session is unlocked, and recheck.",
        )
        return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")
    raw_stdout = completed.stdout or ""
    if len(raw_stdout.encode("utf-8", errors="replace")) > _MAX_WSB_LIST_STDOUT_BYTES:
        service = _fact(
            "windows_sandbox_service",
            "error",
            "Windows Sandbox CLI returned an oversized environment list.",
            code="windows.sandbox_invalid_response",
            action="Verify wsb.exe health (`wsb list --raw`) and recheck.",
        )
        return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")

    stripped = raw_stdout.strip()
    if not stripped:
        return (
            _fact("windows_sandbox_service", "ready", "Windows Sandbox service is responsive."),
            _fact("windows_sandbox_slot", "ready", "No conflicting Windows Sandbox session is active."),
        )

    try:
        parsed = json.loads(stripped)
    except ValueError:
        service = _fact(
            "windows_sandbox_service",
            "error",
            "Windows Sandbox CLI returned an unreadable environment list.",
            code="windows.sandbox_invalid_response",
            action="Verify wsb.exe health (`wsb list --raw`) and recheck.",
        )
        return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")

    environments = parsed.get("WindowsSandboxEnvironments") if isinstance(parsed, dict) else None
    if not isinstance(environments, list):
        service = _fact(
            "windows_sandbox_service",
            "error",
            "Windows Sandbox CLI returned an unexpected environment list format.",
            code="windows.sandbox_invalid_response",
            action="Verify wsb.exe health (`wsb list --raw`) and recheck.",
        )
        return service, _blocked("windows_sandbox_slot", "windows_sandbox_service")

    service_ready = _fact("windows_sandbox_service", "ready", "Windows Sandbox service is responsive.")
    if environments:
        return (
            service_ready,
            _fact(
                "windows_sandbox_slot",
                "unavailable",
                "Another Windows Sandbox instance is already running.",
                code="windows.sandbox_busy",
                action="Close or stop the active Windows Sandbox session (`wsb list --raw` / `wsb stop --id <ID>`) before running FSQ with --sandbox wsb.",
            ),
        )
    return (
        service_ready,
        _fact("windows_sandbox_slot", "ready", "No conflicting Windows Sandbox session is active."),
    )


def _check_sandbox_runtime() -> PlatformPrerequisiteCheck:
    try:
        python_base = Path(sys.base_prefix).resolve()
    except OSError:
        python_base = None
    if python_base is None or not (python_base / "python.exe").is_file():
        return _fact(
            "windows_sandbox_runtime",
            "unavailable",
            "Host base Python installation could not be located for Windows Sandbox mounting.",
            code="windows.sandbox_python_missing",
            action="Run FSQ from a standard Windows Python or virtual environment with a valid base python.exe.",
        )

    raw_site_candidates = [entry for entry in sys.path if entry]
    raw_site_candidates.append(str(Path(sys.prefix) / "Lib" / "site-packages"))
    try:
        raw_site_candidates.extend(site.getsitepackages())
    except AttributeError:
        pass
    if getattr(site, "ENABLE_USER_SITE", False):
        try:
            user_site = site.getusersitepackages()
        except Exception:  # noqa: BLE001
            user_site = ""
        if isinstance(user_site, str) and user_site:
            raw_site_candidates.append(user_site)

    site_candidates: list[Path] = []
    seen_sites: set[str] = set()
    for raw in raw_site_candidates:
        candidate = Path(raw)
        if candidate.name.casefold() != "site-packages":
            continue
        try:
            if not candidate.is_dir():
                continue
            resolved = candidate.resolve()
            if not resolved.is_dir():
                continue
        except OSError:
            continue
        norm_key = os.path.normcase(str(resolved))
        if norm_key not in seen_sites:
            seen_sites.add(norm_key)
            site_candidates.append(resolved)

    if not site_candidates:
        return _fact(
            "windows_sandbox_runtime",
            "unavailable",
            "Host Python site-packages directory could not be located for Windows Sandbox mounting.",
            code="windows.sandbox_site_packages_missing",
            action="Verify the active Python environment contains a readable site-packages directory.",
        )

    windir = Path(os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows")
    search_dirs = [
        windir / "System32",
        python_base,
    ]
    for site_dir in site_candidates:
        search_dirs.extend([site_dir / "Pythonwin", site_dir / "pywin32_system32"])
    missing_dlls = [dll_name for dll_name in _REQUIRED_SANDBOX_RUNTIME_DLLS if not any((directory / dll_name).is_file() for directory in search_dirs)]
    if missing_dlls:
        missing_list = ", ".join(missing_dlls)
        return _fact(
            "windows_sandbox_runtime",
            "unavailable",
            f"Required host Windows C++/MFC runtime DLLs for Sandbox execution are missing ({missing_list}).",
            code="windows.sandbox_runtime_dlls_missing",
            action="Install the Microsoft Visual C++ Redistributable (x64) and pywin32 on the host, then recheck.",
        )

    return _fact("windows_sandbox_runtime", "ready", "Host Python and C++/MFC runtime DLLs for Windows Sandbox are ready.")


def windows_sandbox_prerequisites() -> tuple[PlatformPrerequisiteCheck, ...]:
    if sys.platform != "win32":
        host_unavailable = _fact(
            "windows_sandbox_cli",
            "unavailable",
            "Windows Sandbox is supported only on a Windows host.",
            code="windows.host_unsupported",
            action="Run Windows Sandbox diagnostics and tests on a Windows 11 host.",
        )
        return (
            host_unavailable,
            _blocked("windows_sandbox_service", "windows_sandbox_cli"),
            _blocked("windows_sandbox_slot", "windows_sandbox_cli"),
            _blocked("windows_sandbox_runtime", "windows_sandbox_cli"),
        )

    try:
        wsb_executable = _locate_wsb_executable()
    except Exception:  # noqa: BLE001 - isolate unexpected filesystem errors
        wsb_executable = None

    if wsb_executable is None:
        try:
            legacy_sandbox = _locate_legacy_windows_sandbox_executable()
        except Exception:  # noqa: BLE001 - isolate unexpected filesystem errors
            legacy_sandbox = None
        if legacy_sandbox is not None:
            build_number = _windows_build_number()
            if build_number is not None and build_number >= _WINDOWS_24H2_MIN_BUILD:
                cli_fact = _fact(
                    "windows_sandbox_cli",
                    "unavailable",
                    "Windows Sandbox is enabled, but the Windows Sandbox CLI (wsb.exe) is not yet initialized on this host.",
                    code="windows.sandbox_not_initialized",
                    action=_UNINITIALIZED_SANDBOX_ACTION,
                    commands=(_UNINITIALIZED_SANDBOX_COMMAND,),
                )
            else:
                cli_fact = _fact(
                    "windows_sandbox_cli",
                    "unavailable",
                    "Legacy Windows Sandbox (WindowsSandbox.exe) is installed, but the Windows Sandbox CLI (wsb.exe) is missing on this host.",
                    code="windows.sandbox_legacy_without_cli",
                    action=_LEGACY_SANDBOX_ACTION,
                )
        else:
            cli_fact = _fact(
                "windows_sandbox_cli",
                "unavailable",
                "Windows Sandbox is not installed or not enabled on this host (neither wsb.exe nor WindowsSandbox.exe was found).",
                code="windows.sandbox_cli_missing",
                action=_ENABLE_SANDBOX_ACTION,
                commands=(_ENABLE_SANDBOX_POWERSHELL_COMMAND,),
            )
        service_fact = _blocked("windows_sandbox_service", "windows_sandbox_cli")
        slot_fact = _blocked("windows_sandbox_slot", "windows_sandbox_cli")
    else:
        cli_fact = _fact("windows_sandbox_cli", "ready", "Windows Sandbox CLI (wsb.exe) is available.")
        try:
            service_fact, slot_fact = _probe_wsb_list(wsb_executable)
        except Exception:  # noqa: BLE001 - isolate unexpected probe errors
            service_fact = _fact(
                "windows_sandbox_service",
                "error",
                "Windows Sandbox service check could not be completed safely.",
                code="windows.sandbox_probe_failed",
                action="Inspect Windows Sandbox (`wsb list --raw`) manually and recheck.",
            )
            slot_fact = _blocked("windows_sandbox_slot", "windows_sandbox_service")

    try:
        runtime_fact = _check_sandbox_runtime()
    except Exception:  # noqa: BLE001 - isolate unexpected runtime inspection errors
        runtime_fact = _fact(
            "windows_sandbox_runtime",
            "error",
            "Windows Sandbox host runtime inspection could not be completed safely.",
            code="windows.sandbox_runtime_probe_failed",
            action="Inspect the host Python environment and Visual C++ Redistributable installation.",
        )

    return (cli_fact, service_fact, slot_fact, runtime_fact)
