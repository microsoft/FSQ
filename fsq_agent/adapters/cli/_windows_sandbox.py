# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import codecs
import contextlib
import ctypes
import json
import os
import re
import shutil
import site
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from functools import partial
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Literal, NoReturn
from uuid import uuid4
from xml.sax.saxutils import escape as _xml_escape

import yaml

from fsq_agent.application import (
    SANDBOX_BACKEND_PLATFORMS,
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    QuickTestSandboxMount,
    QuickTestSandboxSpec,
    SandboxBackend,
)
from fsq_agent.case_dsl import serialize_case_lifecycle
from fsq_agent.config import (
    Settings,
    load_project_config,
    load_user_provider_config,
    load_windows_application_catalogue,
    merge_launch_args,
    populate_runtime_secrets_from_env,
    refresh_provider_settings,
    resolve_run_store_root,
)
from fsq_agent.execution import RunLifecycleService, load_run_metadata
from fsq_agent.models import ConfigurationError, ExternalPopupSettings, RuntimeSecretSettings, validate_runtime_secret_name
from fsq_agent.providers import refresh_model_provider_session
from fsq_agent.telemetry import create_telemetry_reporter

from ._wsb_artifacts import (
    _ArtifactFinalizationError,
    _corroborated_run_id,
    _exception_facts,
    harvest_artifacts,
    harvest_legacy_quick_test_artifacts,
    record_artifacts,
    stage_case_tree,
    stage_project_lifecycle_assets,
)
from ._wsb_lease import Lease, WsbSlot, _environment_ids, slot_lock, start_managed_slot

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from fsq_agent.config import ProjectConfig

SandboxCommandKind = Literal["case_create", "case_test", "quick_test_run", "quick_test_replay"]

_GUEST_USER_HOME = r"C:\Users\WDAGUtilityAccount"
_GUEST_USER_FSQ = rf"{_GUEST_USER_HOME}\.fsq"
_GUEST_QUICK_TEST_ROOT = rf"{_GUEST_USER_FSQ}\quick-test"
_GUEST_OUT_DIR = r"C:\fsq_sandbox"
_GUEST_PY_BASE = r"C:\fsq_pybase"
_GUEST_SITE_PACKAGES = r"C:\fsq_site"
_GUEST_PACKAGE_ROOT = r"C:\fsq_pkg"
_GUEST_HOST_FSQ_SNAPSHOT = r"C:\fsq_user_cfg"
_GUEST_CASE_FILE_DIR = rf"{_GUEST_OUT_DIR}\case_src"
_GUEST_AUTO_APP_DIR = r"C:\fsq_app"
_MAX_RECOVERED_CASE_BYTES = 1024 * 1024
_SETUP_STDERR_MAX_CHARS = 1200
_SECRET_KEY_VALUE_RE = re.compile(r"(?i)(\b(?:api[_-]?key|token|secret|password|passwd|authorization|bearer)\b\s*[:=]\s*)([^\s,;'\"]+)")

_WSB_CONFIG_XML = "<Configuration><VGpu>Enable</VGpu><Networking>Enable</Networking><MemoryInMB>8192</MemoryInMB></Configuration>"


def sanitize_setup_stderr(stderr_text: str, *, max_chars: int = _SETUP_STDERR_MAX_CHARS) -> str:
    cleaned = _SECRET_KEY_VALUE_RE.sub(r"\1[REDACTED]", stderr_text or "")
    cleaned = "".join(ch if (ord(ch) >= 32 or ch in ("\n", "\t")) and ord(ch) != 127 else " " for ch in cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def render_wsb_config_xml(mounts: Sequence[QuickTestSandboxMount] = ()) -> str:
    if not mounts:
        return _WSB_CONFIG_XML
    folder_entries: list[str] = []
    for mount in mounts:
        host_str = _xml_escape(str(mount.host))
        guest_str = _xml_escape(mount.guest)
        readonly_str = "true" if mount.readonly else "false"
        folder_entries.append(f"<MappedFolder><HostFolder>{host_str}</HostFolder><SandboxFolder>{guest_str}</SandboxFolder><ReadOnly>{readonly_str}</ReadOnly></MappedFolder>")
    mapped_xml = f"<MappedFolders>{''.join(folder_entries)}</MappedFolders>"
    return f"<Configuration><VGpu>Enable</VGpu><Networking>Enable</Networking><MemoryInMB>8192</MemoryInMB>{mapped_xml}</Configuration>"


def _is_windows_preset_id(raw_app: str) -> bool:
    try:
        catalogue = load_windows_application_catalogue()
    except Exception:  # noqa: BLE001
        return False
    lowered = raw_app.strip().casefold()
    return any(entry.id.casefold() == lowered for entry in catalogue)


def resolve_wsb_effective_app(
    *,
    resolved_app: str | None,
    project_cfg: ProjectConfig | None,
) -> tuple[str | None, Literal["cli", "project_config"] | None]:
    if resolved_app is not None:
        return resolved_app, "cli"
    if project_cfg is None:
        return None, None
    win_cfg = project_cfg.platform_config("windows")
    if win_cfg is None or win_cfg.app is None:
        return None, None
    effective_app = win_cfg.app
    if not _is_windows_preset_id(effective_app):
        try:
            effective_app = str(project_cfg.resolve_app_path(effective_app))
        except ConfigurationError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message=str(exc),
                action="Fix or remove the invalid fsq.yaml configuration.",
                details=exc.context,
            ) from exc
    return effective_app, "project_config"


def resolve_sandbox_mounts_and_guest_app(
    *,
    app: str | None,
    current_directory: Path,
    sandbox_spec: QuickTestSandboxSpec | None,
) -> tuple[tuple[QuickTestSandboxMount, ...], str | None, list[tuple[str, Path]]]:
    """Resolve effective WSB mounts and guest --app value.

    - Explicit mounts in sandbox_spec are resolved against current_directory and validated as existing directories.
    - When mounts are omitted and app points to a local .exe file, automatically mount its parent directory
      read-only to C:\\fsq_app and rebase guest app to C:\\fsq_app\\<exe_name>.
    - If explicit mounts cover the local .exe file, rebase guest app under that mount's guest folder.
    """
    resolved_mounts: list[QuickTestSandboxMount] = []
    path_rebases: list[tuple[str, Path]] = []
    explicit_mounts = sandbox_spec.mounts if sandbox_spec is not None else []
    for mount in explicit_mounts:
        host_dir = mount.host if mount.host.is_absolute() else (current_directory / mount.host)
        try:
            host_resolved = host_dir.expanduser().resolve()
        except OSError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.QUICK_TEST_TARGET_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Sandbox mount host directory could not be resolved: {mount.host}",
                action="Provide an existing host directory path for each sandbox.mounts entry.",
            ) from exc
        if not host_resolved.is_dir():
            raise ApplicationError(
                code=ApplicationErrorCode.QUICK_TEST_TARGET_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=f"Sandbox mount host directory does not exist: {mount.host}",
                action="Create the host directory or correct sandbox.mounts[].host.",
            )
        resolved_mounts.append(QuickTestSandboxMount(host=host_resolved, guest=mount.guest, readonly=mount.readonly))
        path_rebases.append((mount.guest, host_resolved))

    guest_app = app
    if app is not None and app.strip():
        stripped = app.strip()
        if not _is_windows_preset_id(stripped):
            candidate = Path(stripped)
            resolved_exe = candidate if candidate.is_absolute() else (current_directory / candidate)
            if resolved_exe.is_file() and resolved_exe.suffix.casefold() == ".exe":
                exe_resolved = resolved_exe.resolve()
                matched_mount: QuickTestSandboxMount | None = None
                for mount in resolved_mounts:
                    if _is_subpath(exe_resolved, mount.host):
                        matched_mount = mount
                        break
                if matched_mount is not None:
                    rel = exe_resolved.relative_to(matched_mount.host)
                    guest_app = str(PureWindowsPath(matched_mount.guest) / PureWindowsPath(*rel.parts))
                elif not resolved_mounts:
                    auto_mount = QuickTestSandboxMount(host=exe_resolved.parent, guest=_GUEST_AUTO_APP_DIR, readonly=True)
                    resolved_mounts.append(auto_mount)
                    path_rebases.append((_GUEST_AUTO_APP_DIR, exe_resolved.parent))
                    guest_app = str(PureWindowsPath(_GUEST_AUTO_APP_DIR) / exe_resolved.name)

    return tuple(resolved_mounts), guest_app, path_rebases


_REQUIRED_VC_RUNTIME_DLLS = (
    "mfc140u.dll",
    "msvcp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
_OPTIONAL_VC_RUNTIME_DLLS = (
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "concrt140.dll",
    "vccorlib140.dll",
)
_SANDBOX_CLIENT_PROCESS_NAMES = ("WindowsSandboxClient.exe", "WindowsSandboxRemoteSession.exe")
_HWND_BOTTOM = 1
_SWP_NOACTIVATE = 0x0010
_SWP_ASYNCWINDOWPOS = 0x4000
_SPI_GETWORKAREA = 0x0030
_SW_SHOWMINNOACTIVE = 7
_WSB_DEFAULT_WINDOW_WIDTH = 1600
_WSB_DEFAULT_WINDOW_HEIGHT = 1000
_WINDOWS_STATUS_NAMES: dict[int, str] = {
    0x80004005: "E_FAIL",
    0x80070002: "ERROR_FILE_NOT_FOUND",
    0x80070005: "E_ACCESSDENIED",
    0x80070057: "E_INVALIDARG",
    0x800704C7: "ERROR_CANCELLED",
    0x80370102: "HCS_E_HYPERV_NOT_INSTALLED",
    0x80370109: "HCS_E_SERVICE_NOT_AVAILABLE",
    0x8037010D: "HCS_E_TERMINATED",
    0x8037010E: "HCS_E_SYSTEM_NOT_FOUND",
    0x80370114: "HCS_E_OPERATION_TIMEOUT",
    0xC0000005: "STATUS_ACCESS_VIOLATION",
    0xC000001D: "STATUS_ILLEGAL_INSTRUCTION",
    0xC000007B: "STATUS_INVALID_IMAGE_FORMAT",
    0xC00000FD: "STATUS_STACK_OVERFLOW",
    0xC0000135: "STATUS_DLL_NOT_FOUND",
    0xC0000139: "STATUS_ENTRYPOINT_NOT_FOUND",
    0xC000013A: "STATUS_CONTROL_C_EXIT",
    0xC0000142: "STATUS_DLL_INIT_FAILED",
    0xC0000409: "STATUS_STACK_BUFFER_OVERRUN",
}


def describe_windows_exit_code(exit_code: int) -> dict[str, str]:
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return {}
    if exit_code >= 0 and exit_code < 0x80000000:
        return {}
    unsigned = exit_code & 0xFFFFFFFF
    info: dict[str, str] = {"hex": f"0x{unsigned:08X}"}
    known = _WINDOWS_STATUS_NAMES.get(unsigned)
    if known is not None:
        info["name"] = known
    return info


def _exit_code_details(prefix: str, exit_code: int) -> dict[str, object]:
    details: dict[str, object] = {f"{prefix}_exit_code": exit_code}
    described = describe_windows_exit_code(exit_code)
    if "hex" in described:
        details[f"{prefix}_exit_code_hex"] = described["hex"]
    if "name" in described:
        details[f"{prefix}_exit_code_name"] = described["name"]
    return details


def _guest_site_mount_path(index: int) -> str:
    return _GUEST_SITE_PACKAGES if index == 0 else rf"{_GUEST_SITE_PACKAGES}_{index}"


def _normalize_site_packages_dirs(site_packages: Path | Sequence[Path] | None) -> tuple[Path, ...]:
    if site_packages is None:
        return ()
    if isinstance(site_packages, Path):
        return (site_packages,)
    return tuple(site_packages)


def _render_sitecustomize_source(*, guest_site_dirs: Sequence[str] = (_GUEST_SITE_PACKAGES,)) -> str:
    guest_vc_dlls = rf"{_GUEST_OUT_DIR}\vc_dlls"
    site_dirs_tuple = tuple(guest_site_dirs) if guest_site_dirs else (_GUEST_SITE_PACKAGES,)
    dll_dirs: list[str] = [guest_vc_dlls]
    for guest_site in site_dirs_tuple:
        dll_dirs.extend([rf"{guest_site}\pywin32_system32", rf"{guest_site}\Pythonwin"])
    dll_dirs.append(_GUEST_PY_BASE)
    return f"""# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
import pathlib
import site
import sys

if not hasattr(sys, "coinit_flags"):
    sys.coinit_flags = 0

for _site_dir in {site_dirs_tuple!r}:
    if os.path.isdir(_site_dir):
        site.addsitedir(_site_dir)

_SANDBOX_DLL_DIRS = {tuple(dll_dirs)!r}
_SANDBOX_DLL_HANDLES = []
if hasattr(os, "add_dll_directory"):
    for _dll_dir in _SANDBOX_DLL_DIRS:
        if os.path.isdir(_dll_dir):
            try:
                _SANDBOX_DLL_HANDLES.append(os.add_dll_directory(_dll_dir))
            except OSError:
                pass
_SANDBOX_MOUNT_CANONICAL = {{
    os.path.normcase({_GUEST_QUICK_TEST_ROOT!r}): {_GUEST_QUICK_TEST_ROOT!r},
}}
_orig_is_symlink = pathlib.Path.is_symlink
_orig_resolve = pathlib.Path.resolve


def _sandbox_is_symlink(self: pathlib.Path) -> bool:
    try:
        normalized = os.path.normcase(os.path.abspath(os.fspath(self)))
    except Exception:
        return _orig_is_symlink(self)
    if normalized in _SANDBOX_MOUNT_CANONICAL:
        return False
    return _orig_is_symlink(self)


def _sandbox_resolve(self: pathlib.Path, strict: bool = False) -> pathlib.Path:
    try:
        abs_str = os.path.abspath(os.fspath(self))
        norm_str = os.path.normcase(abs_str)
        for norm_root, canonical_root in _SANDBOX_MOUNT_CANONICAL.items():
            if norm_str == norm_root:
                if strict and not os.path.exists(abs_str):
                    raise FileNotFoundError(abs_str)
                return pathlib.Path(canonical_root)
            prefix = norm_root + "\\\\"
            if norm_str.startswith(prefix):
                rel = os.path.relpath(abs_str, canonical_root)
                if rel != ".." and not rel.startswith("..\\\\"):
                    candidate = canonical_root if rel == "." else canonical_root + "\\\\" + rel
                    if strict and not os.path.exists(candidate):
                        raise FileNotFoundError(candidate)
                    return pathlib.Path(candidate)
    except FileNotFoundError:
        raise
    except Exception:
        pass
    return _orig_resolve(self, strict=strict)


pathlib.Path.is_symlink = _sandbox_is_symlink  # type: ignore[method-assign]
pathlib.Path.resolve = _sandbox_resolve  # type: ignore[method-assign]

try:
    import comtypes.client
    import comtypes.gen
except Exception:
    comtypes = None
else:
    _cache_dir = pathlib.Path(os.environ.get("TEMP", r"C:\\Temp")) / "comtypes_cache"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    comtypes.client.gen_dir = str(_cache_dir)

    if str(_cache_dir) not in comtypes.gen.__path__:
        comtypes.gen.__path__.insert(0, str(_cache_dir))
"""


def _render_guest_bootstrap_source(*, guest_out_dir: str = _GUEST_OUT_DIR, guest_snapshot: str = _GUEST_HOST_FSQ_SNAPSHOT) -> str:
    return f"""# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import pathlib
import shutil
import sys
from runpy import run_path

OUT_DIR = pathlib.Path({guest_out_dir!r})
SNAPSHOT_FSQ = pathlib.Path({guest_snapshot!r})
GUEST_FSQ = pathlib.Path.home() / ".fsq"


def _sync_user_config() -> None:
    GUEST_FSQ.mkdir(parents=True, exist_ok=True)
    cfg = SNAPSHOT_FSQ / "config.yaml"
    if cfg.is_file():
        shutil.copy2(cfg, GUEST_FSQ / "config.yaml")
    src_auth = SNAPSHOT_FSQ / "auth"
    if src_auth.is_dir():
        dst_auth = GUEST_FSQ / "auth"
        dst_auth.mkdir(parents=True, exist_ok=True)
        for item in src_auth.iterdir():
            if item.is_file():
                shutil.copy2(item, dst_auth / item.name)


def _enable_file_extensions() -> None:
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "HideFileExt", 0, winreg.REG_DWORD, 0)
    except (ImportError, OSError):
        pass


def main() -> int:
    spec = json.loads((OUT_DIR / "command.json").read_text(encoding="utf-8"))
    reused = spec.get("sandbox_reused")
    job_script = OUT_DIR / "_run_job.py"
    helpers = run_path(str(job_script))
    cancel_file = OUT_DIR / "cancel.marker"
    entry = (
        "from fsq_agent.execution import sandbox_run_provenance\\n"
        "from fsq_agent.adapters.cli import main\\n"
        "from runpy import run_path\\n"
        "from pathlib import Path\\n"
        "run_path(" + repr(str(job_script)) + ")['watch_guest_cancellation'](Path(" + repr(str(cancel_file)) + "))\\n"
    )
    entry += "with sandbox_run_provenance(" + repr(reused) + "): main()"
    cmd = [sys.executable, "-c", entry, *spec["cli_args"]]
    stdout_path = OUT_DIR / "guest_stdout.jsonl"
    stderr_path = OUT_DIR / "guest_stderr.log"
    with helpers["isolated_guest_user_config"](GUEST_FSQ):
        _sync_user_config()
        _enable_file_extensions()
        with stdout_path.open("w", encoding="utf-8", buffering=1) as out_stream, stderr_path.open("w", encoding="utf-8", buffering=1) as err_stream:
            rc = helpers["run_guest_command"](
                cmd,
                cwd=spec["cwd"],
                stdout=out_stream,
                stderr=err_stream,
                cancel_file=cancel_file,
                secrets_file=OUT_DIR / "_runtime_secrets.json",
            )
    (OUT_DIR / "cleanup.marker").touch()
    (OUT_DIR / "exit_code.txt").write_text(str(rc), encoding="utf-8")
    (OUT_DIR / "done.marker").write_text("done\\n", encoding="utf-8")
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:
        (OUT_DIR / "bootstrap_error.txt").write_text(f"{{type(exc).__name__}}: {{exc}}\\n", encoding="utf-8")
        (OUT_DIR / "exit_code.txt").write_text("5", encoding="utf-8")
        (OUT_DIR / "done.marker").write_text("error\\n", encoding="utf-8")
        raise
"""


@dataclass(frozen=True)
class SandboxCommandSpec:
    kind: SandboxCommandKind
    current_directory: Path
    output_format: str
    non_interactive: bool
    goal: str | None = None
    app: str | None = None
    app_source: Literal["cli", "project_config"] | None = None
    target_id: str | None = None
    url: str | None = None
    launch_args: tuple[str, ...] = ()
    window_title_re: str | None = None
    external_popups: ExternalPopupSettings | None = None
    secret_env: tuple[str, ...] = ()
    case_path: Path | None = None
    case_paths: tuple[Path, ...] = ()
    fail_fast: bool = False
    junit_xml_path: Path | None = None
    markdown_summary_path: Path | None = None
    suggest: bool = False
    save_case: str | bool | None = None
    static_check: bool = True
    verify_on_save: bool = False
    auto_repair: bool = False
    sandbox_spec: QuickTestSandboxSpec | None = None
    user_config_root: Path | None = None
    cli_wsb: bool = False
    expected_case_digests: Mapping[Path, str] | None = None
    recover_candidate: bool = False
    project_root: Path | None = None


@dataclass(frozen=True)
class SandboxRecoveredCandidate:
    path: Path
    publication_bytes: bytes
    sha256: str


@dataclass(frozen=True)
class SandboxExecutionOutcome:
    exit_code: int
    terminal_record: dict[str, object] | None
    stderr_text: str
    recovered_candidate: SandboxRecoveredCandidate | None = None


def ensure_sandbox_platform_supported(*, sandbox: SandboxBackend | None, platform: str) -> None:
    if sandbox is None:
        return
    expected_platform = SANDBOX_BACKEND_PLATFORMS[sandbox]
    if platform != expected_platform:
        raise ApplicationError(
            code=ApplicationErrorCode.CASE_INVALID,
            category=ApplicationErrorCategory.REQUEST_VALIDATION,
            message=f"--sandbox {sandbox} is supported only with --platform {expected_platform}.",
            action=f"Omit --sandbox {sandbox} or select --platform {expected_platform}.",
        )


def execute_in_windows_sandbox(
    spec: SandboxCommandSpec,
    *,
    event_callback: Callable[[dict[str, object]], None] | None = None,
    on_live_runs: Callable[[Path], Callable[[], None]] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout_seconds: float = 1800.0,
) -> SandboxExecutionOutcome:
    host_user_root = (spec.user_config_root or Path.home() / ".fsq").expanduser().absolute()
    _reject_unsupported_wsb_provider(host_user_root)
    wsb_executable = _require_wsb_executable()
    with slot_lock():
        if cancel_check is not None and cancel_check():
            return SandboxExecutionOutcome(130, None, "")
        return _execute_in_locked_sandbox(spec, wsb_executable, host_user_root, event_callback=event_callback, on_live_runs=on_live_runs, cancel_check=cancel_check, timeout_seconds=timeout_seconds)


def _execute_in_locked_sandbox(
    spec: SandboxCommandSpec,
    wsb_executable: Path,
    host_user_root: Path,
    *,
    event_callback: Callable[[dict[str, object]], None] | None,
    on_live_runs: Callable[[Path], Callable[[], None]] | None,
    cancel_check: Callable[[], bool] | None,
    timeout_seconds: float,
) -> SandboxExecutionOutcome:
    host_mount_root = resolve_run_store_root(host_user_root)
    guest_mount_root = _GUEST_QUICK_TEST_ROOT

    slot = _wsb_slot(host_user_root, wsb_executable) if spec.cli_wsb else None
    if slot is None:
        _ensure_no_running_sandboxes(wsb_executable)
    elif spec.kind == "quick_test_replay":
        slot.reconcile()
        _ensure_no_running_sandboxes(wsb_executable)

    resolved_mounts, guest_app, mount_rebases = resolve_sandbox_mounts_and_guest_app(
        app=spec.app,
        current_directory=spec.current_directory,
        sandbox_spec=spec.sandbox_spec,
    )
    if slot is None or spec.kind == "quick_test_replay":
        _wsb_slot(host_user_root, wsb_executable).validate_mounts(resolved_mounts)
    if slot is not None and spec.kind != "quick_test_replay":
        automatic_app_mount = bool(resolved_mounts) and (spec.sandbox_spec is None or not spec.sandbox_spec.mounts)
        lease = slot.acquire(mounts=resolved_mounts, setup=spec.sandbox_spec, prefer_existing_app_mount=automatic_app_mount)
        if lease is not None:
            if automatic_app_mount and guest_app is not None:
                parent = resolved_mounts[0].host
                selected = next(mount for mount in lease.mounts if mount.readonly and parent.is_relative_to(mount.host))
                relative = parent.relative_to(selected.host)
                guest_app = str(PureWindowsPath(selected.guest, *relative.parts, PureWindowsPath(guest_app).name))
            return _execute_attached(
                spec,
                wsb_executable,
                slot,
                lease,
                host_user_root=host_user_root,
                host_mount_root=host_mount_root,
                mount_rebases=[(mount.guest, mount.host) for mount in lease.mounts],
                guest_app=guest_app,
                event_callback=event_callback,
                cancel_check=cancel_check,
                timeout_seconds=timeout_seconds,
            )
    python_base, site_packages_dirs, package_root = _discover_python_mounts()
    effective_spec = _resolve_effective_sandbox_spec(spec)
    external_case_files, guest_cli_args = _build_guest_cli_args(effective_spec, guest_app=guest_app)
    path_rebases: list[tuple[str, Path]] = [(guest_mount_root, host_mount_root), *mount_rebases]
    path_rebases.extend(_case_source_rebases(external_case_files))

    sandbox_id: str | None = None
    connect_proc: subprocess.Popen[bytes] | None = None
    exec_proc: subprocess.Popen[bytes] | None = None

    staging_root = Path(tempfile.mkdtemp(prefix="fsq-wsb-")).resolve()
    staging_dir = staging_root / "control"
    snapshot_fsq_dir = staging_root / "user_cfg"
    mirror = staging_root / "artifacts"
    artifacts_recorded = False
    close_live_runs: Callable[[], None] | None = None
    terminal_record: dict[str, object] | None = None
    recovered_candidate = None
    try:
        mirror.mkdir()
        record_artifacts(staging_root, mirror, host_mount_root, path_rebases=path_rebases)
        artifacts_recorded = True
        _prepare_guest_user_config_snapshot(
            host_user_root=host_user_root,
            snapshot_dir=snapshot_fsq_dir,
            require_provider=spec.kind in {"case_create", "quick_test_run"} or spec.suggest,
        )
        _stage_sandbox_files(
            staging_dir=staging_dir,
            guest_cwd=_GUEST_OUT_DIR,
            guest_cli_args=guest_cli_args,
            include_package_root=package_root is not None,
            python_base=python_base,
            site_packages=site_packages_dirs,
            external_case_files=external_case_files,
            expected_case_digests=spec.expected_case_digests,
            sandbox_reused=False if spec.cli_wsb else None,
            knowledge_project_root=_resolve_explore_knowledge_project_root(spec),
            lifecycle_project_root=_resolve_lifecycle_assets_project_root(spec),
        )
        if spec.sandbox_spec is not None and spec.sandbox_spec.setup:
            _write_sandbox_setup_scripts(staging_dir, spec.sandbox_spec.setup)
        _stage_guest_target_spec(effective_spec, staging_dir)

        for boot_attempt in range(1, _DISPOSABLE_BOOT_MAX_ATTEMPTS + 1):
            try:
                sandbox_id = _start_sandbox_instance(wsb_executable, mounts=resolved_mounts)
                _share_sandbox_folders(
                    wsb_executable,
                    sandbox_id=sandbox_id,
                    staging_dir=staging_dir,
                    python_base=python_base,
                    site_packages=site_packages_dirs,
                    package_root=package_root,
                    snapshot_fsq_dir=snapshot_fsq_dir,
                    host_mount_root=mirror,
                    guest_mount_root=guest_mount_root,
                )
                if on_live_runs is not None and close_live_runs is None:
                    close_live_runs = on_live_runs(mirror / ".fsq/runs/windows")

                connect_proc = _connect_and_background_sandbox_window(wsb_executable, sandbox_id=sandbox_id)
                _wait_for_existing_login_session(wsb_executable, sandbox_id=sandbox_id)
                _minimize_sandbox_client_window()
                _run_wsb_command(wsb_executable, ["exec", "--id", sandbox_id, "-r", "System", "-c", rf"{_GUEST_OUT_DIR}\_setup.cmd", "--raw"], timeout=30.0)
                break
            except ApplicationError as exc:
                cancelled = cancel_check is not None and cancel_check()
                if boot_attempt >= _DISPOSABLE_BOOT_MAX_ATTEMPTS or cancelled or not _is_retryable_disposable_boot_error(exc):
                    raise
                _terminate_process_safely(connect_proc)
                connect_proc = None
                if sandbox_id is not None:
                    with contextlib.suppress(Exception):
                        _stop_sandbox_instance(wsb_executable, sandbox_id)
                    sandbox_id = None
                time.sleep(_DISPOSABLE_BOOT_RETRY_DELAY_SECONDS)

        if spec.sandbox_spec is not None and spec.sandbox_spec.setup:
            _run_sandbox_setup_commands(
                wsb_executable,
                sandbox_id=sandbox_id,
                commands=spec.sandbox_spec.setup,
                timeout_seconds=spec.sandbox_spec.setup_timeout_seconds,
                staging_dir=staging_dir,
            )

        _stage_runtime_secrets(effective_spec.secret_env, host_user_root=host_user_root, staging_dir=staging_dir)

        exec_proc = subprocess.Popen(  # noqa: S603
            [
                str(wsb_executable),
                "exec",
                "--id",
                sandbox_id,
                "-r",
                "ExistingLogin",
                "-d",
                _GUEST_OUT_DIR,
                "-c",
                rf"{_GUEST_OUT_DIR}\_user_run.cmd",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        exit_code, terminal_record, stderr_text = _stream_and_collect_guest_result(
            staging_dir=staging_dir,
            exec_proc=exec_proc,
            host_mount_root=host_mount_root,
            guest_mount_root=guest_mount_root,
            extra_path_rebases=path_rebases[1:],
            event_callback=event_callback,
            cancel_check=cancel_check,
            cooperative_cancel=True,
            timeout_seconds=timeout_seconds,
        )
        _project_guest_result(spec, terminal_record)
    finally:
        _terminate_process_safely(exec_proc)
        _terminate_process_safely(connect_proc)
        try:
            if sandbox_id is not None:
                _stop_sandbox_instance(wsb_executable, sandbox_id)
        finally:
            _unlink_runtime_secrets_best_effort(staging_dir)
            if close_live_runs is not None:
                close_live_runs()
            _cleanup_staging_dir_best_effort(snapshot_fsq_dir)
        if artifacts_recorded:
            suite_exports = _publish_suite_exports(spec, terminal_record, staging_dir, path_rebases)
            harvest_artifacts(staging_root, rebase_artifact=_copy_run_artifact, suite_exports=suite_exports)
            _emit_sandbox_run_telemetry(spec, terminal_record, host_user_root=host_user_root)
        if spec.recover_candidate or spec.save_case not in (None, False):
            recovered_candidate = _recover_sandbox_recorded_case(
                host_mount_root=host_mount_root,
                terminal_record=terminal_record,
                mounts=resolved_mounts,
            )
        _cleanup_staging_dir_best_effort(staging_root)

    return SandboxExecutionOutcome(
        exit_code=exit_code,
        terminal_record=terminal_record,
        stderr_text=stderr_text,
        recovered_candidate=recovered_candidate,
    )


def _extract_sandbox_run_ids(terminal_record: dict[str, object] | None) -> list[str]:
    if not isinstance(terminal_record, dict):
        return []
    run_ids: list[str] = []
    seen: set[str] = set()

    def _add(candidate: object) -> None:
        if isinstance(candidate, str):
            cleaned = candidate.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                run_ids.append(cleaned)

    result_payload = terminal_record.get("result")
    if isinstance(result_payload, dict):
        _add(result_payload.get("run_id"))
        cases_list = result_payload.get("cases")
        if isinstance(cases_list, list):
            for entry in cases_list:
                if isinstance(entry, dict):
                    _add(entry.get("run_id"))
    error_payload = terminal_record.get("error")
    if isinstance(error_payload, dict):
        details = error_payload.get("details")
        if isinstance(details, dict):
            _add(details.get("run_id"))
    return run_ids


def _emit_sandbox_run_telemetry(
    spec: SandboxCommandSpec,
    terminal_record: dict[str, object] | None,
    *,
    host_user_root: Path,
) -> None:
    if spec.kind not in {"case_test", "quick_test_replay", "case_create", "quick_test_run"}:
        return
    run_ids = _extract_sandbox_run_ids(terminal_record)
    if not run_ids:
        return
    reporter = create_telemetry_reporter()
    runs_root = resolve_run_store_root(host_user_root) / ".fsq" / "runs" / "windows"
    try:
        for run_id in run_ids:
            run_dir = runs_root / run_id
            if not (run_dir / "run.json").is_file() or not (run_dir / "execution-result.json").is_file():
                continue
            try:
                metadata = load_run_metadata(run_dir)
                execution_result = RunLifecycleService.load_result(run_dir)
                reporter.report_persisted_run(metadata, execution_result, sandbox_backend="wsb")
            except Exception:  # noqa: BLE001, S112 - telemetry must never affect sandbox outcomes.
                continue
    finally:
        reporter.close()


def _require_wsb_executable() -> Path:
    if sys.platform != "win32":
        raise _sandbox_unavailable(
            "Windows Sandbox execution requires a Windows host.",
            "Run Windows Sandbox on an unlocked Windows 11 host with Windows Sandbox enabled.",
        )
    return _resolve_wsb_executable()


def _wsb_slot(user_root: Path, wsb_executable: Path) -> WsbSlot:
    return WsbSlot(user_root, wsb_executable, partial(_run_wsb_command, wsb_executable), recover=partial(_recover_attached_artifacts, user_root=user_root))


def _recover_attached_artifacts(lease: Lease, *, user_root: Path) -> None:
    snapshots = lease.staging_dir / "snapshots"
    _safe_wsb_directory(snapshots)
    _cleanup_staging_dir_best_effort(snapshots)
    harvest_legacy_quick_test_artifacts(lease.staging_dir, user_root=user_root)
    harvest_artifacts(lease.staging_dir, rebase_artifact=_copy_run_artifact, diagnose_io=True)


def start_managed_windows_sandbox(*, current_directory: Path, app: str | None, sandbox_spec: QuickTestSandboxSpec, ttl_seconds: int, reset: bool) -> dict[str, object]:
    wsb_executable = _require_wsb_executable()
    mounts, _, _ = resolve_sandbox_mounts_and_guest_app(app=app, current_directory=current_directory, sandbox_spec=sandbox_spec)
    return start_managed_slot(Path.home() / ".fsq", wsb_executable, mounts=mounts, setup=sandbox_spec, ttl_seconds=ttl_seconds, reset=reset)


def _launch_with_mounts(wsb_executable: Path, mounts: Sequence[QuickTestSandboxMount]) -> str:
    return _start_sandbox_instance(wsb_executable, mounts=mounts)


def mount_managed_windows_sandbox(*, current_directory: Path, mount: QuickTestSandboxMount) -> dict[str, object]:
    wsb_executable = _require_wsb_executable()
    mounts, _, _ = resolve_sandbox_mounts_and_guest_app(app=None, current_directory=current_directory, sandbox_spec=QuickTestSandboxSpec(mounts=[mount]))
    with slot_lock():
        return _wsb_slot(Path.home() / ".fsq", wsb_executable).mount(mounts[0])


def status_managed_windows_sandbox() -> dict[str, object]:
    wsb_executable = _require_wsb_executable()
    with slot_lock():
        return _wsb_slot(Path.home() / ".fsq", wsb_executable).status()


def stop_managed_windows_sandbox() -> dict[str, object]:
    wsb_executable = _require_wsb_executable()
    with slot_lock():
        return _wsb_slot(Path.home() / ".fsq", wsb_executable).stop()


def reconcile_managed_windows_sandbox() -> str | None:
    user_root = Path.home() / ".fsq"
    if sys.platform != "win32" or not (user_root / "quick-test" / "wsb-sandbox.json").exists():
        return None
    try:
        with slot_lock():
            status = _wsb_slot(user_root, _require_wsb_executable()).reconcile()
    except ApplicationError:
        status = None
    if status is None or status.state == "stale":
        return "FSQ-managed Sandbox state could not be reconciled; check `fsq sandbox status` after restoring WSB availability."
    return None


def _runtime_signature(runtime: tuple[Path, tuple[Path, ...], Path | None]) -> bytes:
    base, sites, package = runtime
    return json.dumps(["unified-run-store-v2", str(base), [str(path) for path in sites], str(package) if package else None]).encode("utf-8")


def _ensure_warm_runtime(lease: Lease, runtime: tuple[Path, tuple[Path, ...], Path | None]) -> None:
    try:
        matched = (lease.staging_dir / "runtime.json").read_bytes() == _runtime_signature(runtime)
    except OSError:
        matched = False
    if not matched:
        raise _sandbox_unavailable("The running Sandbox uses a different or unavailable FSQ runtime.", "Rebuild it with `fsq sandbox start --backend wsb --reset`.")


def _prepare_warm_sandbox(wsb_executable: Path, spec: QuickTestSandboxSpec, lease: Lease) -> None:
    runtime = _discover_python_mounts()
    python_base, site_dirs, package_root = runtime
    control = lease.staging_dir / "control"
    snapshots = lease.staging_dir / "snapshots"
    artifacts = lease.staging_dir / "artifacts"
    for folder in (control / "runs", snapshots, artifacts):
        folder.mkdir(parents=True)
    _stage_sandbox_runtime(control, python_base, site_dirs)
    _share_sandbox_folders(
        wsb_executable,
        sandbox_id=lease.wsb_id,
        staging_dir=control,
        python_base=python_base,
        site_packages=site_dirs,
        package_root=package_root,
        snapshot_fsq_dir=snapshots,
        host_mount_root=artifacts,
        guest_mount_root=_GUEST_QUICK_TEST_ROOT,
    )
    connect_proc = _connect_and_background_sandbox_window(wsb_executable, sandbox_id=lease.wsb_id)
    try:
        _wait_for_existing_login_session(wsb_executable, sandbox_id=lease.wsb_id)
        _minimize_sandbox_client_window()
        _run_wsb_command(wsb_executable, ["exec", "--id", lease.wsb_id, "-r", "System", "-c", rf"{_GUEST_OUT_DIR}\_setup.cmd", "--raw"], timeout=30.0)
        if spec.setup:
            _run_sandbox_setup_commands(wsb_executable, sandbox_id=lease.wsb_id, commands=spec.setup, timeout_seconds=spec.setup_timeout_seconds, staging_dir=control)
        (lease.staging_dir / "runtime.json").write_bytes(_runtime_signature(runtime))
    except BaseException:
        _terminate_process_safely(connect_proc)
        raise
    finally:
        for setup_file in control.glob("_setup*"):
            setup_file.unlink()


_RUNTIME_SECRETS_FILENAME = "_runtime_secrets.json"


def _load_sandbox_project_config(current_directory: Path) -> ProjectConfig | None:
    try:
        return load_project_config(current_directory)
    except ConfigurationError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Fix or remove the invalid project fsq.yaml and retry.",
            details={"reason": exc.context.get("reason", "invalid_project_config")} if exc.context else None,
        ) from None


def _effective_sandbox_secret_env(spec: SandboxCommandSpec, *, project_cfg: ProjectConfig | None = None) -> tuple[str, ...]:
    names: list[str] = []
    cfg = project_cfg if project_cfg is not None else _load_sandbox_project_config(spec.current_directory)
    raw_names = [*(cfg.secret_env if cfg is not None else ()), *spec.secret_env]
    for raw in raw_names:
        try:
            normalized = validate_runtime_secret_name(raw)
        except ValueError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=str(exc),
                action="Pass only environment variable names to --secret-env.",
                details={"field": "secret_env"},
            ) from None
        if normalized not in names:
            names.append(normalized)
    return tuple(names)


def _unlink_runtime_secrets_best_effort(staging_dir: Path) -> bool:
    path = staging_dir / _RUNTIME_SECRETS_FILENAME
    for attempt in range(5):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            if attempt < 4:
                time.sleep(0.05)
        else:
            return True
    return not path.exists()


def _stage_runtime_secrets(secret_names: Sequence[str], *, host_user_root: Path, staging_dir: Path) -> None:
    if not secret_names:
        return
    runtime_secrets = RuntimeSecretSettings(allowed_env_names=list(secret_names))
    try:
        populate_runtime_secrets_from_env(runtime_secrets, user_config_root=host_user_root)
    except ConfigurationError as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=str(exc),
            action="Repair or remove ~/.fsq/secrets.json and retry.",
            details={"reason": exc.context.get("reason", "invalid_secrets_store")} if exc.context else None,
        ) from None
    resolved = runtime_secrets.private_values()
    if resolved:
        staging_dir.mkdir(parents=True, exist_ok=True)
        (staging_dir / _RUNTIME_SECRETS_FILENAME).write_text(json.dumps(resolved, ensure_ascii=False), encoding="utf-8")


def _effective_sandbox_external_popups(spec: SandboxCommandSpec, *, project_cfg: ProjectConfig | None = None) -> ExternalPopupSettings | None:
    if spec.external_popups is not None:
        return spec.external_popups
    cfg = project_cfg if project_cfg is not None else _load_sandbox_project_config(spec.current_directory)
    if cfg is not None and cfg.windows is not None:
        return cfg.windows.external_popups
    return None


def _resolve_effective_sandbox_spec(spec: SandboxCommandSpec) -> SandboxCommandSpec:
    project_cfg = _load_sandbox_project_config(spec.current_directory)
    effective_launch_args = tuple(
        merge_launch_args(
            project_cfg.windows.launch_args if (project_cfg is not None and project_cfg.windows is not None) else None,
            None,
            spec.launch_args,
        )
    )
    return replace(
        spec,
        launch_args=effective_launch_args,
        secret_env=_effective_sandbox_secret_env(spec, project_cfg=project_cfg),
        external_popups=_effective_sandbox_external_popups(spec, project_cfg=project_cfg),
    )


def _detect_wsb_slot_taint_reason(host_mount_root: Path, terminal_record: dict[str, object] | None) -> str | None:
    """Detect whether a clean-isolation guest execution polluted a reused WSB slot."""
    if not isinstance(terminal_record, dict):
        return None
    payload = terminal_record.get("result")
    if not isinstance(payload, dict):
        return None

    run_ids = _extract_sandbox_run_ids(terminal_record)
    for run_id in run_ids:
        manifest_path = host_mount_root / ".fsq" / "runs" / "windows" / run_id / "evidence-manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict):
            continue
        metadata = manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else {}
        isolation = metadata.get("isolation", "clean")
        if isolation != "clean":
            continue
        steps = manifest.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                step_meta = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
                if step_meta.get("lifecycle_phase") != "onCaseComplete":
                    continue
                if step.get("status") in {"failed", "incomplete"}:
                    if step.get("failure_category") == "lifecycle_timeout":
                        return "clean_case_on_case_complete_timeout"
                    return "clean_case_on_case_complete_failed"
        if metadata.get("profile_cleanup_failed") is True:
            return "clean_case_profile_cleanup_failed"

    warnings: list[object] = []
    if isinstance(payload.get("warnings"), list):
        warnings.extend(payload["warnings"])
    cases = payload.get("cases")
    if isinstance(cases, list):
        for case_item in cases:
            if isinstance(case_item, dict) and isinstance(case_item.get("warnings"), list):
                warnings.extend(case_item["warnings"])
    for warning in warnings:
        if not isinstance(warning, str):
            continue
        if warning.startswith("isolation.profile_cleanup_failed:"):
            return "clean_case_profile_cleanup_failed"
        if warning.startswith("isolation.environment_tainted:"):
            return "clean_case_environment_tainted"
    return None


def _stage_guest_target_spec(spec: SandboxCommandSpec, staging_dir: Path) -> None:
    if not (spec.launch_args or spec.window_title_re is not None or spec.external_popups is not None):
        return
    target: dict[str, object] = {}
    if spec.launch_args:
        target["launch_args"] = list(spec.launch_args)
    if spec.window_title_re is not None:
        target["window_title_re"] = spec.window_title_re
    if spec.external_popups is not None:
        target["external_popups"] = spec.external_popups.model_dump(mode="json")
    (staging_dir / "_guest_spec.json").write_text(json.dumps({"target": target}, ensure_ascii=False), encoding="utf-8")


def _execute_attached(
    spec: SandboxCommandSpec,
    wsb_executable: Path,
    slot: WsbSlot,
    lease: Lease,
    *,
    host_user_root: Path,
    host_mount_root: Path,
    mount_rebases: list[tuple[str, Path]],
    guest_app: str | None,
    event_callback: Callable[[dict[str, object]], None] | None,
    cancel_check: Callable[[], bool] | None,
    timeout_seconds: float,
) -> SandboxExecutionOutcome:
    run_seq = uuid4().hex
    staging_dir = lease.staging_dir / "control" / "runs" / run_seq
    snapshot = lease.staging_dir / "snapshots" / run_seq
    guest_out_dir = rf"{_GUEST_OUT_DIR}\runs\{run_seq}"
    guest_mount_root = _GUEST_QUICK_TEST_ROOT
    mirror = lease.staging_dir / "artifacts"
    artifacts_recorded = False
    exec_proc: subprocess.Popen[bytes] | None = None
    exit_code = 5
    status_result: dict[str, object] | None = None
    last_run_id: str | None = None
    healthy = True
    taint_reason: str | None = None
    path_rebases: list[tuple[str, Path]] = [(guest_mount_root, host_mount_root), *mount_rebases]
    try:
        runtime = _discover_python_mounts()
        _ensure_warm_runtime(lease, runtime)
        python_base, site_dirs, package_root = runtime
        staging_dir.mkdir()
        _prepare_guest_user_config_snapshot(
            host_user_root=host_user_root,
            snapshot_dir=snapshot,
            require_provider=spec.kind in {"case_create", "quick_test_run"} or spec.suggest,
        )
        effective_spec = _resolve_effective_sandbox_spec(spec)
        external_cases, cli_args = _build_guest_cli_args(effective_spec, guest_app=guest_app)
        external_cases = [(path.replace(_GUEST_OUT_DIR, guest_out_dir, 1), host) for path, host in external_cases]
        cli_args = [arg.replace(_GUEST_OUT_DIR, guest_out_dir, 1) if arg.startswith(_GUEST_OUT_DIR + "\\") else arg for arg in cli_args]
        path_rebases.extend(_case_source_rebases(external_cases))
        healthy = False
        record_artifacts(lease.staging_dir, mirror, host_mount_root, path_rebases=path_rebases)
        artifacts_recorded = True
        healthy = True
        _stage_sandbox_files(
            staging_dir=staging_dir,
            guest_cwd=guest_out_dir,
            guest_cli_args=cli_args,
            include_package_root=package_root is not None,
            python_base=python_base,
            site_packages=site_dirs,
            external_case_files=external_cases,
            expected_case_digests=spec.expected_case_digests,
            guest_out_dir=guest_out_dir,
            guest_snapshot=rf"{_GUEST_HOST_FSQ_SNAPSHOT}\{run_seq}",
            sandbox_reused=True,
            knowledge_project_root=_resolve_explore_knowledge_project_root(spec),
            lifecycle_project_root=_resolve_lifecycle_assets_project_root(spec),
        )
        _stage_guest_target_spec(effective_spec, staging_dir)
        _stage_runtime_secrets(effective_spec.secret_env, host_user_root=host_user_root, staging_dir=staging_dir)
        exec_proc = subprocess.Popen(  # noqa: S603
            [str(wsb_executable), "exec", "--id", lease.wsb_id, "-r", "ExistingLogin", "-d", r"C:\Windows", "-c", rf"cmd.exe /d /c {guest_out_dir}\_user_run.cmd"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        exit_code, status_result, stderr_text = _stream_and_collect_guest_result(
            staging_dir=staging_dir,
            exec_proc=exec_proc,
            host_mount_root=host_mount_root,
            guest_mount_root=guest_mount_root,
            extra_path_rebases=path_rebases[1:],
            event_callback=event_callback,
            cancel_check=cancel_check,
            cooperative_cancel=True,
            timeout_seconds=timeout_seconds,
        )
        last_run_id = _last_result_run_id(status_result)
        _project_guest_result(spec, status_result)
    finally:
        diagnostic_run_id = None
        secrets_unlinked = False
        try:
            if exec_proc is not None:
                healthy = _finish_guest_invocation(staging_dir, exec_proc)
            secrets_unlinked = _unlink_runtime_secrets_best_effort(staging_dir)
            if not secrets_unlinked:
                healthy = False
            _cleanup_staging_dir_best_effort(snapshot)
            if snapshot.exists():
                healthy = False
            if healthy and artifacts_recorded:
                suite_exports = _publish_suite_exports(spec, status_result, staging_dir, path_rebases)
                # The mirror is quiescent now but harvesting may clear it before reporting a failure.
                diagnostic_run_id = _corroborated_run_id(mirror, last_run_id)
                harvest_artifacts(lease.staging_dir, rebase_artifact=_copy_run_artifact, suite_exports=suite_exports, diagnose_io=True)
                taint_reason = _detect_wsb_slot_taint_reason(host_mount_root, status_result)
                if taint_reason is not None and isinstance(status_result, dict) and isinstance(status_result.get("result"), dict):
                    result_payload = status_result["result"]
                    existing_warnings = result_payload.get("warnings")
                    taint_warning = f"wsb.slot_tainted: Managed Windows Sandbox slot marked tainted ({taint_reason}); next run will recycle the slot."
                    result_payload["warnings"] = [*(existing_warnings if isinstance(existing_warnings, list) else ()), taint_warning]
                _emit_sandbox_run_telemetry(spec, status_result, host_user_root=host_user_root)
            if healthy and sys.exception() is not None:
                _cleanup_staging_dir_best_effort(staging_dir)
        except _ArtifactFinalizationError as exc:
            healthy = False
            exc.details["stage"] = "execution"
            if diagnostic_run_id is not None:
                exc.details["run_id"] = diagnostic_run_id
            raise
        except BaseException:
            healthy = False
            raise
        finally:
            if not secrets_unlinked and not _unlink_runtime_secrets_best_effort(staging_dir):
                healthy = False
            primary = sys.exception()
            try:
                finish_kwargs: dict[str, object] = {"last_run_id": last_run_id, "healthy": healthy}
                if taint_reason is not None:
                    finish_kwargs["taint_reason"] = taint_reason
                slot.finish(lease, **finish_kwargs)
            except Exception as exc:
                if not isinstance(primary, _ArtifactFinalizationError):
                    raise
                primary.details["finish_failure"] = _attached_finish_failure(exc)
    if not healthy:
        if exit_code == 130:
            return SandboxExecutionOutcome(exit_code, status_result, stderr_text)
        raise _sandbox_unavailable("Windows Sandbox invocation cleanup could not be verified.", "Check `fsq sandbox status` before retrying.", details={"stage": "guest_cleanup"})
    recovered = None
    try:
        if spec.recover_candidate or spec.save_case not in (None, False):
            recovered = _recover_sandbox_recorded_case(host_mount_root=host_mount_root, terminal_record=status_result, mounts=lease.mounts)
    finally:
        _cleanup_staging_dir_best_effort(staging_dir)
    return SandboxExecutionOutcome(exit_code, status_result, stderr_text, recovered)


def _attached_finish_failure(error: Exception) -> dict[str, object]:
    if isinstance(error, ApplicationError):
        facts: dict[str, object] = {"stage": "finish"}
        stage = error.details.get("stage")
        if stage in ("list", "stop", "cleanup", "lease", "watchdog"):
            facts["stage"] = stage
        cause = error.__cause__
        if isinstance(cause, _ArtifactFinalizationError):
            facts.update(cause.details)
        else:
            facts.update(_exception_facts(cause if cause is not None else error))
        return facts
    return {"stage": "finish", **_exception_facts(error)}


def _last_result_run_id(terminal: dict[str, object] | None) -> str | None:
    payload = terminal.get("result") if terminal is not None else None
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("run_id"), str):
        return payload["run_id"]
    cases = payload.get("cases")
    if isinstance(cases, list):
        return next((case["run_id"] for case in reversed(cases) if isinstance(case, dict) and isinstance(case.get("run_id"), str)), None)
    return None


def _finish_guest_invocation(staging_dir: Path, exec_proc: subprocess.Popen[bytes]) -> bool:
    marker = staging_dir / "cleanup.marker"
    try:
        cancel_marker = staging_dir / "cancel.marker"
        if not marker.is_file() and not cancel_marker.is_file() and exec_proc.poll() is None:
            cancel_marker.touch()
            deadline = time.monotonic() + 25
            while not marker.is_file() and exec_proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
        if not marker.is_file():
            return False
        if exec_proc.poll() is None:
            try:
                exec_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                return False
        return True
    finally:
        _terminate_process_safely(exec_proc)


def _safe_wsb_directory(path: Path) -> Path:
    for entry in (path, *path.parents):
        if _is_wsb_redirection(entry):
            raise _sandbox_unavailable("Windows Sandbox staging encountered a redirected directory.", "Remove the conflicting redirection and retry.")
    return path


def _is_wsb_redirection(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_regular_wsb_file(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _cleanup_staging_dir_best_effort(staging_dir: Path) -> None:
    for attempt in range(8):
        if not staging_dir.exists():
            return
        shutil.rmtree(staging_dir, ignore_errors=True)
        if not staging_dir.exists():
            return
        if attempt < 7:
            time.sleep(0.25)


_DISPOSABLE_BOOT_MAX_ATTEMPTS = 2
_DISPOSABLE_BOOT_RETRY_DELAY_SECONDS = 2.0
_DISPOSABLE_BOOT_RETRYABLE_STAGES = frozenset({"start", "share", "connect", "existing_login", "exec"})


def _is_retryable_disposable_boot_error(exc: ApplicationError) -> bool:
    return exc.category == ApplicationErrorCategory.UNAVAILABLE and exc.details.get("stage") in _DISPOSABLE_BOOT_RETRYABLE_STAGES


def _sandbox_unavailable(message: str, action: str, *, details: dict[str, object] | None = None) -> ApplicationError:
    return ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message=message,
        action=action,
        details=details or {},
    )


_WINDOWS_24H2_MIN_BUILD = 26100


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


def _resolve_wsb_executable() -> Path:
    wsb_executable = _locate_windows_system_executable("wsb.exe", "wsb", include_windows_apps=True)
    if wsb_executable is not None:
        return wsb_executable
    legacy_sandbox = _locate_windows_system_executable("WindowsSandbox.exe", "WindowsSandbox")
    if legacy_sandbox is not None:
        build_number = _windows_build_number()
        if build_number is not None and build_number >= _WINDOWS_24H2_MIN_BUILD:
            raise _sandbox_unavailable(
                "Windows Sandbox is enabled, but the Windows Sandbox CLI (wsb.exe) is not yet initialized on this host.",
                (
                    "Launch Windows Sandbox once from the Start menu (or run `WindowsSandbox.exe`) so Windows 11 installs and registers the Windows Sandbox CLI (`wsb.exe`), "
                    "wait for initialization to complete, close Windows Sandbox, and retry."
                ),
                details={"stage": "wsb_cli", "reason": "windows_sandbox_not_initialized"},
            )
        raise _sandbox_unavailable(
            "Legacy Windows Sandbox (WindowsSandbox.exe) is installed, but the Windows Sandbox CLI (wsb.exe) is missing on this host.",
            "Upgrade the host to Windows 11 24H2 or newer so wsb.exe is available for --sandbox wsb.",
            details={"stage": "wsb_cli", "reason": "legacy_windows_sandbox_without_cli"},
        )
    raise _sandbox_unavailable(
        "Windows Sandbox is not installed or not enabled on this host (neither wsb.exe nor WindowsSandbox.exe was found).",
        (
            'Enable "Windows Sandbox" in Windows Features or run as Administrator in PowerShell: '
            '`Enable-WindowsOptionalFeature -FeatureName "Containers-DisposableClientVM" -All -Online`, restart Windows, '
            "then launch Windows Sandbox once from the Start menu (or run `WindowsSandbox.exe`) so Windows finishes initializing the CLI and close it before retrying. "
            "On a Cloud PC or VM, verify nested virtualization is supported and the host runs Windows 11 24H2 or newer."
        ),
        details={"stage": "wsb_cli", "reason": "windows_sandbox_not_enabled"},
    )


def _run_wsb_command(wsb_executable: Path, args: Sequence[str], *, timeout: float = 60.0, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(  # noqa: S603
            [str(wsb_executable), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise _sandbox_unavailable(
            "Windows Sandbox command timed out.",
            "Ensure the host desktop is unlocked, virtualization is healthy, and retry.",
            details={"stage": args[0] if args else "wsb"},
        ) from exc
    except OSError as exc:
        raise _sandbox_unavailable(
            "Unable to invoke Windows Sandbox CLI (wsb.exe).",
            "Verify Windows Sandbox is enabled and accessible from the current user session.",
            details={"stage": args[0] if args else "wsb"},
        ) from exc
    if check and completed.returncode != 0:
        details: dict[str, object] = {
            "stage": args[0] if args else "wsb",
            "exit_code": completed.returncode,
            **_exit_code_details("wsb", completed.returncode),
        }
        raise _sandbox_unavailable(
            "Windows Sandbox operation failed.",
            "Ensure the Windows host session is unlocked, virtualization is enabled, and no conflicting Sandbox state exists.",
            details=details,
        )
    return completed


def _terminate_process_safely(proc: subprocess.Popen[bytes] | None, *, wait_timeout: float = 5.0) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=wait_timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        else:
            proc.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _ensure_no_running_sandboxes(wsb_executable: Path) -> None:
    completed = _run_wsb_command(wsb_executable, ["list", "--raw"], timeout=15.0, check=True)
    raw = (completed.stdout or "").strip()
    if not raw:
        return
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise _sandbox_unavailable(
            "Windows Sandbox CLI returned an unreadable environment list.",
            "Verify wsb.exe health (`wsb list --raw`) and retry.",
            details={"stage": "list"},
        ) from exc
    if not isinstance(parsed, dict):
        raise _sandbox_unavailable(
            "Windows Sandbox CLI returned an unexpected environment list format.",
            "Verify wsb.exe health (`wsb list --raw`) and retry.",
            details={"stage": "list"},
        )
    environments = parsed.get("WindowsSandboxEnvironments")
    if isinstance(environments, list) and environments:
        raise _sandbox_unavailable(
            "Another Windows Sandbox instance is already running.",
            "Close or stop the active Windows Sandbox session (`wsb stop --id <ID>`) before running FSQ with --sandbox wsb.",
            details={"running_count": len(environments)},
        )


def _discover_active_site_packages_dirs() -> tuple[Path, ...]:
    raw_candidates = [entry for entry in sys.path if entry]
    venv_site = Path(sys.prefix) / "Lib" / "site-packages"
    raw_candidates.append(str(venv_site))
    try:
        raw_candidates.extend(site.getsitepackages())
    except AttributeError:
        pass
    if getattr(site, "ENABLE_USER_SITE", False):
        try:
            user_site = site.getusersitepackages()
        except Exception:  # noqa: BLE001
            user_site = ""
        if isinstance(user_site, str) and user_site:
            raw_candidates.append(user_site)

    discovered: list[Path] = []
    seen_keys: set[str] = set()
    for raw in raw_candidates:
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
        if norm_key not in seen_keys:
            seen_keys.add(norm_key)
            discovered.append(resolved)
    return tuple(discovered)


def _discover_python_mounts() -> tuple[Path, tuple[Path, ...], Path | None]:
    python_base = Path(sys.base_prefix).resolve()
    if not (python_base / "python.exe").is_file():
        raise _sandbox_unavailable(
            "Host base Python installation could not be located for Windows Sandbox mounting.",
            "Run FSQ from a standard Windows Python or virtual environment with a valid base python.exe.",
        )

    site_candidates = _discover_active_site_packages_dirs()
    if not site_candidates:
        raise _sandbox_unavailable(
            "Host Python site-packages directory could not be located for Windows Sandbox mounting.",
            "Verify the active Python environment contains a readable site-packages directory.",
        )

    import fsq_agent

    fsq_pkg_parent = Path(fsq_agent.__file__).resolve().parent.parent
    package_root = None if any(_is_subpath(fsq_pkg_parent, site_dir) for site_dir in site_candidates) else fsq_pkg_parent
    return python_base, site_candidates, package_root


def _build_guest_cli_args(
    spec: SandboxCommandSpec,
    *,
    guest_app: str | None = None,
) -> tuple[list[tuple[str, Path]], list[str]]:
    args = ["--output", "jsonl"]
    if spec.non_interactive:
        args.append("--non-interactive")
    external_files: list[tuple[str, Path]] = []
    explore = spec.kind in {"quick_test_run", "case_create"}
    if explore:
        if spec.kind == "case_create":
            # Save promotion and --verify-on-save cold strict replay are orchestrated on the host after candidate recovery.
            args.extend(["case", "create", "--save=false"])
        else:
            args.extend(["quick-test", "run"])
        args.extend(["--goal", spec.goal or ""])
    else:
        raw_paths = spec.case_paths or ((spec.case_path,) if spec.case_path is not None else ())
        if not raw_paths:
            raise ApplicationError(
                code=ApplicationErrorCode.CASE_NOT_FOUND,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message="Case not found.",
                action="Provide an existing *.fsq.yaml Case path.",
            )
        if spec.expected_case_digests is not None and len(spec.expected_case_digests) != len(raw_paths):
            raise ValueError("Every selected Sandbox replay source requires its own digest.")
        args.extend(["case", "test"] if spec.kind == "case_test" else ["quick-test", "replay"])
        for index, raw_path in enumerate(raw_paths):
            path = spec.current_directory / raw_path
            host_path = path.resolve() if spec.expected_case_digests is None else path.absolute()
            guest_path = rf"{_GUEST_CASE_FILE_DIR}\{index:03d}\{host_path.name}"
            external_files.append((guest_path, host_path))
            args.append(guest_path)
        if spec.fail_fast:
            args.append("--fail-fast")
        if spec.suggest:
            args.append("--suggest")
        if spec.junit_xml_path is not None:
            args.extend(["--junit-xml", rf"{_GUEST_OUT_DIR}\_suite_junit.xml"])
        if spec.markdown_summary_path is not None:
            args.extend(["--markdown-summary", rf"{_GUEST_OUT_DIR}\_suite_summary.md"])
    args.extend(["--platform", "windows"])
    if guest_app is not None:
        args.extend(["--app", guest_app])
    if spec.target_id is not None:
        args.extend(["--target-id" if explore else "--device", spec.target_id])
    if spec.url is not None:
        args.extend(["--url", spec.url])
    for secret_name in spec.secret_env:
        args.extend(["--secret-env", secret_name])
    if spec.launch_args or spec.window_title_re is not None or spec.external_popups is not None:
        args.extend(["--spec", rf"{_GUEST_OUT_DIR}\_guest_spec.json"])
    return external_files, args


def _case_source_rebases(sources: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    return [(str(PureWindowsPath(guest).parent), host.parent) for guest, host in sources]


def _project_guest_result(spec: SandboxCommandSpec, terminal: dict[str, object] | None) -> None:
    if terminal is None:
        return
    target_codes = {ApplicationErrorCode.QUICK_TEST_TARGET_NOT_FOUND.value, ApplicationErrorCode.QUICK_TEST_APPLICATION_MISSING.value}
    target_hint = "Use --app with a bundled Windows preset or mapped executable, or set windows.app in fsq.yaml."
    error = terminal.get("error")
    if isinstance(error, dict) and error.get("code") in target_codes:
        error["action"] = target_hint
    payload = terminal.get("result")
    if not isinstance(payload, dict):
        return
    cases = payload.get("cases")
    missing_target = False
    for result in (payload, *(cases if isinstance(cases, list) else ())):
        if not isinstance(result, dict):
            continue
        target = result.get("resolved_target")
        if spec.app_source == "project_config" and isinstance(target, dict) and target.get("source") == "cli":
            target["source"] = "project_config"
        diagnosis = result.get("diagnosis")
        if isinstance(diagnosis, dict) and diagnosis.get("failure_category") in target_codes:
            missing_target = True
    if missing_target:
        warnings = payload.get("warnings")
        payload["warnings"] = [*(warnings if isinstance(warnings, list) else ()), target_hint]


_SUITE_EXPORTS = (
    ("junit_xml_path", "_suite_junit.xml", "junit", True),
    ("markdown_summary_path", "_suite_summary.md", "markdown", False),
)


def _publish_suite_exports(
    spec: SandboxCommandSpec,
    terminal: dict[str, object] | None,
    staging_dir: Path,
    rebases: Sequence[tuple[str, Path]],
) -> dict[str, object] | None:
    payload = terminal.get("result") if terminal is not None else None
    if not isinstance(payload, dict) or not isinstance(payload.get("suite_id"), str):
        return None
    for (key, filename, kind, xml), requested in zip(_SUITE_EXPORTS, (spec.junit_xml_path, spec.markdown_summary_path), strict=True):
        if requested is None or payload.get(key) is None:
            continue  # Guest export failure already carries its own warning.
        payload[key] = None
        try:
            destination = (spec.current_directory / requested).resolve()
            _install_suite_export(staging_dir / filename, destination, rebases, xml=xml)
        except (OSError, RuntimeError, ApplicationError):
            warnings = payload.get("warnings")
            warning = f"quick_test.{kind}_export_failed: the Windows Sandbox report could not be published on the host; completed Case results are preserved."
            payload["warnings"] = [*(warnings if isinstance(warnings, list) else ()), warning]
        else:
            payload[key] = str(destination)
    return {key: payload.get(key) for key in ("suite_id", "junit_xml_path", "markdown_summary_path", "warnings")}


def _install_suite_export(source: Path, destination: Path, rebases: Sequence[tuple[str, Path]], *, xml: bool) -> None:
    _safe_wsb_directory(source.parent)
    if not _is_regular_wsb_file(source):
        raise OSError("Expected an ordinary guest suite export")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        _copy_rebased_text_artifact(source, temporary, path_rebases=rebases, xml_escape=xml)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _project_suite_exports(rebased: dict[str, object], suite_result: dict[str, object] | None) -> None:
    if suite_result is not None and suite_result["suite_id"] == rebased.get("suite_id"):
        rebased.update({key: suite_result.get(key) for key, *_ in _SUITE_EXPORTS})
        rebased["warnings"] = suite_result.get("warnings") or []
    else:
        # A recovered invocation has no proof that guest exports reached the host.
        for key, *_ in _SUITE_EXPORTS:
            rebased[key] = None


_GITHUB_PROVIDER_AUTH_FILENAME = "github-copilot-provider-token.json"


def _is_gh_cli_user_config(user_cfg: object | None) -> bool:
    provider = getattr(user_cfg, "provider", None)
    return provider is not None and provider.type == "github_copilot" and getattr(provider, "auth_mode", None) == "gh_cli"


def _check_unsupported_wsb_provider(user_cfg: object | None) -> None:
    provider = getattr(user_cfg, "provider", None)
    if provider is not None and provider.type == "azure_openai" and getattr(provider, "auth_mode", "api_key") == "credential":
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Azure OpenAI credential mode is not supported with Windows Sandbox (--sandbox wsb).",
            action="Run without --sandbox wsb on the host, or configure Azure OpenAI with an API key before using --sandbox wsb.",
            details={"provider": "azure_openai", "auth_mode": "credential", "sandbox": "wsb"},
        )


def _reject_unsupported_wsb_provider(host_user_root: Path) -> None:
    if not (host_user_root / "config.yaml").is_file():
        return
    try:
        user_cfg = load_user_provider_config(host_user_root)
    except ConfigurationError:
        return
    _check_unsupported_wsb_provider(user_cfg)


def _prepare_guest_user_config_snapshot(
    *,
    host_user_root: Path,
    snapshot_dir: Path,
    require_provider: bool = False,
) -> None:
    host_cfg_path = host_user_root / "config.yaml"
    try:
        user_cfg = load_user_provider_config(host_user_root)
    except ConfigurationError as exc:
        # Missing/corrupt provider credentials should not block provider-free strict `case test --sandbox wsb`,
        # whereas a malformed/unreadable host `config.yaml` must fail fast.
        if host_cfg_path.is_file() and "provider" not in exc.context:
            raise ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message="Local FSQ user configuration is invalid.",
                action="Repair ~/.fsq/config.yaml or reconfigure your Provider before retrying.",
            ) from exc
        user_cfg = None

    _check_unsupported_wsb_provider(user_cfg)

    snapshot_dir.mkdir(parents=True, exist_ok=True)

    stamp_gh_sandbox_snapshot = False
    omit_gh_provider_token = False
    if _is_gh_cli_user_config(user_cfg):
        session = None
        try:
            host_settings = refresh_provider_settings(Settings(), host_user_root)
            session = refresh_model_provider_session(host_settings)
            user_cfg = load_user_provider_config(host_user_root)
            stamp_gh_sandbox_snapshot = True
        except ConfigurationError as exc:
            if require_provider:
                reason = exc.context.get("reason")
                if reason in {"access_denied", "no_eligible_models"}:
                    message = "The active GitHub CLI account does not have usable GitHub Copilot GPT model access."
                    action = "Confirm Copilot access for the active gh account, run 'gh auth switch', or reconfigure Provider."
                elif reason in {"authentication", "gh_unavailable"}:
                    message = "GitHub CLI authentication is required for GitHub Copilot."
                    action = "Run 'gh auth login --web --git-protocol https' and retry, or reconfigure Provider in Control Plane Settings."
                else:
                    message = "GitHub Copilot Provider is temporarily unavailable on the host."
                    action = "Check 'gh auth status' and network access, then retry."
                raise ApplicationError(
                    code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
                    category=ApplicationErrorCategory.UNAVAILABLE,
                    message=message,
                    action=action,
                    details={"provider": "github_copilot", "auth_mode": "gh_cli", "reason": reason if isinstance(reason, str) else "unavailable"},
                ) from None
            omit_gh_provider_token = True
        except Exception as exc:
            if require_provider:
                raise ApplicationError(
                    code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
                    category=ApplicationErrorCategory.UNAVAILABLE,
                    message="GitHub Copilot Provider is unavailable on the host.",
                    action="Run 'gh auth login --web --git-protocol https' and retry.",
                    details={"provider": "github_copilot", "auth_mode": "gh_cli"},
                ) from exc
            omit_gh_provider_token = True
        finally:
            if session is not None:
                session.close_sync()

    provider_dump = user_cfg.model_dump(mode="json").get("provider") if user_cfg is not None else None
    guest_doc = {
        "version": 3,
        "provider": provider_dump,
    }
    (snapshot_dir / "config.yaml").write_text(yaml.safe_dump(guest_doc, sort_keys=False), encoding="utf-8")

    host_auth = host_user_root / "auth"
    if host_auth.is_dir():
        dst_auth = snapshot_dir / "auth"
        dst_auth.mkdir(parents=True, exist_ok=True)
        for item in host_auth.iterdir():
            if not item.is_file() or item.is_symlink():
                continue
            if omit_gh_provider_token and item.name == _GITHUB_PROVIDER_AUTH_FILENAME:
                continue
            if stamp_gh_sandbox_snapshot and item.name == _GITHUB_PROVIDER_AUTH_FILENAME:
                payload = json.loads(item.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    payload["sandbox_snapshot"] = True
                    (dst_auth / item.name).write_text(json.dumps(payload, indent=2), encoding="utf-8")
                    continue
            shutil.copy2(item, dst_auth / item.name)


def _stage_runtime_dlls(
    *,
    vc_dll_dir: Path,
    python_base: Path | None,
    site_packages: Path | Sequence[Path] | None,
) -> None:
    site_dirs = _normalize_site_packages_dirs(site_packages)
    windir = Path(os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows")
    search_dirs: list[Path] = [windir / "System32"]
    if python_base is not None:
        search_dirs.append(python_base)
    for site_dir in site_dirs:
        search_dirs.extend([site_dir / "Pythonwin", site_dir / "pywin32_system32"])

    def find_dll(dll_name: str) -> Path | None:
        for directory in search_dirs:
            candidate = directory / dll_name
            if candidate.is_file():
                return candidate
        return None

    missing_required: list[str] = []
    for dll_name in _REQUIRED_VC_RUNTIME_DLLS:
        source = find_dll(dll_name)
        if source is None:
            missing_required.append(dll_name)
        else:
            shutil.copy2(source, vc_dll_dir / dll_name)

    if missing_required:
        raise _sandbox_unavailable(
            "Required host Windows C++/MFC runtime DLLs for Sandbox execution could not be located.",
            "Install the Microsoft Visual C++ Redistributable (x64) and pywin32 on the host, then retry.",
            details={"stage": "runtime_dlls", "missing_dlls": missing_required},
        )

    for dll_name in _OPTIONAL_VC_RUNTIME_DLLS:
        source = find_dll(dll_name)
        if source is not None:
            shutil.copy2(source, vc_dll_dir / dll_name)

    staged_pywin32_dlls: set[str] = set()
    for site_dir in site_dirs:
        pywin32_sys32 = site_dir / "pywin32_system32"
        if pywin32_sys32.is_dir():
            for item in sorted(pywin32_sys32.glob("*.dll")):
                dll_key = item.name.casefold()
                if item.is_file() and not item.is_symlink() and dll_key not in staged_pywin32_dlls:
                    shutil.copy2(item, vc_dll_dir / item.name)
                    staged_pywin32_dlls.add(dll_key)


def _resolve_explore_knowledge_project_root(spec: SandboxCommandSpec) -> Path | None:
    if spec.kind not in {"case_create", "quick_test_run"}:
        return None
    if spec.project_root is not None:
        return spec.project_root
    try:
        project_cfg = load_project_config(spec.current_directory)
    except ConfigurationError:
        return spec.current_directory
    return project_cfg.root_dir if project_cfg is not None else spec.current_directory


def _resolve_lifecycle_assets_project_root(spec: SandboxCommandSpec) -> Path | None:
    if spec.project_root is not None:
        return spec.project_root
    try:
        project_cfg = load_project_config(spec.current_directory)
    except ConfigurationError:
        return spec.current_directory
    return project_cfg.root_dir if project_cfg is not None else spec.current_directory


def _render_guest_project_config(project_root: Path | None) -> str:
    """Render only non-path Windows lifecycle/isolation/launchArgs fields from host fsq.yaml for guest execution."""
    if project_root is None:
        return "{}\n"
    try:
        project_cfg = load_project_config(project_root)
    except ConfigurationError:
        return "{}\n"
    if project_cfg is None or project_cfg.windows is None:
        return "{}\n"
    windows_payload: dict[str, object] = {}
    if project_cfg.windows.isolation is not None:
        windows_payload["isolation"] = project_cfg.windows.isolation
    if project_cfg.windows.launch_args:
        windows_payload["launchArgs"] = list(project_cfg.windows.launch_args)
    if project_cfg.windows.case_lifecycle is not None:
        windows_payload["caseLifecycle"] = serialize_case_lifecycle(project_cfg.windows.case_lifecycle)
    if not windows_payload:
        return "{}\n"
    return yaml.safe_dump({"windows": windows_payload}, sort_keys=False, allow_unicode=True)


def _safe_resolve_wsb_knowledge_path(path: Path, *, message: str, action: str) -> Path:
    try:
        return path.resolve(strict=False)
    except (RuntimeError, OSError) as exc:
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=message,
            action=action,
        ) from exc


def _stage_explore_knowledge(staging_dir: Path, *, project_root: Path, platform: str = "windows") -> None:
    resolved_root = project_root.expanduser().resolve()
    fsq_tests_dir = resolved_root / "fsq-tests"
    if not fsq_tests_dir.exists() and not fsq_tests_dir.is_symlink():
        return
    resolved_fsq_tests = _safe_resolve_wsb_knowledge_path(
        fsq_tests_dir,
        message="Project 'fsq-tests' path could not be resolved safely.",
        action="Fix or remove the invalid fsq-tests path and retry.",
    )
    if not resolved_fsq_tests.is_relative_to(resolved_root) or not resolved_fsq_tests.is_dir():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Project path 'fsq-tests' must be a contained directory.",
            action="Fix or remove the invalid fsq-tests path and retry.",
        )
    knowledge_dir = resolved_fsq_tests / "knowledge"
    if not knowledge_dir.exists() and not knowledge_dir.is_symlink():
        return
    resolved_knowledge = _safe_resolve_wsb_knowledge_path(
        knowledge_dir,
        message="Project knowledge path 'fsq-tests/knowledge' could not be resolved safely.",
        action="Fix or remove the invalid fsq-tests/knowledge path and retry.",
    )
    if not resolved_knowledge.is_relative_to(resolved_root) or not resolved_knowledge.is_dir():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message="Project knowledge path 'fsq-tests/knowledge' must be a contained directory.",
            action="Fix or remove the invalid fsq-tests/knowledge path and retry.",
        )
    dest_root = staging_dir / "fsq-tests" / "knowledge"
    dest_root.mkdir(parents=True, exist_ok=True)

    project_md = resolved_knowledge / "project.md"
    if project_md.exists() or project_md.is_symlink():
        resolved_project_md = _safe_resolve_wsb_knowledge_path(
            project_md,
            message="Project knowledge file 'project.md' could not be resolved safely.",
            action="Fix or remove the invalid fsq-tests/knowledge/project.md path and retry.",
        )
        if not resolved_project_md.is_relative_to(resolved_knowledge) or not resolved_project_md.is_file():
            raise ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message="Project knowledge file 'project.md' must remain inside fsq-tests/knowledge.",
                action="Fix or remove the invalid fsq-tests/knowledge/project.md path and retry.",
            )
        shutil.copyfile(resolved_project_md, dest_root / "project.md")

    platform_dir = resolved_knowledge / platform
    if not platform_dir.exists() and not platform_dir.is_symlink():
        return
    resolved_platform = _safe_resolve_wsb_knowledge_path(
        platform_dir,
        message=f"Platform knowledge path 'fsq-tests/knowledge/{platform}' could not be resolved safely.",
        action="Fix or remove the invalid platform knowledge directory and retry.",
    )
    if not resolved_platform.is_relative_to(resolved_knowledge) or not resolved_platform.is_dir():
        raise ApplicationError(
            code=ApplicationErrorCode.CONFIGURATION_INVALID,
            category=ApplicationErrorCategory.CONFIGURATION,
            message=f"Platform knowledge path 'fsq-tests/knowledge/{platform}' must be a contained directory.",
            action="Fix or remove the invalid platform knowledge directory and retry.",
        )
    _copy_contained_knowledge_tree(resolved_platform, dest_root / platform, boundary_root=resolved_knowledge)


def _copy_contained_knowledge_tree(
    source_dir: Path,
    dest_dir: Path,
    *,
    boundary_root: Path,
    _visited: set[Path] | None = None,
) -> None:
    visited = _visited if _visited is not None else set()
    resolved_source = _safe_resolve_wsb_knowledge_path(
        source_dir,
        message="Project knowledge directory could not be resolved safely.",
        action="Remove invalid or circular symlinks under fsq-tests/knowledge and retry.",
    )
    if resolved_source in visited:
        return
    visited.add(resolved_source)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for current_root, dir_names, file_names in os.walk(source_dir, followlinks=False):
        current_path = Path(current_root)
        rel_dir = current_path.relative_to(source_dir)
        target_dir = dest_dir / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for dir_name in list(dir_names):
            candidate_dir = current_path / dir_name
            if candidate_dir.is_symlink():
                resolved_dir = _safe_resolve_wsb_knowledge_path(
                    candidate_dir,
                    message="Project knowledge symlink could not be resolved safely.",
                    action="Remove invalid or circular symlinks under fsq-tests/knowledge and retry.",
                )
                if not resolved_dir.is_relative_to(boundary_root):
                    raise ApplicationError(
                        code=ApplicationErrorCode.CONFIGURATION_INVALID,
                        category=ApplicationErrorCategory.CONFIGURATION,
                        message="Project knowledge symlink must not escape fsq-tests/knowledge.",
                        action="Remove escaping symlinks under fsq-tests/knowledge and retry.",
                    )
                dir_names.remove(dir_name)
                if resolved_dir.is_dir():
                    _copy_contained_knowledge_tree(resolved_dir, target_dir / dir_name, boundary_root=boundary_root, _visited=visited)
        for file_name in file_names:
            candidate_file = current_path / file_name
            resolved_file = _safe_resolve_wsb_knowledge_path(
                candidate_file,
                message="Project knowledge file symlink could not be resolved safely.",
                action="Remove invalid or circular symlinks under fsq-tests/knowledge and retry.",
            )
            if not resolved_file.is_relative_to(boundary_root):
                raise ApplicationError(
                    code=ApplicationErrorCode.CONFIGURATION_INVALID,
                    category=ApplicationErrorCategory.CONFIGURATION,
                    message="Project knowledge symlink must not escape fsq-tests/knowledge.",
                    action="Remove escaping symlinks under fsq-tests/knowledge and retry.",
                )
            if resolved_file.is_file():
                shutil.copyfile(resolved_file, target_dir / file_name)


def _stage_sandbox_files(
    *,
    staging_dir: Path,
    guest_cwd: str,
    guest_cli_args: Sequence[str],
    include_package_root: bool,
    python_base: Path | None = None,
    site_packages: Path | Sequence[Path] | None = None,
    external_case_files: Sequence[tuple[str, Path]] = (),
    expected_case_digests: Mapping[Path, str] | None = None,
    guest_out_dir: str = _GUEST_OUT_DIR,
    guest_snapshot: str = _GUEST_HOST_FSQ_SNAPSHOT,
    sandbox_reused: bool | None = None,
    knowledge_project_root: Path | None = None,
    lifecycle_project_root: Path | None = None,
) -> None:
    site_dirs = _normalize_site_packages_dirs(site_packages)
    guest_site_dirs = tuple(_guest_site_mount_path(idx) for idx in range(max(len(site_dirs), 1)))
    py_shim_dir = staging_dir / "py_shim"
    py_shim_dir.mkdir(parents=True, exist_ok=True)
    (py_shim_dir / "sitecustomize.py").write_text(_render_sitecustomize_source(guest_site_dirs=guest_site_dirs), encoding="utf-8")
    (staging_dir / "guest_bootstrap.py").write_text(_render_guest_bootstrap_source(guest_out_dir=guest_out_dir, guest_snapshot=guest_snapshot), encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("_wsb_guest.py"), staging_dir / "_run_job.py")
    (staging_dir / "command.json").write_text(
        json.dumps({"cwd": guest_cwd, "cli_args": list(guest_cli_args), "sandbox_reused": sandbox_reused}, ensure_ascii=False),
        encoding="utf-8",
    )
    # Target and Sandbox inputs were resolved on the host. Do not rediscover guest project defaults.
    (staging_dir / "fsq.yaml").write_text(_render_guest_project_config(lifecycle_project_root), encoding="utf-8")
    if knowledge_project_root is not None:
        _stage_explore_knowledge(staging_dir, project_root=knowledge_project_root)
    if lifecycle_project_root is not None:
        stage_project_lifecycle_assets(lifecycle_project_root, staging_dir)
    if external_case_files:
        case_src_dir = staging_dir / "case_src"
        case_src_dir.mkdir(parents=True, exist_ok=True)
        for guest_path, host_path in external_case_files:
            relative = PureWindowsPath(guest_path).relative_to(PureWindowsPath(guest_out_dir) / "case_src")
            expected_digest = expected_case_digests[host_path] if expected_case_digests is not None else None
            try:
                stage_case_tree(host_path, case_src_dir.joinpath(*relative.parts).parent, expected_case_sha256=expected_digest)
            except OSError as exc:
                raise ApplicationError(
                    code=ApplicationErrorCode.CASE_NOT_FOUND,
                    category=ApplicationErrorCategory.REQUEST_VALIDATION,
                    message=f"Unable to read Case file for Sandbox staging: {host_path}",
                    action="Verify the Case file exists and is readable, then retry.",
                ) from exc
    if sandbox_reused is not True:
        _stage_sandbox_runtime(staging_dir, python_base, site_packages)
    py_paths = [rf"{guest_out_dir}\py_shim"]
    if include_package_root:
        py_paths.append(_GUEST_PACKAGE_ROOT)
    for guest_site in guest_site_dirs:
        py_paths.extend(
            [
                guest_site,
                rf"{guest_site}\win32",
                rf"{guest_site}\win32\lib",
                rf"{guest_site}\Pythonwin",
            ]
        )
    path_entries = [
        rf"{_GUEST_OUT_DIR}\vc_dlls",
        _GUEST_PY_BASE,
        rf"{_GUEST_PY_BASE}\Scripts",
    ]
    for guest_site in guest_site_dirs:
        path_entries.extend(
            [
                rf"{guest_site}\pywin32_system32",
                rf"{guest_site}\win32",
                rf"{guest_site}\Pythonwin",
            ]
        )
    path_entries.append("%PATH%")
    user_lines = [
        "@echo off",
        "setlocal",
        'set "PYTHONUTF8=1"',
        'set "PYTHONIOENCODING=utf-8"',
        f'set "PYTHONPATH={";".join(py_paths)}"',
        f'set "PATH={";".join(path_entries)}"',
        rf"{_GUEST_PY_BASE}\python.exe {guest_out_dir}\guest_bootstrap.py > {guest_out_dir}\boot_stdout.log 2>&1",
    ]
    (staging_dir / "_user_run.cmd").write_bytes(("\r\n".join(user_lines) + "\r\n").encode("ascii"))


_WEBVIEW2_APP_ROOT = r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application"
_WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_WEBVIEW2_ALIGN_PS = (
    f"$r='{_WEBVIEW2_APP_ROOT}';"
    "$v=Get-ChildItem -LiteralPath $r -Directory -ErrorAction SilentlyContinue"
    "|Where-Object{$_.Name -match '^\\d+(\\.\\d+){1,3}$' -and (Test-Path -LiteralPath (Join-Path $_.FullName 'msedgewebview2.exe') -PathType Leaf)}"
    "|Sort-Object{[version]$_.Name} -Descending"
    "|Select-Object -First 1;"
    f"if($v){{$id='{_WEBVIEW2_CLIENT_GUID}';"
    "& reg.exe add ('HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\EdgeUpdate\\Clients\\'+$id) /v pv /t REG_SZ /d $v.Name /f|Out-Null;"
    "& reg.exe add ('HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\EdgeUpdate\\ClientState\\'+$id) /v pv /t REG_SZ /d $v.Name /f|Out-Null;"
    "& reg.exe add ('HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\EdgeUpdate\\ClientState\\'+$id) /v EBWebView /t REG_SZ /d $v.FullName /f|Out-Null}"
)


def _stage_sandbox_runtime(staging_dir: Path, python_base: Path | None, site_packages: Path | Sequence[Path] | None) -> None:
    vc_dll_dir = staging_dir / "vc_dlls"
    vc_dll_dir.mkdir(parents=True, exist_ok=True)
    _stage_runtime_dlls(vc_dll_dir=vc_dll_dir, python_base=python_base, site_packages=site_packages)
    setup_lines = [
        "@echo off",
        rf'if exist "{_GUEST_OUT_DIR}\vc_dlls\*.dll" (copy /Y "{_GUEST_OUT_DIR}\vc_dlls\*.dll" C:\Windows\System32\ >nul || exit /b 1)',
        f'if not exist "{_WEBVIEW2_APP_ROOT}" exit /b 0',
        f'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "{_WEBVIEW2_ALIGN_PS}" >nul 2>nul',
        "exit /b 0",
    ]
    (staging_dir / "_setup.cmd").write_bytes(("\r\n".join(setup_lines) + "\r\n").encode("ascii"))


def _start_sandbox_instance(wsb_executable: Path, *, mounts: Sequence[QuickTestSandboxMount] = ()) -> str:
    config_xml = render_wsb_config_xml(mounts)
    completed = _run_wsb_command(wsb_executable, ["start", "--config", config_xml, "--raw"], timeout=90.0)
    try:
        parsed = json.loads(completed.stdout or "")
        sandbox_id = parsed.get("Id") if isinstance(parsed, dict) else None
    except ValueError as exc:
        raise _sandbox_unavailable(
            "Windows Sandbox returned an unreadable startup response.",
            "Verify wsb.exe health and retry.",
            details={"stage": "start"},
        ) from exc
    if not isinstance(sandbox_id, str) or not sandbox_id.strip():
        raise _sandbox_unavailable(
            "Windows Sandbox did not return a valid environment ID.",
            "Verify Windows Sandbox is enabled and retry.",
            details={"stage": "start"},
        )
    return sandbox_id.strip()


def _read_guest_setup_stderr(staging_dir: Path, index: int, host_stderr: str) -> str:
    stderr_path = staging_dir / f"_setup_stderr_{index}.log"
    if stderr_path.is_file():
        text = stderr_path.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
    stdout_path = staging_dir / f"_setup_stdout_{index}.log"
    if stdout_path.is_file():
        text = stdout_path.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
    return host_stderr


def _parse_wsb_raw_exit_code(stdout: str | None) -> int | None:
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("ExitCode"), int) and not isinstance(parsed.get("ExitCode"), bool):
        return int(parsed["ExitCode"])
    return None


def _raise_sandbox_setup_failed(*, index: int, exit_code: int, stderr_raw: str) -> NoReturn:
    raise ApplicationError(
        code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
        category=ApplicationErrorCategory.UNAVAILABLE,
        message=f"Windows Sandbox setup command #{index + 1} failed with exit code {exit_code}.",
        action="Fix the failing sandbox.setup command and retry.",
        details={
            "stage": "sandbox_setup",
            "reason": "setup_failed",
            "command_index": index,
            "exit_code": exit_code,
            "stderr_excerpt": sanitize_setup_stderr(stderr_raw),
            **_exit_code_details("exec", exit_code),
        },
    )


def _write_sandbox_setup_command_script(staging_dir: Path, index: int, command: str) -> None:
    (staging_dir / f"_setup_inner_{index}.cmd").write_bytes(f"@echo off\r\n{command}\r\n".encode())
    wrapper_lines = [
        "@echo off",
        rf"cmd.exe /d /c {_GUEST_OUT_DIR}\_setup_inner_{index}.cmd 1>{_GUEST_OUT_DIR}\_setup_stdout_{index}.log 2>{_GUEST_OUT_DIR}\_setup_stderr_{index}.log",
        'set "__FSQ_RC=%ERRORLEVEL%"',
        rf"(echo(%__FSQ_RC%) 1>{_GUEST_OUT_DIR}\_setup_rc_{index}.tmp",
        rf"move /Y {_GUEST_OUT_DIR}\_setup_rc_{index}.tmp {_GUEST_OUT_DIR}\_setup_rc_{index}.txt 1>nul 2>nul",
        "exit /b %__FSQ_RC%",
    ]
    (staging_dir / f"_setup_cmd_{index}.cmd").write_bytes(("\r\n".join(wrapper_lines) + "\r\n").encode())


def _write_sandbox_setup_scripts(staging_dir: Path, commands: Sequence[str]) -> None:
    for index, command in enumerate(commands):
        _write_sandbox_setup_command_script(staging_dir, index, command)


def _run_sandbox_setup_commands(
    wsb_executable: Path,
    *,
    sandbox_id: str,
    commands: Sequence[str],
    timeout_seconds: int,
    staging_dir: Path | None = None,
    wait_for_guest_rc: bool | None = None,
) -> None:
    """Execute sandbox.setup commands sequentially inside the guest under a total timeout."""
    deadline = time.monotonic() + float(timeout_seconds)
    for index, command in enumerate(commands):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ApplicationError(
                code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                category=ApplicationErrorCategory.UNAVAILABLE,
                message=f"Windows Sandbox setup timed out after {timeout_seconds}s before command #{index + 1}.",
                action="Optimize sandbox.setup commands or increase sandbox.setup_timeout_seconds.",
                details={
                    "stage": "sandbox_setup",
                    "reason": "setup_timeout",
                    "command_index": index,
                    "timeout_seconds": timeout_seconds,
                },
            )
        if staging_dir is not None:
            for stale_name in (
                f"_setup_rc_{index}.txt",
                f"_setup_rc_{index}.tmp",
                f"_setup_stdout_{index}.log",
                f"_setup_stderr_{index}.log",
            ):
                stale_path = staging_dir / stale_name
                if stale_path.exists():
                    stale_path.unlink(missing_ok=True)
            inner_script = staging_dir / f"_setup_inner_{index}.cmd"
            wrapper_script = staging_dir / f"_setup_cmd_{index}.cmd"
            if not (inner_script.is_file() and wrapper_script.is_file()):
                _write_sandbox_setup_command_script(staging_dir, index, command)
            exec_cmd = [
                str(wsb_executable),
                "exec",
                "--id",
                sandbox_id,
                "-r",
                "ExistingLogin",
                "-c",
                rf"cmd.exe /d /c {_GUEST_OUT_DIR}\_setup_cmd_{index}.cmd",
                "--raw",
            ]
        else:
            exec_cmd = [str(wsb_executable), "exec", "--id", sandbox_id, "-r", "ExistingLogin", "-c", f"cmd.exe /c {command}", "--raw"]
        try:
            completed = subprocess.run(  # noqa: S603
                exec_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=remaining,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            stderr_raw = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            if staging_dir is not None:
                stderr_raw = _read_guest_setup_stderr(staging_dir, index, stderr_raw)
            raise ApplicationError(
                code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                category=ApplicationErrorCategory.UNAVAILABLE,
                message=f"Windows Sandbox setup command #{index + 1} timed out after {timeout_seconds}s.",
                action="Inspect the failing sandbox.setup command or increase sandbox.setup_timeout_seconds.",
                details={
                    "stage": "sandbox_setup",
                    "reason": "setup_timeout",
                    "command_index": index,
                    "timeout_seconds": timeout_seconds,
                    "stderr_excerpt": sanitize_setup_stderr(stderr_raw),
                },
            ) from exc
        except OSError as exc:
            raise ApplicationError(
                code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                category=ApplicationErrorCategory.UNAVAILABLE,
                message=f"Windows Sandbox setup command #{index + 1} could not be executed.",
                action="Verify wsb.exe availability and retry.",
                details={
                    "stage": "sandbox_setup",
                    "reason": "setup_exec_error",
                    "command_index": index,
                    "exception_type": type(exc).__name__,
                },
            ) from exc
        if completed.returncode != 0:
            stderr_raw = _read_guest_setup_stderr(staging_dir, index, completed.stderr or "") if staging_dir is not None else (completed.stderr or "")
            _raise_sandbox_setup_failed(index=index, exit_code=completed.returncode, stderr_raw=stderr_raw)
        raw_json_rc = _parse_wsb_raw_exit_code(completed.stdout)
        if raw_json_rc is not None:
            guest_rc = raw_json_rc
            if staging_dir is not None:
                rc_path = staging_dir / f"_setup_rc_{index}.txt"
                if raw_json_rc != 0 and getattr(subprocess.run, "__module__", "") == "subprocess":
                    flush_deadline = min(deadline, time.monotonic() + 0.5)
                    for _ in range(10):
                        if (_read_guest_setup_stderr(staging_dir, index, "") and rc_path.is_file()) or time.monotonic() >= flush_deadline:
                            break
                        time.sleep(0.05)
                if rc_path.is_file():
                    raw_rc = rc_path.read_text(encoding="utf-8", errors="replace").strip()
                    try:
                        guest_rc = int(raw_rc)
                    except ValueError:
                        guest_rc = raw_json_rc
            if guest_rc != 0:
                guest_stderr = _read_guest_setup_stderr(staging_dir, index, completed.stderr or "") if staging_dir is not None else (completed.stderr or "")
                _raise_sandbox_setup_failed(index=index, exit_code=guest_rc, stderr_raw=guest_stderr)
        elif staging_dir is not None:
            rc_path = staging_dir / f"_setup_rc_{index}.txt"
            should_poll = wait_for_guest_rc if wait_for_guest_rc is not None else (getattr(subprocess.run, "__module__", "") == "subprocess")
            if should_poll:
                while not rc_path.is_file():
                    if time.monotonic() >= deadline:
                        guest_stderr = _read_guest_setup_stderr(staging_dir, index, completed.stderr or "")
                        raise ApplicationError(
                            code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                            category=ApplicationErrorCategory.UNAVAILABLE,
                            message=f"Windows Sandbox setup command #{index + 1} timed out after {timeout_seconds}s.",
                            action="Inspect the failing sandbox.setup command or increase sandbox.setup_timeout_seconds.",
                            details={
                                "stage": "sandbox_setup",
                                "reason": "setup_timeout",
                                "command_index": index,
                                "timeout_seconds": timeout_seconds,
                                "stderr_excerpt": sanitize_setup_stderr(guest_stderr),
                            },
                        )
                    time.sleep(0.05)
            if rc_path.is_file():
                raw_rc = rc_path.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    guest_rc = int(raw_rc)
                except ValueError:
                    guest_rc = -1
                if guest_rc != 0:
                    guest_stderr = _read_guest_setup_stderr(staging_dir, index, completed.stderr or "")
                    _raise_sandbox_setup_failed(index=index, exit_code=guest_rc, stderr_raw=guest_stderr)


def strip_sandbox_paths_from_case_yaml(
    raw_yaml: str,
    *,
    guest_prefixes: Sequence[str] = (_GUEST_AUTO_APP_DIR, _GUEST_OUT_DIR, _GUEST_QUICK_TEST_ROOT),
) -> str:
    """Strip any guest sandbox paths from a recorded Case YAML header before host-side --save promotion."""
    docs = list(yaml.safe_load_all(raw_yaml))
    if not docs or not isinstance(docs[0], dict):
        return raw_yaml
    header = docs[0]
    normalized_prefixes = tuple(prefix.rstrip("\\/").casefold() for prefix in guest_prefixes if prefix)
    app_id = header.get("appId")
    if not isinstance(app_id, str):
        return raw_yaml
    lowered = app_id.replace("/", "\\").casefold()
    if not (any(lowered == p or lowered.startswith(p + "\\") for p in normalized_prefixes) or "\\" in app_id or ":" in app_id):
        return raw_yaml
    del header["appId"]
    return "---\n".join(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True) for doc in docs)


def _recover_sandbox_recorded_case(
    *,
    host_mount_root: Path,
    terminal_record: dict[str, object] | None,
    mounts: Sequence[QuickTestSandboxMount],
) -> SandboxRecoveredCandidate | None:
    if not isinstance(terminal_record, dict) or terminal_record.get("type") != "result":
        return None
    result_payload = terminal_record.get("result")
    if not isinstance(result_payload, dict) or result_payload.get("status") != "success":
        return None
    if result_payload.get("recording_draft") is True:
        return None
    candidate_raw = result_payload.get("candidate_case_path")
    if not isinstance(candidate_raw, str) or not candidate_raw.strip():
        return None
    candidate_path = Path(candidate_raw)
    run_id = result_payload.get("run_id")
    if not isinstance(run_id, str) or Path(run_id).name != run_id or run_id in {".", ".."}:
        return None
    run_root = host_mount_root / ".fsq" / "runs" / "windows" / run_id
    if candidate_path != run_root / "recorded.fsq.yaml":
        return None
    try:
        _safe_wsb_directory(candidate_path.parent)
        if not _is_regular_wsb_file(candidate_path):
            return None
        with candidate_path.open("rb") as candidate:
            raw = candidate.read(_MAX_RECOVERED_CASE_BYTES + 1)
        if len(raw) > _MAX_RECOVERED_CASE_BYTES:
            return None
        raw_text = raw.decode("utf-8")
    except (OSError, UnicodeError, ApplicationError):
        return None
    guest_prefixes = [_GUEST_AUTO_APP_DIR, _GUEST_OUT_DIR, _GUEST_QUICK_TEST_ROOT, *(m.guest for m in mounts)]
    try:
        cleaned_text = strip_sandbox_paths_from_case_yaml(raw_text, guest_prefixes=guest_prefixes)
    except yaml.YAMLError:
        return None  # The guest supplied an invalid recording; leave the evidence intact.
    cleaned = raw if cleaned_text == raw_text else cleaned_text.encode("utf-8")
    return SandboxRecoveredCandidate(candidate_path, cleaned, sha256(raw).hexdigest())


def _share_sandbox_folders(
    wsb_executable: Path,
    *,
    sandbox_id: str,
    staging_dir: Path,
    python_base: Path,
    site_packages: Path | Sequence[Path],
    package_root: Path | None,
    snapshot_fsq_dir: Path,
    host_mount_root: Path,
    guest_mount_root: str,
) -> None:
    site_dirs = _normalize_site_packages_dirs(site_packages)
    shares: list[tuple[Path, str, bool]] = [
        (staging_dir, _GUEST_OUT_DIR, True),
        (python_base, _GUEST_PY_BASE, False),
        *((site_dir, _guest_site_mount_path(idx), False) for idx, site_dir in enumerate(site_dirs)),
        (snapshot_fsq_dir, _GUEST_HOST_FSQ_SNAPSHOT, False),
        (host_mount_root, guest_mount_root, True),
    ]
    if package_root is not None:
        shares.append((package_root, _GUEST_PACKAGE_ROOT, False))
    for host_path, guest_path, writable in shares:
        _share_wsb_folder(wsb_executable, sandbox_id, host_path, guest_path, writable=writable)


def _share_wsb_folder(wsb_executable: Path, sandbox_id: str, host_path: Path, guest_path: str, *, writable: bool) -> None:
    cmd = ["share", "--id", sandbox_id, "-f", str(host_path), "-s", guest_path]
    if writable:
        cmd.append("--allow-write")
    cmd.append("--raw")
    _run_wsb_command(wsb_executable, cmd, timeout=30.0)


def _connect_and_background_sandbox_window(wsb_executable: Path, *, sandbox_id: str) -> subprocess.Popen[bytes]:
    saved_fg = _get_foreground_hwnd()
    try:
        proc = subprocess.Popen(  # noqa: S603
            [str(wsb_executable), "connect", "--id", sandbox_id],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise _sandbox_unavailable(
            "Failed to launch Windows Sandbox interactive session client.",
            "Ensure the Windows host has an unlocked interactive desktop session.",
            details={"stage": "connect"},
        ) from exc

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        hwnd = _find_sandbox_client_hwnd()
        if hwnd:
            _send_window_to_bottom_restore_foreground(hwnd, saved_fg)
            break
        if proc.poll() is not None and proc.returncode != 0:
            break
        time.sleep(0.25)
    return proc


def _wait_for_existing_login_session(wsb_executable: Path, *, sandbox_id: str) -> None:
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        completed = _run_wsb_command(
            wsb_executable,
            ["exec", "--id", sandbox_id, "-r", "ExistingLogin", "-c", "cmd.exe /c exit 0", "--raw"],
            timeout=15.0,
            check=False,
        )
        if completed.returncode == 0:
            return
        time.sleep(1.0)
    raise _sandbox_unavailable(
        "Windows Sandbox interactive user session (ExistingLogin) did not become ready.",
        "Ensure the host Windows desktop is unlocked (not on the Win+L lock screen or headless SSH) and retry.",
        details={"stage": "existing_login"},
    )


def _stop_sandbox_instance(wsb_executable: Path, sandbox_id: str) -> None:
    with contextlib.suppress(ApplicationError):
        _run_wsb_command(wsb_executable, ["stop", "--id", sandbox_id, "--raw"], timeout=30.0, check=False)
    completed = _run_wsb_command(wsb_executable, ["list", "--raw"], timeout=15.0, check=True)
    try:
        ids = _environment_ids(json.loads(completed.stdout or ""))
    except (ValueError, KeyError, TypeError) as exc:
        raise _sandbox_unavailable("Windows Sandbox shutdown could not be verified.", "Inspect `wsb list --raw` before retrying.", details={"stage": "stop"}) from exc
    if sandbox_id.casefold() in ids:
        raise _sandbox_unavailable("The disposable Windows Sandbox is still running.", "Close the Sandbox before retrying. FSQ retained staging.", details={"stage": "stop"})


def _is_safe_exception_type_name(exc_name: str) -> bool:
    if not exc_name or len(exc_name) > 128 or exc_name == "Traceback":
        return False
    parts = exc_name.split(".")
    return all(part.isidentifier() for part in parts) and (parts[-1].endswith(("Error", "Exception", "Exit", "Interrupt")) or exc_name in {"KeyboardInterrupt", "SystemExit", "GeneratorExit"})


def extract_safe_stderr_exception_type(stderr_text: str) -> str | None:
    for raw_line in reversed(stderr_text.splitlines()):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(("File ", "Traceback ")):
            continue
        candidate = stripped.split(":", 1)[0].strip()
        if _is_safe_exception_type_name(candidate):
            return candidate
    return None


def _extract_safe_exception_type(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        first_line = path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    token = first_line.split(":", 1)[0].strip()
    if _is_safe_exception_type_name(token):
        return token
    return None


def _has_nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _stream_and_collect_guest_result(
    *,
    staging_dir: Path,
    exec_proc: subprocess.Popen[bytes],
    host_mount_root: Path,
    guest_mount_root: str,
    extra_path_rebases: Sequence[tuple[str, Path]] = (),
    event_callback: Callable[[dict[str, object]], None] | None,
    cancel_check: Callable[[], bool] | None = None,
    cooperative_cancel: bool = False,
    timeout_seconds: float,
) -> tuple[int, dict[str, object] | None, str]:
    done_marker = staging_dir / "done.marker"
    stdout_path = staging_dir / "guest_stdout.jsonl"
    stderr_path = staging_dir / "guest_stderr.log"
    exit_code_path = staging_dir / "exit_code.txt"
    bootstrap_error_path = staging_dir / "bootstrap_error.txt"
    boot_stdout_path = staging_dir / "boot_stdout.log"

    read_offset = 0
    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending_fragment = ""
    terminal_record: dict[str, object] | None = None
    deadline = time.monotonic() + timeout_seconds
    rebases: tuple[tuple[str, Path], ...] = ((guest_mount_root, host_mount_root), *extra_path_rebases)

    def process_line(line: str) -> None:
        nonlocal terminal_record
        stripped = line.strip()
        if not stripped:
            return
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return
        if not isinstance(parsed, dict):
            return
        rebased: object = parsed
        for guest_prefix, host_target in rebases:
            rebased = _rebase_guest_paths(rebased, guest_mount_root=guest_prefix, host_mount_root=host_target)
        if not isinstance(rebased, dict):
            return
        if rebased.get("type") == "event":
            event_payload = rebased.get("event")
            if event_callback is not None and isinstance(event_payload, dict):
                event_callback(event_payload)
        elif rebased.get("type") in {"result", "error"}:
            terminal_record = rebased

    def drain_lines(*, flush_partial: bool = False) -> None:
        nonlocal read_offset, pending_fragment
        if stdout_path.is_file():
            try:
                with stdout_path.open("rb") as handle:
                    handle.seek(read_offset)
                    chunk = handle.read()
                    read_offset += len(chunk)
            except OSError:
                chunk = b""
            if chunk:
                pending_fragment += utf8_decoder.decode(chunk, final=False)
                lines = pending_fragment.splitlines(keepends=True)
                if lines and not lines[-1].endswith("\n"):
                    pending_fragment = lines.pop()
                else:
                    pending_fragment = ""
                for line in lines:
                    process_line(line)
        if flush_partial:
            pending_fragment += utf8_decoder.decode(b"", final=True)
            if pending_fragment:
                trailing = pending_fragment
                pending_fragment = ""
                process_line(trailing)

    cancel_deadline: float | None = None
    exec_rc: int | None = None

    def request_cancel() -> None:
        nonlocal cancel_deadline
        if cancel_deadline is None:
            (staging_dir / "cancel.marker").touch()
            cancel_deadline = time.monotonic() + 25.0

    while True:
        try:
            if exec_rc is not None or done_marker.is_file() or (cancel_deadline is not None and time.monotonic() >= cancel_deadline):
                drain_lines(flush_partial=True)
                break
            if cancel_deadline is None and cancel_check is not None and cancel_check():
                if not cooperative_cancel:
                    drain_lines(flush_partial=True)
                    return 130, terminal_record, ""
                request_cancel()
            if cancel_deadline is None and time.monotonic() > deadline:
                raise _sandbox_unavailable(
                    "Windows Sandbox guest execution timed out before completion.",
                    "Inspect the Run artifacts or retry with a narrower goal/Case.",
                    details={"stage": "guest_timeout"},
                )
            drain_lines()
            exec_rc = exec_proc.poll()
            time.sleep(0.5 if exec_rc is not None and not done_marker.is_file() else 0.25)
        except KeyboardInterrupt:
            if not cooperative_cancel:
                raise
            request_cancel()

    if not done_marker.is_file() and (cancel_deadline is None or not exit_code_path.is_file()):
        if cancel_deadline is not None and terminal_record is None:
            return 130, None, ""
        details: dict[str, object] = {
            "stage": "guest_exec",
            "exception_type": "SandboxGuestTerminatedError",
            "has_boot_stdout": _has_nonempty_file(boot_stdout_path),
            "has_guest_stderr": _has_nonempty_file(stderr_path),
        }
        completed_payload = terminal_record.get("result") if terminal_record is not None else None
        if isinstance(completed_payload, dict):
            details.update({key: value for key in ("run_id", "report_path", "status") if isinstance(value := completed_payload.get(key), str)})
        if isinstance(exec_rc, int) and not isinstance(exec_rc, bool):
            details.update(_exit_code_details("exec", exec_rc))
        bootstrap_exc_type = _extract_safe_exception_type(bootstrap_error_path)
        if not bootstrap_exc_type and boot_stdout_path.is_file():
            try:
                bootstrap_exc_type = extract_safe_stderr_exception_type(boot_stdout_path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                bootstrap_exc_type = None
        if bootstrap_exc_type:
            details["bootstrap_exception_type"] = bootstrap_exc_type
        if stderr_path.is_file():
            try:
                guest_exc_type = extract_safe_stderr_exception_type(stderr_path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                guest_exc_type = None
            if guest_exc_type:
                details["guest_exception_type"] = guest_exc_type
        raise ApplicationError(
            code=ApplicationErrorCode.INTERNAL_ERROR,
            category=ApplicationErrorCategory.INTERNAL,
            message="Windows Sandbox guest execution terminated unexpectedly before producing a completion marker.",
            action="Inspect Workspace Run artifacts and retry.",
            details=details,
        )

    stderr_text = ""
    if stderr_path.is_file():
        try:
            stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            stderr_text = ""

    exit_code = 5
    if exit_code_path.is_file():
        try:
            exit_code = int(exit_code_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            exit_code = 5

    return exit_code, terminal_record, stderr_text


def _rebase_guest_paths(value: object, *, guest_mount_root: str, host_mount_root: Path) -> object:
    if isinstance(value, str):
        return _rebase_path_string(value, guest_mount_root=guest_mount_root, host_mount_root=host_mount_root)
    if isinstance(value, list):
        return [_rebase_guest_paths(item, guest_mount_root=guest_mount_root, host_mount_root=host_mount_root) for item in value]
    if isinstance(value, dict):
        return {k: _rebase_guest_paths(v, guest_mount_root=guest_mount_root, host_mount_root=host_mount_root) for k, v in value.items()}
    return value


def _rebase_path_string(text: str, *, guest_mount_root: str, host_mount_root: Path) -> str:
    host_str = str(host_mount_root)
    guest_norm = guest_mount_root.rstrip("\\/")
    low_text = text.casefold()
    for sep, host_target in (("\\", host_str), ("/", host_mount_root.as_posix())):
        prefix = guest_norm.replace("\\", sep)
        low_prefix = prefix.casefold()
        if low_text == low_prefix:
            return host_target
        if low_text.startswith(low_prefix + sep):
            suffix = text[len(prefix) + 1 :]
            if sep == "/":
                return host_target + "/" + suffix
            return str(host_mount_root.joinpath(*PureWindowsPath(suffix).parts))
    return text


def _rebase_embedded_paths_in_text(text: str, *, path_rebases: Sequence[tuple[str, Path]], xml_escape: bool = False) -> str:
    """Rewrite guest mount prefixes in one pass so earlier replacements are never reprocessed."""
    replacements: dict[tuple[str, str], str] = {}
    branches: list[tuple[int, str, str]] = []
    for guest_mount_root, host_mount_root in path_rebases:
        host_str = str(host_mount_root)
        guest_norm = guest_mount_root.rstrip("\\/")
        if not guest_norm:
            continue
        for sep, host_target in (("\\", host_str), ("/", host_str.replace("\\", "/"))):
            prefix = guest_norm.replace("\\", sep)
            key = (prefix.casefold(), sep)
            if key in replacements:
                continue
            replacement = _xml_escape(host_target, {'"': "&quot;", "'": "&apos;"}) if xml_escape else host_target
            replacements[key] = replacement
            branch = re.escape(prefix) + r"(?=$|[" + re.escape(sep) + r"\s\"'<>,;:)\]])"
            branches.append((len(prefix), sep, branch))
    if not branches:
        return text
    # Longest prefix first so more specific guest mounts win over parent prefixes.
    branches.sort(key=lambda item: item[0], reverse=True)
    combined = re.compile("|".join(branch for _, _, branch in branches), re.IGNORECASE)

    def _replace(match: re.Match[str]) -> str:
        matched = match.group(0)
        sep = "/" if "/" in matched and "\\" not in matched else "\\"
        return replacements.get((matched.casefold(), sep)) or replacements.get((matched.casefold(), "/")) or matched

    return combined.sub(_replace, text)


def _copy_rebased_text_artifact(source: Path, destination: Path, *, path_rebases: Sequence[tuple[str, Path]], xml_escape: bool = False) -> None:
    raw = source.read_text(encoding="utf-8", errors="replace")
    rebased = _rebase_embedded_paths_in_text(raw, path_rebases=path_rebases, xml_escape=xml_escape)
    destination.write_text(rebased, encoding="utf-8")


def _copy_run_artifact(source: Path, destination: Path, path_rebases: Sequence[tuple[str, Path]], suite_result: dict[str, object] | None) -> None:
    if source.name in {
        "run.json",
        "report.json",
        "core-report.json",
        "report-fallback.json",
        "suite-result.json",
        "execution-result.json",
        "evidence-manifest.json",
        "recording.json",
        "case-suggestions.json",
    }:
        try:
            value = json.loads(source.read_text(encoding="utf-8"))
        except ValueError:
            pass  # Keep incomplete forensic artifacts intact.
        else:
            rebased = value
            for guest, host in path_rebases:
                rebased = _rebase_guest_paths(rebased, guest_mount_root=guest, host_mount_root=host)
            if source.name == "suite-result.json" and isinstance(rebased, dict):
                if rebased is value:
                    rebased = value.copy()
                _project_suite_exports(rebased, suite_result)
            if rebased != value:
                destination.write_text(json.dumps(rebased, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return
    elif source.name in {"report.html", "report.md", "core-report.md", "summary.md"}:
        _copy_rebased_text_artifact(source, destination, path_rebases=path_rebases, xml_escape=source.suffix == ".html")
        return
    shutil.copy2(source, destination)


def _is_subpath(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    else:
        return True


def _get_foreground_hwnd() -> int:
    if os.name != "nt":
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return 0


def _sandbox_client_target_rect() -> tuple[int, int, int, int]:
    if os.name != "nt":
        return 0, 0, _WSB_DEFAULT_WINDOW_WIDTH, _WSB_DEFAULT_WINDOW_HEIGHT
    try:
        from ctypes import wintypes

        work_area = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(work_area), 0):
            work_width = int(work_area.right - work_area.left)
            work_height = int(work_area.bottom - work_area.top)
            if work_width > 0 and work_height > 0:
                return (
                    int(work_area.left),
                    int(work_area.top),
                    min(_WSB_DEFAULT_WINDOW_WIDTH, work_width),
                    min(_WSB_DEFAULT_WINDOW_HEIGHT, work_height),
                )
    except Exception:  # noqa: BLE001, S110
        pass
    return 0, 0, _WSB_DEFAULT_WINDOW_WIDTH, _WSB_DEFAULT_WINDOW_HEIGHT


def _is_hung_window(user32: object, hwnd: int) -> bool:
    is_hung = getattr(user32, "IsHungAppWindow", None)
    if not callable(is_hung):
        return False
    try:
        return bool(is_hung(hwnd))
    except Exception:  # noqa: BLE001
        return False


def _send_window_to_bottom_restore_foreground(hwnd: int, saved_fg: int) -> None:
    if os.name != "nt" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32
        if _is_hung_window(user32, hwnd):
            return
        left, top, width, height = _sandbox_client_target_rect()
        user32.SetWindowPos(hwnd, _HWND_BOTTOM, left, top, width, height, _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS)
        if saved_fg and saved_fg != hwnd and not _is_hung_window(user32, saved_fg):
            user32.SetForegroundWindow(saved_fg)
    except Exception:  # noqa: BLE001, S110
        pass


def _minimize_sandbox_client_window() -> None:
    if os.name != "nt":
        return
    try:
        hwnd = _find_sandbox_client_hwnd()
        if hwnd:
            user32 = ctypes.windll.user32
            if _is_hung_window(user32, hwnd):
                return
            show_async = getattr(user32, "ShowWindowAsync", None)
            if callable(show_async):
                show_async(hwnd, _SW_SHOWMINNOACTIVE)
            else:
                user32.ShowWindow(hwnd, _SW_SHOWMINNOACTIVE)
    except Exception:  # noqa: BLE001, S110
        pass


def _find_sandbox_client_hwnd(*, exclude_pids: set[int] | None = None) -> int:
    if os.name != "nt":
        return 0
    target_pids = _find_sandbox_client_pids()
    if exclude_pids:
        target_pids = target_pids - exclude_pids
    if not target_pids:
        return 0
    found_hwnd = 0
    try:
        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd: int, _lparam: int) -> bool:
            nonlocal found_hwnd
            if not hwnd or not user32.IsWindowVisible(hwnd):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) in target_pids:
                if _is_hung_window(user32, int(hwnd)):
                    return True
                found_hwnd = int(hwnd)
                return False
            return True

        user32.EnumWindows(enum_proc_type(callback), 0)
    except Exception:  # noqa: BLE001
        return 0
    return found_hwnd


def _find_sandbox_client_pids() -> set[int]:
    pids: set[int] = set()
    for image_name in _SANDBOX_CLIENT_PROCESS_NAMES:
        try:
            completed = subprocess.run(  # noqa: S603
                ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],  # noqa: S607
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in (completed.stdout or "").splitlines():
            parts = [part.strip().strip('"') for part in line.split(",")]
            if len(parts) >= 2 and parts[0].casefold() == image_name.casefold() and parts[1].isdigit():
                pids.add(int(parts[1]))
    return pids


__all__ = [
    "SandboxCommandSpec",
    "SandboxExecutionOutcome",
    "SandboxRecoveredCandidate",
    "_is_windows_preset_id",
    "describe_windows_exit_code",
    "ensure_sandbox_platform_supported",
    "execute_in_windows_sandbox",
    "extract_safe_stderr_exception_type",
    "resolve_wsb_effective_app",
]
