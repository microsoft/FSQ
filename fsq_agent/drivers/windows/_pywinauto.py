# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import ntpath
import os
import re
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import cache
from itertools import pairwise
from math import ceil, hypot, isfinite
from pathlib import Path
from types import FrameType
from typing import Any, TypeVar
from urllib.parse import quote
from xml.etree import ElementTree

from pydantic import BaseModel

from fsq_agent.config import merge_launch_args
from fsq_agent.drivers._ai_assertion import AIAssertionBackendToolMixin
from fsq_agent.drivers._capabilities import _windows_driver_tool
from fsq_agent.drivers._color_sample import LocalColorSampleError, _sample_local_png_color
from fsq_agent.drivers._host_visual_inspection import _run_host_visual_inspection
from fsq_agent.drivers._tree_compaction import (
    DEFAULT_SNAPSHOT_TEXT_LIMIT_CHARS,
    TreeCompactionPolicy,
    build_compacted_envelope,
    compact_xml_element_tree,
    empty_compacted_envelope,
    sanitize_xml_tag,
    unparsed_fallback_envelope,
)
from fsq_agent.models import (
    ConfigurationError,
    ExternalPopupRule,
    ExternalPopupSettings,
    SampleColorParams,
    WindowsAnchor,
    WindowsAssertElementsOrderParams,
    WindowsAssertNotVisibleParams,
    WindowsAssertStateParams,
    WindowsAssertVisibleParams,
    WindowsAssertWithAIParams,
    WindowsClickOnParams,
    WindowsDoubleClickOnParams,
    WindowsDragToParams,
    WindowsHoverOnParams,
    WindowsInspectElementParams,
    WindowsInspectWithAIParams,
    WindowsKillAppParams,
    WindowsLaunchAppParams,
    WindowsPressKeyParams,
    WindowsRightClickOnParams,
    WindowsScrollOnParams,
    WindowsTypeTextParams,
    WindowsUiSnapshotParams,
)

DEFAULT_WINDOWS_WAIT_TIMEOUT_SECONDS = 10.0
WINDOW_READY_TIMEOUT_SECONDS = 90.0
WINDOW_READY_TIMEOUT_ENV_VAR = "FSQ_WINDOWS_LAUNCH_TIMEOUT_SECONDS"
_MIN_WINDOW_READY_TIMEOUT_SECONDS = 1.0
_MAX_WINDOW_READY_TIMEOUT_SECONDS = 300.0
_MAX_DIAGNOSTIC_PIDS = 16
WINDOW_LAUNCH_WAIT_FOR = "exists visible enabled"


def _resolve_window_ready_timeout_seconds() -> float:
    raw = os.environ.get(WINDOW_READY_TIMEOUT_ENV_VAR)
    if raw is not None:
        text = raw.strip()
        if text:
            try:
                parsed = float(text)
            except ValueError:
                parsed = None
            if parsed is not None and isfinite(parsed) and parsed > 0:
                return min(_MAX_WINDOW_READY_TIMEOUT_SECONDS, max(_MIN_WINDOW_READY_TIMEOUT_SECONDS, parsed))
    return WINDOW_READY_TIMEOUT_SECONDS


_WINDOW_READY_POLL_SECONDS = 0.200
_STILL_ACTIVE_EXIT_CODE = 259
_BORROWED_REUSE_HANDOFF_GRACE_SECONDS = 2.0
_FOREGROUND_WAIT_SECONDS = 0.750
_FOREGROUND_POLL_SECONDS = 0.010
_FOREGROUND_ERROR = "Could not verify the Windows target or an owned popup as the foreground window (hwnd={hwnd})."
_LOCATOR_LOOKUP_TIMEOUT_SECONDS = 8.0
_LOCATOR_LOOKUP_POLL_SECONDS = 0.150
_ASSERT_ELEMENTS_ORDER_WAIT_SECONDS = 3.0
_UIA_TRANSIENT_RETRY_MAX_ATTEMPTS = 3
_UIA_TRANSIENT_RETRY_MAX_SECONDS = 1.5
_UIA_TRANSIENT_RETRY_POLL_SECONDS = 0.100
_BROWSER_EXECUTABLES = frozenset({"msedge.exe", "chrome.exe"})
_CHROMIUM_BROWSER_BASENAMES = frozenset(
    {
        "msedge.exe",
        "chrome.exe",
        "chromium.exe",
        "brave.exe",
        "msedge",
        "chrome",
        "chromium",
        "brave",
    }
)
_BROWSER_POST_LAUNCH_SETTLE_SECONDS = 1.5
_TYPE_TEXT_CLEAR_SETTLE_SECONDS = 0.050
_BOUNDS_SETTLE_INTERVAL_SECONDS = 0.100
_BOUNDS_SETTLE_TIMEOUT_SECONDS = 0.500
_BOUNDS_SETTLE_MAX_POLLS = 5
_DWMWA_CLOAKED = 14
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79
_MAX_COMPOSITE_CANVAS_SIDE = 16_384
_MAX_COMPOSITE_CANVAS_PIXELS = 64_000_000
_PYWINAUTO_TYPE_KEYS_SPECIAL_RE = re.compile(r"([+^%~(){}])")
_EXTERNAL_POPUP_DENY_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})


def _escape_pywinauto_literal_text(text: str) -> str:
    return _PYWINAUTO_TYPE_KEYS_SPECIAL_RE.sub(r"{\1}", text)


_TRANSIENT_UIA_COM_HRESULTS = frozenset(
    {
        0x80040201,  # UIA_E_ELEMENTNOTAVAILABLE
        0x80131509,  # COR_E_INVALIDOPERATION (transient UIA tree refresh)
        0x80010001,  # RPC_E_CALL_REJECTED
        0x8001010A,  # RPC_E_SERVERCALL_RETRYLATER
        0x80070578,  # HRESULT_FROM_WIN32(ERROR_INVALID_WINDOW_HANDLE)
    }
)
UI_SNAPSHOT_MAX_DEPTH = 48
UI_SNAPSHOT_MAX_NODES = 2500
UI_SNAPSHOT_MAX_CHILDREN = 250
UI_SNAPSHOT_MAX_XML_CHARS = 80_000
_CHILDREN_FALLBACK_MAX_DEPTH = UI_SNAPSHOT_MAX_DEPTH
_CHILDREN_FALLBACK_MAX_NODES = UI_SNAPSHOT_MAX_NODES
_CHILDREN_FALLBACK_MAX_CHILDREN = UI_SNAPSHOT_MAX_CHILDREN
WINDOWS_COMPACT_DEPTH_STEPDOWNS = (24, 16, 12, 8, 6)
WINDOWS_COMPACT_SIBLING_STEPDOWNS = (None, 120, 60, 30, 15)
MOUSE_DRAG_STEP_PIXELS = 15
SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
SMTO_ERRORONEXIT = 0x0020
GW_OWNER = 4
_SYSTEM_MENU_WINDOW_CLASS = "#32768"
_MIN_HIDDEN_OWNER_WIDGET_EXTENT = 32
_SYSTEM_MENU_HOVER_SETTLE_SECONDS = 0.05
_RIGHT_CLICK_HOVER_SETTLE_SECONDS = 0.05
_HOVER_APPROACH_OFFSET_PX = 2
_HOVER_APPROACH_SETTLE_SECONDS = 0.03
_ERROR_INVALID_WINDOW_HANDLE = 1400
PW_RENDERFULLCONTENT = 0x00000002
BI_RGB = 0
DIB_RGB_COLORS = 0
WINDOWS_INTERACTIVE_CONTROL_TYPES = frozenset(
    {
        "Button",
        "CheckBox",
        "ComboBox",
        "DataItem",
        "Document",
        "Edit",
        "Hyperlink",
        "ListItem",
        "MenuItem",
        "PasswordBox",
        "RadioButton",
        "ScrollBar",
        "Slider",
        "Spinner",
        "SplitButton",
        "TabItem",
        "TreeItem",
    }
)


def _is_windows_password_tag_or_attrs(tag: str, attribs: Any) -> bool:
    if tag == "PasswordBox" or attribs.get("control_type") == "PasswordBox":
        return True
    if str(attribs.get("_secure", "")).lower() == "true":
        return True
    return "password" in str(attribs.get("class_name", "")).lower()


WINDOWS_SNAPSHOT_POLICY = TreeCompactionPolicy(
    empty_root_tag="Window",
    interactive_tags=WINDOWS_INTERACTIVE_CONTROL_TYPES,
    identity_attribute_keys=frozenset({"automation_id", "title", "value"}),
    semantic_attribute_keys=frozenset({"automation_id", "title", "value", "control_type"}),
    text_attribute_keys=frozenset({"title", "value"}),
    state_defaults={
        "enabled": "true",
        "visible": "true",
        "selected": "false",
        "checked": "false",
        "focused": "false",
    },
    text_limit_chars=DEFAULT_SNAPSHOT_TEXT_LIMIT_CHARS,
    secure_tag_predicate=_is_windows_password_tag_or_attrs,
)
_T = TypeVar("_T")
_WindowRect = tuple[int, int, int, int]
_HOST_FRAME_EXECUTABLE = "applicationframehost.exe"
_UWP_CORE_WINDOW_CLASS = "windows.ui.core.corewindow"


class _PopupWindowDisappearedError(RuntimeError):
    """A popup vanished during the Win32 owner lookup without a native error code."""


def _is_transient_uia_com_error(exc: BaseException) -> bool:
    exc_type = type(exc)
    exc_name = exc_type.__name__
    exc_module = getattr(exc_type, "__module__", "")
    if exc_name == "COMError" and (exc_module.startswith("comtypes") or exc_module == "_ctypes"):
        hresult = getattr(exc, "hresult", None)
        return isinstance(hresult, int) and (hresult & 0xFFFFFFFF) in _TRANSIENT_UIA_COM_HRESULTS
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) == _ERROR_INVALID_WINDOW_HANDLE:
        return True
    return exc_module.startswith("pywinauto.") and exc_name in {"ElementNotFoundError", "TimeoutError"}


def _probe_foreground_diagnostic(probe: Callable[..., _T], *args: Any) -> _T | None:
    with suppress(Exception):
        return probe(*args)
    return None


def _focus_request_outcome(set_focus: Callable[[], object]) -> str:
    if getattr(set_focus, "__module__", None) != "pywinauto.controls.uiawrapper":
        set_focus()
        return "not_raised"

    focus_code = getattr(set_focus, "__code__", None)
    if focus_code is None or sys.getprofile() is not None:
        set_focus()
        return "not_observed"

    # Pinned UIA set_focus turns COMError into a direct warnings.warn call. Observe
    # that call on this thread without reading its text or changing global warning policy.
    warned = False

    def _observe_warning(frame: FrameType, event: str, arg: object) -> None:
        nonlocal warned
        if event == "c_call" and arg is warnings.warn and frame.f_code is focus_code:
            warned = True

    try:
        sys.setprofile(_observe_warning)
    except Exception:  # noqa: BLE001 - a runtime audit hook can deny profiling; still request focus.
        set_focus()
        return "not_observed"
    try:
        set_focus()
    finally:
        # Always disarm the observer, including when a runtime audit hook denies removal.
        focus_code = None
        if sys.getprofile() is _observe_warning:
            with suppress(Exception):
                sys.setprofile(None)
    return "warning" if warned else "not_raised"


def _normalize_windows_executable_path(raw_path: str) -> str:
    expanded = ntpath.expandvars(raw_path.strip().strip('"'))
    if os.name == "nt":
        with suppress(OSError):
            expanded = os.path.realpath(expanded)
    return ntpath.normpath(expanded.replace("/", "\\")).casefold()


def _is_chromium_browser_executable(app_path: str) -> bool:
    basename = app_path.strip().strip('"').replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return basename in _CHROMIUM_BROWSER_BASENAMES


def _has_explicit_user_data_dir(launch_args: Sequence[str]) -> bool:
    for raw_arg in launch_args:
        if not isinstance(raw_arg, str):
            continue
        normalized_arg = raw_arg.strip().strip('"').casefold()
        if normalized_arg == "--user-data-dir" or normalized_arg.startswith("--user-data-dir="):
            return True
    return False


def _prepare_chromium_isolated_profile_downloads(profile_dir: Path) -> Path:
    """Provision a per-case Downloads directory and Default/Preferences inside an isolated Chromium profile."""
    downloads_dir = profile_dir / "Downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    preferences_path = default_dir / "Preferences"
    prefs: dict[str, Any] = {}
    if preferences_path.exists():
        try:
            raw = preferences_path.read_text(encoding="utf-8")
        except OSError:
            return downloads_dir
        if raw.strip():
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                return downloads_dir
            if not isinstance(parsed, dict):
                return downloads_dir
            prefs = parsed

    downloads_dir_str = str(downloads_dir)
    download_prefs = prefs.get("download")
    if not isinstance(download_prefs, dict):
        download_prefs = {}
        prefs["download"] = download_prefs
    download_prefs.setdefault("default_directory", downloads_dir_str)
    download_prefs.setdefault("directory_upgrade", True)
    download_prefs.setdefault("prompt_for_download", False)

    savefile_prefs = prefs.get("savefile")
    if not isinstance(savefile_prefs, dict):
        savefile_prefs = {}
        prefs["savefile"] = savefile_prefs
    savefile_prefs.setdefault("default_directory", downloads_dir_str)

    serialized = json.dumps(prefs, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".Preferences.", suffix=".tmp", dir=default_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        tmp_path.replace(preferences_path)
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return downloads_dir


def _parse_launch_window_isolation_flags(launch_args: list[str]) -> tuple[bool, bool]:
    requires_new_window = False
    requires_isolated_profile = False
    for raw_arg in launch_args:
        if not isinstance(raw_arg, str):
            continue
        normalized_arg = raw_arg.strip().strip('"').casefold()
        if normalized_arg == "--new-window" or normalized_arg.startswith("--new-window="):
            requires_new_window = True
        elif normalized_arg == "--user-data-dir" or normalized_arg.startswith("--user-data-dir="):
            requires_new_window = True
            requires_isolated_profile = True
    return requires_new_window, requires_isolated_profile


@cache
def _get_window_api() -> Any:
    import ctypes
    from ctypes import wintypes

    get_window = ctypes.WinDLL("user32", use_last_error=True).GetWindow
    get_window.argtypes = [wintypes.HWND, wintypes.UINT]
    get_window.restype = wintypes.HWND
    return get_window


@cache
def _get_send_message_api() -> Any:
    import ctypes
    from ctypes import wintypes

    send_message = ctypes.WinDLL("user32", use_last_error=True).SendMessageW
    send_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send_message.restype = wintypes.LPARAM  # LRESULT is the same signed pointer-width integer.
    return send_message


class PywinautoWindowsDriver(AIAssertionBackendToolMixin):
    backend = "pywinauto"

    def __init__(
        self,
        *,
        app_path: str | Path | None = None,
        backend_kind: str = "uia",
        window_title_re: str | None = None,
        launch_args: list[str] | None = None,
        external_popups: ExternalPopupSettings | None = None,
        case_profile_dir: str | Path | None = None,
    ) -> None:
        raw_app_path = str(app_path).strip() if app_path is not None else ""
        self.app_path = raw_app_path or None
        self.backend_kind = backend_kind
        self.window_title_re = window_title_re.strip() if isinstance(window_title_re, str) and window_title_re.strip() else None
        self.launch_args = list(launch_args) if launch_args else []
        self._hook_launch_args: list[str] = []
        self._case_profile_dir: Path | None = Path(case_profile_dir) if case_profile_dir is not None else None
        self.external_popups: ExternalPopupSettings = external_popups if external_popups is not None else ExternalPopupSettings()
        self._compiled_external_popup_rules: tuple[tuple[ExternalPopupRule, re.Pattern[str] | None], ...] = tuple(
            (rule, re.compile(rule.title_re) if rule.title_re is not None else None) for rule in self.external_popups.resolved_rules()
        )
        self._app: object | None = None
        self._launched: bool = False
        self._launched_pid: int | None = None
        self._launched_at: float | None = None
        self._bound_handle: int | None = None
        self._set_focus_error = "not_called"
        self._action_set_focus_attempted = False
        self._action_pre_dispatch_recovered = False
        self._observed_foreground_hwnd: int | None = None
        self._pre_existing_handles: set[int] = set()
        self._pre_existing_visible_non_iconic_handles: set[int] = set()
        self._pre_existing_pids: set[int] = set()
        self._pre_existing_all_pids: set[int] = set()
        self._requires_new_window: bool = False
        self._requires_isolated_profile: bool = False
        self._session_binding_mode: str | None = None
        self._borrowed_single_window_handle: int | None = None
        self._owns_process: bool = False
        self._snapshot_secret_values: tuple[str, ...] = ()
        self._scan_target_disabled_cache: dict[tuple[int, int], bool] | None = None
        self._executor: ThreadPoolExecutor | None = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fsq-pywinauto")

    def configure_snapshot_redaction(self, private_values: tuple[str, ...]) -> None:
        self._snapshot_secret_values = private_values

    def configure_case_profile_dir(self, profile_dir: str | Path | None) -> None:
        self._case_profile_dir = Path(profile_dir) if profile_dir is not None else None

    def configure_hook_launch_args(self, launch_args: Sequence[str] | None) -> None:
        self._hook_launch_args = list(launch_args) if launch_args else []

    def context(self) -> dict[str, object]:
        return self._run_sync(self._context_payload)

    def _context_payload(self) -> dict[str, object]:
        return {
            "session_id": f"pywinauto:{self.backend_kind}",
            "current_url": None,
            "screen_size": self._window_size(),
            "metadata": {
                "backend": self.backend,
                "backend_kind": self.backend_kind,
                "app_path_configured": self.app_path is not None,
                "window_title_re_configured": self.window_title_re is not None,
                "app_launched": self._launched or (self.app_path is None and self.window_title_re is not None),
            },
        }

    @_windows_driver_tool(
        "launchApp",
        description="Launch the configured Windows desktop application.",
    )
    def launch_app(self, params: WindowsLaunchAppParams) -> dict[str, object]:
        return self._run_sync(lambda: self._launch_app(params))

    def _launch_app(self, params: WindowsLaunchAppParams) -> dict[str, object]:
        app_path = self.app_path
        if not app_path:
            return self._failed("configuration_error", "Windows app path is not configured.")
        if self._launched:
            self._cleanup_owned_target()
        application_cls = self._application_cls()
        target_norm = _normalize_windows_executable_path(app_path)
        pre_all_handles, pre_visible_non_iconic_handles, pre_matching_pids, pre_all_pids = self._snapshot_pre_launch_state(target_norm)
        launch_args = merge_launch_args(
            self.launch_args,
            self._hook_launch_args or None,
            params.extra_args or None,
        )
        if self._case_profile_dir is not None and _is_chromium_browser_executable(app_path) and not _has_explicit_user_data_dir(launch_args):
            _prepare_chromium_isolated_profile_downloads(self._case_profile_dir)
            launch_args = [f"--user-data-dir={self._case_profile_dir}", *launch_args]
        requires_new_window, requires_isolated_profile = _parse_launch_window_isolation_flags(launch_args)
        cmd = subprocess.list2cmdline([app_path, *launch_args])
        started = application_cls(backend=self.backend_kind).start(cmd)
        started_pid = getattr(started, "process", None)
        self._app = started
        self._launched = True
        self._launched_pid = started_pid if isinstance(started_pid, int) else None
        self._launched_at = time.monotonic()
        self._bound_handle = None
        self._pre_existing_handles = pre_all_handles
        self._pre_existing_visible_non_iconic_handles = pre_visible_non_iconic_handles
        self._pre_existing_pids = pre_matching_pids
        self._pre_existing_all_pids = pre_all_pids
        self._requires_new_window = requires_new_window
        self._requires_isolated_profile = requires_isolated_profile
        self._session_binding_mode = None
        self._borrowed_single_window_handle = None
        self._owns_process = len(pre_matching_pids) == 0
        try:
            window = self._resolve_main_window(wait=True, wait_for=WINDOW_LAUNCH_WAIT_FOR)
            self._ensure_window_foreground(window)
            self._settle_browser_after_launch(target_norm)
        except BaseException:
            with suppress(Exception):
                self._cleanup_owned_target()
            raise
        return self._passed({"app_path": app_path, "launch_args": launch_args, "window_title_re": self.window_title_re})

    def _settle_browser_after_launch(self, target_norm: str) -> None:
        if not self._owns_process or _BROWSER_POST_LAUNCH_SETTLE_SECONDS <= 0:
            return
        basename = target_norm.rsplit("\\", 1)[-1].rsplit("/", 1)[-1].lower()
        if basename not in _BROWSER_EXECUTABLES:
            return
        if self._bound_handle is not None and self._is_win32_window_visible(self._bound_handle):
            time.sleep(_BROWSER_POST_LAUNCH_SETTLE_SECONDS)

    def _resolve_main_window(self, *, wait: bool = False, wait_for: str = "exists visible") -> object:
        application_cls = self._application_cls()
        timeout_seconds = _resolve_window_ready_timeout_seconds() if wait else None
        deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None
        while True:
            try:
                connected, window, handle, owns_process = self._select_target_window(
                    application_cls,
                    wait_for=wait_for,
                )
            except Exception as exc:
                details = f"app_path={self.app_path!r}, title_re={self.window_title_re!r}, wait_for={wait_for!r}, backend={self.backend_kind!r}; last error: {exc}"
                if deadline is None or timeout_seconds is None:
                    raise RuntimeError(f"Failed to resolve Windows main window ({details})") from exc
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    diagnostics = self._format_launch_timeout_diagnostics()
                    raise TimeoutError(f"Timed out after {timeout_seconds:.1f} seconds resolving Windows main window ({details}{diagnostics})") from exc
                time.sleep(min(remaining, _WINDOW_READY_POLL_SECONDS))
                if time.monotonic() >= deadline:
                    diagnostics = self._format_launch_timeout_diagnostics()
                    raise TimeoutError(f"Timed out after {timeout_seconds:.1f} seconds resolving Windows main window ({details}{diagnostics})") from exc
            else:
                self._app = connected
                if handle is not None:
                    self._bound_handle = handle
                if owns_process is False:
                    self._owns_process = False
                return window

    def _format_launch_timeout_diagnostics(self) -> str:
        if not self.app_path:
            return ""
        try:
            target_norm = _normalize_windows_executable_path(self.app_path)
            started_pid = self._launched_pid
            if started_pid is None or started_pid <= 0:
                liveness = "unknown"
            else:
                try:
                    liveness = "exited" if self._is_launched_process_exited() else "alive"
                except Exception:  # noqa: BLE001 - diagnostics must never mask TimeoutError.
                    liveness = "unknown"

            path_cache: dict[int, str | None] = {}

            def _cached_process_path(pid: int) -> str | None:
                if pid not in path_cache:
                    path_cache[pid] = self._safe_normalized_process_path(pid)
                return path_cache[pid]

            matched_pids: set[int] = set()
            try:
                for pid in self._list_process_ids():
                    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and _cached_process_path(pid) == target_norm:
                        matched_pids.add(pid)
                sorted_pids = sorted(matched_pids)
                if len(sorted_pids) > _MAX_DIAGNOSTIC_PIDS:
                    shown = ", ".join(str(pid) for pid in sorted_pids[:_MAX_DIAGNOSTIC_PIDS])
                    pids_text = f"[{shown}, ... (+{len(sorted_pids) - _MAX_DIAGNOSTIC_PIDS} more)]"
                else:
                    pids_text = f"{sorted_pids}"
            except Exception:  # noqa: BLE001 - diagnostics must never mask TimeoutError.
                pids_text = "unavailable"

            try:
                visible = 0
                hidden = 0
                minimized = 0
                seen_handles: set[int] = set()
                for elem in self._list_top_windows(visible_only=False):
                    hwnd = getattr(elem, "handle", None)
                    has_hwnd = isinstance(hwnd, int) and not isinstance(hwnd, bool) and hwnd > 0
                    if has_hwnd:
                        if hwnd in seen_handles:
                            continue
                        seen_handles.add(hwnd)
                    raw_pid = getattr(elem, "process_id", None)
                    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
                        continue
                    pid = raw_pid
                    is_target = (started_pid is not None and started_pid > 0 and pid == started_pid) or pid in matched_pids or _cached_process_path(pid) == target_norm
                    if not is_target:
                        continue
                    if has_hwnd and self._is_window_iconic(hwnd):
                        minimized += 1
                    elif has_hwnd:
                        if self._is_window_visible_and_non_iconic(elem, hwnd):
                            visible += 1
                        else:
                            hidden += 1
                    else:
                        elem_visible = getattr(elem, "visible", None)
                        if callable(elem_visible):
                            elem_visible = self._safe_call(elem_visible)
                        if elem_visible is True:
                            visible += 1
                        else:
                            hidden += 1
                windows_text = f"windows(visible={visible}, hidden={hidden}, minimized={minimized})"
            except Exception:  # noqa: BLE001 - diagnostics must never mask TimeoutError.
                windows_text = "windows=unavailable"
        except Exception:  # noqa: BLE001 - diagnostics must never mask TimeoutError.
            return ""
        else:
            return f"; diagnostics: started_pid={started_pid} ({liveness}), matching_pids={pids_text}, {windows_text}"

    def has_active_target_window(self) -> bool:
        return self._run_sync(self._has_active_target_window)

    def _has_active_target_window(self) -> bool:
        if self.app_path and not self._launched:
            return False
        try:
            self._resolve_main_window(wait=False)
        except (LookupError, RuntimeError):
            return False
        return True

    def _select_target_window(
        self,
        application_cls: Any,
        *,
        wait_for: str,
    ) -> tuple[object, object, int | None, bool | None]:
        if self.app_path:
            if not self._launched:
                raise LookupError("Configured Windows application has not been launched.")
            if self._bound_handle is not None:
                rebound = self._try_connect_window_handle(application_cls, self._bound_handle, wait_for=wait_for)
                if rebound is not None:
                    return rebound[0], rebound[1], self._bound_handle, None
                self._bound_handle = None
            target_norm = _normalize_windows_executable_path(self.app_path)
            new_direct_candidates, restored_pre_existing_candidates, host_frame_candidates, has_hidden_post_launch_candidates = self._enumerate_launch_window_candidates(target_norm)
            verified_host_frames = [] if new_direct_candidates else self._resolve_verified_host_frame_candidates(host_frame_candidates, target_norm)
            has_post_launch_candidates = bool(new_direct_candidates or verified_host_frames or has_hidden_post_launch_candidates)

            if new_direct_candidates:
                for hwnd, pid in new_direct_candidates:
                    resolved = self._try_connect_window_handle(application_cls, hwnd, wait_for=wait_for)
                    if resolved is not None:
                        self._session_binding_mode = "post_launch"
                        self._borrowed_single_window_handle = None
                        borrowed = pid in self._pre_existing_pids or pid in self._pre_existing_all_pids
                        return resolved[0], resolved[1], hwnd, (False if borrowed else None)
            elif verified_host_frames:
                for hwnd in verified_host_frames:
                    resolved = self._try_connect_window_handle(application_cls, hwnd, wait_for=wait_for)
                    if resolved is not None:
                        refreshed_direct, _, _, _ = self._enumerate_launch_window_candidates(target_norm)
                        if not refreshed_direct:
                            self._session_binding_mode = "post_launch"
                            self._borrowed_single_window_handle = None
                            return resolved[0], resolved[1], hwnd, False
                        break

            if self._session_binding_mode == "borrowed":
                borrowed_hwnd = self._borrowed_single_window_handle
                if borrowed_hwnd is not None and any(hwnd == borrowed_hwnd for hwnd, _pid in restored_pre_existing_candidates):
                    resolved = self._try_connect_window_handle(application_cls, borrowed_hwnd, wait_for=wait_for)
                    if resolved is not None:
                        return resolved[0], resolved[1], borrowed_hwnd, False
            elif self._session_binding_mode is None and not has_post_launch_candidates and restored_pre_existing_candidates and self._can_borrow_restored_pre_existing_window():
                for hwnd, _pid in restored_pre_existing_candidates:
                    resolved = self._try_connect_window_handle(application_cls, hwnd, wait_for=wait_for)
                    if resolved is not None:
                        self._session_binding_mode = "borrowed"
                        self._borrowed_single_window_handle = hwnd
                        return resolved[0], resolved[1], hwnd, False
            if self._session_binding_mode is not None and not has_post_launch_candidates:
                for hwnd, pid in self._enumerate_post_launch_companion_window_handles(target_norm):
                    resolved = self._try_connect_window_handle(application_cls, hwnd, wait_for=wait_for)
                    if resolved is not None:
                        self._session_binding_mode = "post_launch"
                        self._borrowed_single_window_handle = None
                        borrowed = pid in self._pre_existing_pids or pid in self._pre_existing_all_pids
                        return resolved[0], resolved[1], hwnd, (False if borrowed else None)
            raise LookupError("No visible top-level window matched the configured Windows executable.")

        if self.window_title_re:
            connected, window = self._connect_window_by_title_re(application_cls, wait_for=wait_for)
            resolved_handle = self._extract_window_handle(window)
            return connected, window, resolved_handle, False
        raise LookupError("Neither Windows app_path nor window_title_re is configured.")

    def _connect_window_by_title_re(self, application_cls: Any, *, wait_for: str) -> tuple[object, object]:
        window_kwargs: dict[str, Any] = {"title_re": self.window_title_re}
        if self.backend_kind == "uia":
            window_kwargs["control_type"] = "Window"
        try:
            connected = application_cls(backend=self.backend_kind).connect(title_re=self.window_title_re)
            window = connected.window(**window_kwargs)
            self._check_window_ready(window, wait_for)
        except Exception as primary_error:
            if self.backend_kind != "uia" or sys.platform != "win32":
                raise
            try:
                iconic_candidates = [getattr(elem, "handle", None) for elem in self._list_top_windows(title_re=self.window_title_re, control_type="Window", visible_only=False)]
            except ConfigurationError:
                raise primary_error from None
            for hwnd in iconic_candidates:
                if isinstance(hwnd, int) and self._is_win32_window(hwnd) and self._is_window_iconic(hwnd) and self._is_win32_window_visible(hwnd):
                    resolved = self._try_connect_window_handle(application_cls, hwnd, wait_for=wait_for)
                    if resolved is not None:
                        return resolved
            raise
        return connected, window

    def _is_candidate_top_window_visible_or_minimized(self, elem: Any, hwnd: int) -> bool:
        if self._is_window_cloaked(hwnd):
            return False
        elem_visible = getattr(elem, "visible", None)
        if callable(elem_visible):
            elem_visible = self._safe_call(elem_visible)
        if elem_visible is True:
            return True
        if self._is_win32_window(hwnd):
            return self._is_window_iconic(hwnd) or self._is_win32_window_visible(hwnd)
        return elem_visible is not False

    def _is_win32_candidate_visible(self, elem: Any, hwnd: int) -> bool:
        if self._is_window_cloaked(hwnd):
            return False
        elem_visible = getattr(elem, "visible", None)
        if callable(elem_visible):
            elem_visible = self._safe_call(elem_visible)
        if elem_visible is not None:
            return bool(elem_visible)
        if self._is_win32_window(hwnd):
            return self._is_win32_window_visible(hwnd)
        return True

    def _enumerate_launch_window_candidates(
        self,
        target_norm: str,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int]], bool]:
        new_direct_candidates: list[tuple[int, int]] = []
        restored_pre_existing_candidates: list[tuple[int, int]] = []
        host_frame_candidates: list[tuple[int, int]] = []
        has_hidden_post_launch_candidates = False
        top_query: dict[str, Any] = {"title_re": self.window_title_re, "visible_only": False}
        if self.backend_kind == "uia":
            top_query["control_type"] = "Window"
        for elem in self._list_top_windows(**top_query):
            hwnd = getattr(elem, "handle", None)
            if not isinstance(hwnd, int) or isinstance(hwnd, bool) or self._is_window_cloaked(hwnd):
                continue
            is_eligible_visibility = self._is_candidate_top_window_visible_or_minimized(elem, hwnd) if self.backend_kind == "uia" else self._is_win32_candidate_visible(elem, hwnd)
            pid = self._resolve_window_candidate_pid(elem, hwnd)
            if pid is None:
                continue
            is_started_pid = self._launched_pid is not None and pid == self._launched_pid
            exe_norm = self._safe_normalized_process_path(pid)
            if is_started_pid or exe_norm == target_norm:
                is_resident_pid = pid in self._pre_existing_pids or pid in self._pre_existing_all_pids
                if self._requires_isolated_profile and is_resident_pid and not is_started_pid:
                    continue
                if hwnd not in self._pre_existing_handles:
                    if is_eligible_visibility:
                        new_direct_candidates.append((hwnd, pid))
                    else:
                        has_hidden_post_launch_candidates = True
                elif is_eligible_visibility and not self._requires_new_window and hwnd not in self._pre_existing_visible_non_iconic_handles and self._is_window_visible_and_non_iconic(elem, hwnd):
                    restored_pre_existing_candidates.append((hwnd, pid))
            elif exe_norm is not None and ntpath.basename(exe_norm) == _HOST_FRAME_EXECUTABLE and hwnd not in self._pre_existing_handles:
                if is_eligible_visibility:
                    host_frame_candidates.append((hwnd, pid))
                elif self._resolve_verified_host_frame_candidates([(hwnd, pid)], target_norm):
                    has_hidden_post_launch_candidates = True
        return new_direct_candidates, restored_pre_existing_candidates, host_frame_candidates, has_hidden_post_launch_candidates

    def _enumerate_post_launch_companion_window_handles(self, target_norm: str) -> list[tuple[int, int]]:
        if not self._launched:
            return []
        primary_candidates: list[tuple[int, int]] = []
        hidden_owner_candidates: list[tuple[int, int]] = []
        seen: set[int] = set()
        raw_handles = self._enumerate_visible_top_level_handles()
        for hwnd in raw_handles:
            if hwnd <= 0 or hwnd in seen or hwnd in self._pre_existing_handles:
                continue
            seen.add(hwnd)
            if self._is_window_iconic(hwnd) or self._is_window_cloaked(hwnd):
                continue
            pid = self._window_process_id(hwnd)
            if pid is None:
                continue
            is_started_pid = self._launched_pid is not None and pid == self._launched_pid
            exe_norm = self._safe_normalized_process_path(pid)
            if not (is_started_pid or exe_norm == target_norm):
                continue
            is_resident_pid = pid in self._pre_existing_pids or pid in self._pre_existing_all_pids
            if self._requires_isolated_profile and is_resident_pid and not is_started_pid:
                continue
            rect = self._win32_window_rect(hwnd)
            if rect is None:
                continue
            left, top, right, bottom = rect
            if (right - left) < _MIN_HIDDEN_OWNER_WIDGET_EXTENT or (bottom - top) < _MIN_HIDDEN_OWNER_WIDGET_EXTENT:
                continue
            owner = self._window_owner_handle(hwnd)
            if owner == 0:
                primary_candidates.append((hwnd, pid))
            elif not self._is_win32_window_visible(owner):
                owner_pid = self._window_process_id(owner)
                if owner_pid is not None and ((self._launched_pid is not None and owner_pid == self._launched_pid) or self._safe_normalized_process_path(owner_pid) == target_norm):
                    hidden_owner_candidates.append((hwnd, pid))
        return primary_candidates + hidden_owner_candidates

    def _enumerate_visible_top_level_handles(self) -> list[int]:
        if os.name != "nt":
            return []
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_windows = user32.EnumWindows
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_windows.argtypes = [enum_proc, wintypes.LPARAM]
        enum_windows.restype = wintypes.BOOL
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = [wintypes.HWND]
        is_window_visible.restype = wintypes.BOOL

        handles: list[int] = []

        def _callback(candidate: int, _lparam: int) -> bool:
            cand = int(candidate)
            if cand > 0 and is_window_visible(cand):
                handles.append(cand)
            return True

        with suppress(OSError):
            enum_windows(enum_proc(_callback), 0)
        return handles

    def _resolve_window_candidate_pid(self, elem: Any, hwnd: int) -> int | None:
        pid = getattr(elem, "process_id", None)
        if self.backend_kind == "uia":
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                if isinstance(hwnd, bool) or hwnd <= 0:
                    return None
                pid = self._window_process_id(hwnd)
                if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                    return None
            return pid
        if isinstance(pid, int) and not isinstance(pid, bool):
            return pid
        return None

    def _is_window_visible_and_non_iconic(self, elem: Any, hwnd: int) -> bool:
        elem_visible = getattr(elem, "visible", None)
        if callable(elem_visible):
            elem_visible = self._safe_call(elem_visible)
        if self._is_win32_window(hwnd):
            if self._is_window_iconic(hwnd) or self._is_window_cloaked(hwnd):
                return False
            if elem_visible is not None:
                return bool(elem_visible)
            return self._is_win32_window_visible(hwnd)
        return elem_visible is True

    def _can_borrow_restored_pre_existing_window(self) -> bool:
        if self._requires_new_window or self._requires_isolated_profile:
            return False
        timeout_seconds = _resolve_window_ready_timeout_seconds()
        if self._launched_at is not None and timeout_seconds > 0:
            grace = min(_BORROWED_REUSE_HANDOFF_GRACE_SECONDS, timeout_seconds * 0.5)
            if (time.monotonic() - self._launched_at) < grace:
                return False
        return self._is_launched_process_exited()

    def _is_launched_process_exited(self) -> bool:
        pid = self._launched_pid
        if pid is None or pid <= 0:
            return False
        active_pids = self._list_process_ids()
        if active_pids:
            return pid not in active_pids
        win32_exited = self._query_win32_process_exited(pid)
        if win32_exited is not None:
            return win32_exited
        try:
            self._process_executable_path(pid)
        except LookupError:
            return True
        except Exception:  # noqa: BLE001 - access denial or unavailable Win32 query never proves exit.
            return False
        return False

    def _query_win32_process_exited(self, pid: int) -> bool | None:
        try:
            import win32api
            import win32con
            import win32process
        except ImportError:
            return None
        query_flag = getattr(win32con, "PROCESS_QUERY_LIMITED_INFORMATION", 0x1000)
        try:
            handle = win32api.OpenProcess(query_flag, 0, pid)
        except Exception as exc:  # noqa: BLE001
            winerror = getattr(exc, "winerror", None)
            if winerror == 87:
                return True
            return None
        if not handle:
            return None
        try:
            exit_code = win32process.GetExitCodeProcess(handle)
        except Exception:  # noqa: BLE001
            return None
        finally:
            win32api.CloseHandle(handle)
        return isinstance(exit_code, int) and exit_code != _STILL_ACTIVE_EXIT_CODE

    def _effective_wait_for(self, wait_for: str, hwnd: int) -> str:
        if self._is_win32_window(hwnd) and self._is_window_iconic(hwnd):
            parts = [state_name for state_name in wait_for.split() if state_name != "visible"]
            return " ".join(parts) or "exists"
        return wait_for

    def _try_connect_window_handle(self, application_cls: Any, handle: int, *, wait_for: str) -> tuple[object, object] | None:
        if self._is_window_cloaked(handle):
            return None
        try:
            connected = application_cls(backend=self.backend_kind).connect(handle=handle)
            window = connected.window(handle=handle)
            effective_wait = self._effective_wait_for(wait_for, handle)
            self._check_window_ready(window, effective_wait)
        except Exception:  # noqa: BLE001 - candidate handle may have closed or become hidden mid-probe.
            return None
        return connected, window

    def _window_specification_query(self, window: Any) -> tuple[dict[str, Any], Any] | None:
        criteria = getattr(window, "criteria", None)
        backend = getattr(window, "backend", None)
        wrapper_cls = getattr(backend, "generic_wrapper_class", None)
        if not (isinstance(criteria, list) and len(criteria) == 1 and isinstance(criteria[0], dict) and callable(wrapper_cls)):
            return None
        query = dict(criteria[0])
        query.setdefault("backend", getattr(backend, "name", self.backend_kind))
        app = getattr(window, "app", None)
        if app is not None and "app" in query:
            query["process"] = app.process
            del query["app"]
        return query, wrapper_cls

    def _check_window_ready(self, window: Any, wait_for: str) -> None:
        spec_query = self._window_specification_query(window)
        if spec_query is not None:
            from pywinauto import findwindows

            query, wrapper_cls = spec_query
            tokens = wait_for.lower().split()
            checks = {
                "exists": (),
                "visible": ("is_visible",),
                "enabled": ("is_enabled",),
                "ready": ("is_visible", "is_enabled"),
                "active": ("is_active",),
            }
            if all(token in checks for token in tokens):
                if "visible" not in tokens and "ready" not in tokens:
                    query["visible_only"] = False
                ctrl = wrapper_cls(findwindows.find_element(**query))
                for token in tokens:
                    for method_name in checks[token]:
                        if not bool(getattr(ctrl, method_name)()):
                            raise RuntimeError(f"Window did not satisfy wait_for={wait_for!r}.")
                return
        window.wait(wait_for, timeout=0)

    def _resolve_verified_host_frame_candidates(
        self,
        candidates: list[tuple[int, int]],
        target_norm: str,
    ) -> list[int]:
        if not candidates:
            return []
        direct_match: list[int] = []
        new_backing_pid_match: list[int] = []
        title_fallback: list[int] = []
        for hwnd, host_pid in candidates:
            core_pids = [pid for pid in self._host_frame_core_window_pids(hwnd) if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and pid != host_pid]
            matched_direct = False
            matched_new_pid = False
            rejected_isolated_resident = False
            for child_pid in core_pids:
                is_started_child = self._launched_pid is not None and child_pid == self._launched_pid
                is_pre_launch_resident = child_pid in self._pre_existing_pids or child_pid in self._pre_existing_all_pids
                is_target_exe = self._safe_normalized_process_path(child_pid) == target_norm
                if self._requires_isolated_profile and not is_started_child and (child_pid in self._pre_existing_pids or (is_target_exe and is_pre_launch_resident)):
                    rejected_isolated_resident = True
                    continue
                if is_started_child or is_target_exe:
                    matched_direct = True
                    break
                if not is_pre_launch_resident:
                    matched_new_pid = True
            if rejected_isolated_resident and not matched_direct:
                continue
            if matched_direct:
                direct_match.append(hwnd)
            elif matched_new_pid:
                new_backing_pid_match.append(hwnd)
            elif self.window_title_re:
                title_fallback.append(hwnd)
        if direct_match:
            return direct_match
        if new_backing_pid_match:
            if self.window_title_re or len(new_backing_pid_match) == 1:
                return new_backing_pid_match
            return []
        return title_fallback

    def _snapshot_pre_launch_state(self, target_norm: str) -> tuple[set[int], set[int], set[int], set[int]]:
        all_handles: set[int] = set()
        visible_non_iconic_handles: set[int] = set()
        matching_pids: set[int] = set()
        all_pids: set[int] = set()
        snapshot_query: dict[str, Any] = {"visible_only": False}
        if self.backend_kind == "uia":
            snapshot_query["control_type"] = "Window"
        for elem in self._list_top_windows(**snapshot_query):
            hwnd = getattr(elem, "handle", None)
            if isinstance(hwnd, int) and not isinstance(hwnd, bool):
                if not self._is_window_cloaked(hwnd):
                    all_handles.add(hwnd)
                    if self._is_window_visible_and_non_iconic(elem, hwnd):
                        visible_non_iconic_handles.add(hwnd)
                pid = self._resolve_window_candidate_pid(elem, hwnd)
            else:
                raw_pid = getattr(elem, "process_id", None)
                pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0 else None
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                all_pids.add(pid)
                if self._safe_normalized_process_path(pid) == target_norm:
                    matching_pids.add(pid)
        for pid in self._list_process_ids():
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                all_pids.add(pid)
                if pid not in matching_pids and self._safe_normalized_process_path(pid) == target_norm:
                    matching_pids.add(pid)
        return all_handles, visible_non_iconic_handles, matching_pids, all_pids

    def _safe_normalized_process_path(self, pid: int) -> str | None:
        try:
            raw = self._process_executable_path(pid)
        except Exception:  # noqa: BLE001 - ignore elevated/exited unrelated desktop processes.
            return None
        if not isinstance(raw, str) or not raw.strip():
            return None
        return _normalize_windows_executable_path(raw)

    @_windows_driver_tool("killApp", description="Stop the launched Windows desktop application.")
    def kill_app(self, params: WindowsKillAppParams) -> dict[str, object]:
        return self._run_sync(self._kill_app)

    def _kill_app(self) -> dict[str, object]:
        self._cleanup_owned_target()
        return self._passed()

    def _cleanup_owned_target(self) -> None:
        if not self._launched:
            return
        try:
            if self._session_binding_mode == "borrowed":
                return
            if self._owns_process and self._app is not None:
                kill = getattr(self._app, "kill", None)
                if callable(kill):
                    try:
                        kill()
                    except ProcessLookupError:
                        return
                    except OSError as exc:
                        if getattr(exc, "winerror", None) in {87, _ERROR_INVALID_WINDOW_HANDLE}:
                            return
                        raise
            elif self._bound_handle is not None and self._bound_handle not in self._pre_existing_handles and self._window_handle_exists(self._bound_handle):
                try:
                    application_cls = self._application_cls()
                    connected = application_cls(backend=self.backend_kind).connect(handle=self._bound_handle)
                    window = connected.window(handle=self._bound_handle)
                    close_fn = getattr(window, "close", None)
                    if callable(close_fn):
                        close_fn()
                except Exception:
                    if not self._window_handle_exists(self._bound_handle):
                        return
                    raise
        finally:
            self._reset_launch_state()

    def _reset_launch_state(self) -> None:
        self._app = None
        self._launched = False
        self._launched_pid = None
        self._launched_at = None
        self._bound_handle = None
        self._pre_existing_handles = set()
        self._pre_existing_visible_non_iconic_handles = set()
        self._pre_existing_pids = set()
        self._pre_existing_all_pids = set()
        self._requires_new_window = False
        self._requires_isolated_profile = False
        self._session_binding_mode = None
        self._borrowed_single_window_handle = None
        self._owns_process = False
        self._observed_foreground_hwnd = None

    @_windows_driver_tool("clickOn", description="Click a Windows control or explicit screen point.")
    def click_on(self, params: WindowsClickOnParams) -> dict[str, object]:
        return self._run_sync(lambda: self._click_on(params))

    def _click_on(self, params: WindowsClickOnParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        button = params.button or "left"
        if params.point is not None:
            coords = self._validated_pointer_point(params.point.x, params.point.y, hwnd)
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            self._settle_system_menu_hover(mouse, coords, hwnd)
            if params.double:
                mouse.double_click(coords=coords, button=button)
            else:
                mouse.click(coords=coords, button=button)
            return self._passed()
        if params.anchor is not None or hwnd is not None:
            coords, retried = self._resolve_pointer_coords(params, hwnd, validate_center=params.anchor is not None or hwnd is not None)
            if retried:
                hwnd = self._ensure_window_foreground_if_configured()
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            self._settle_system_menu_hover(mouse, coords, hwnd)
            if params.double:
                mouse.double_click(coords=coords, button=button)
            else:
                mouse.click(coords=coords, button=button)
            return self._passed()
        control, retried = self._control_with_retry_flag(params)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        self._require_foreground(hwnd)
        if params.double:
            control.double_click_input(button=button)
        else:
            control.click_input(button=button)
        return self._passed()

    @_windows_driver_tool("doubleClickOn", description="Double-click a Windows control or explicit screen point.")
    def double_click_on(self, params: WindowsDoubleClickOnParams) -> dict[str, object]:
        return self._run_sync(lambda: self._double_click_on(params))

    def _double_click_on(self, params: WindowsDoubleClickOnParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        button = params.button or "left"
        if params.point is not None:
            coords = self._validated_pointer_point(params.point.x, params.point.y, hwnd)
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            mouse.double_click(coords=coords, button=button)
            return self._passed()
        if params.anchor is not None or hwnd is not None:
            coords, retried = self._resolve_pointer_coords(params, hwnd, validate_center=params.anchor is not None or hwnd is not None)
            if retried:
                hwnd = self._ensure_window_foreground_if_configured()
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            mouse.double_click(coords=coords, button=button)
            return self._passed()
        control, retried = self._control_with_retry_flag(params)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        self._require_foreground(hwnd)
        control.double_click_input(button=button)
        return self._passed()

    @_windows_driver_tool("rightClickOn", description="Right-click a Windows control or explicit screen point.")
    def right_click_on(self, params: WindowsRightClickOnParams) -> dict[str, object]:
        return self._run_sync(lambda: self._right_click_on(params))

    def _right_click_on(self, params: WindowsRightClickOnParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        if params.point is not None:
            coords = self._validated_pointer_point(params.point.x, params.point.y, hwnd)
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            self._settle_right_click_hover(mouse, coords)
            mouse.click(coords=coords, button="right")
            return self._passed()
        if params.anchor is not None or hwnd is not None:
            coords, retried = self._resolve_pointer_coords(params, hwnd, validate_center=params.anchor is not None or hwnd is not None)
            if retried:
                hwnd = self._ensure_window_foreground_if_configured()
            mouse = self._mouse_module()
            self._require_foreground(hwnd)
            self._settle_right_click_hover(mouse, coords)
            mouse.click(coords=coords, button="right")
            return self._passed()
        control, retried = self._control_with_retry_flag(params)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        self._require_foreground(hwnd)
        control.click_input(button="right")
        return self._passed()

    @_windows_driver_tool("typeText", description="Type text into a Windows control.")
    def type_text(self, params: WindowsTypeTextParams) -> dict[str, object]:
        return self._run_sync(lambda: self._type_text(params))

    def _type_text(self, params: WindowsTypeTextParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        control, retried = self._control_with_retry_flag(params)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        if hwnd is not None and self._is_native_pywinauto_control(control):
            initial_bounds = self._read_control_positive_bounds(control)
            self._wait_for_control_bounds_settle(control, initial_bounds)
        self._require_foreground(hwnd)
        control.click_input()
        if hwnd is not None:
            self._require_foreground(hwnd)
            self._action_set_focus_attempted = True
            self._set_focus_error = _focus_request_outcome(control.set_focus)
        if params.clear:
            self._require_foreground(hwnd)
            control.type_keys("^a{BACKSPACE}", with_spaces=True, set_foreground=hwnd is None)
        self._require_foreground(hwnd)
        time.sleep(_TYPE_TEXT_CLEAR_SETTLE_SECONDS)
        escaped_text = _escape_pywinauto_literal_text(params.text)
        try:
            control.type_keys(escaped_text, with_spaces=True, set_foreground=hwnd is None)
        except AssertionError:
            raise
        except Exception as exc:  # noqa: BLE001 -- sanitize type_keys parse/dispatch errors so secret substrings never leak.
            raise RuntimeError(f"Failed to type text into Windows control ({type(exc).__name__}).") from None
        return self._passed()

    @_windows_driver_tool("pressKey", description="Send a keyboard key sequence to the active Windows window or desktop.")
    def press_key(self, params: WindowsPressKeyParams) -> dict[str, object]:
        return self._run_sync(lambda: self._press_key(params))

    def _send_desktop_keys(self, key: str) -> None:
        from pywinauto.keyboard import send_keys

        send_keys(key, with_spaces=True)

    def _press_key(self, params: WindowsPressKeyParams) -> dict[str, object]:
        if params.scope == "desktop":
            self._send_desktop_keys(params.key)
            return self._passed({"key": params.key, "scope": params.scope})
        window, hwnd = self._ensure_window_foreground()
        self._require_foreground(hwnd)
        fg_hwnd = None
        if hwnd is not None:
            fg_hwnd = self._observed_foreground_hwnd if self._observed_foreground_hwnd is not None else self._foreground_window_handle()
            if fg_hwnd and fg_hwnd != hwnd:
                target_pid = self._window_process_id(hwnd)
                is_external = target_pid is not None and self._is_external_popup(fg_hwnd, hwnd, target_pid)
                if is_external or not self._is_win32_window_enabled(hwnd):
                    if self._foreground_window_handle() != fg_hwnd:
                        self._require_foreground(hwnd)
                    self._send_desktop_keys(params.key)
                    return self._passed({"key": params.key})
        set_foreground = hwnd is None or fg_hwnd == hwnd
        window.type_keys(params.key, with_spaces=True, set_foreground=set_foreground)
        return self._passed({"key": params.key})

    @_windows_driver_tool("hoverOn", description="Move the mouse over a Windows control or explicit screen point.")
    def hover_on(self, params: WindowsHoverOnParams) -> dict[str, object]:
        return self._run_sync(lambda: self._hover_on(params))

    def _hover_on(self, params: WindowsHoverOnParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        retried = False
        control_bounds: tuple[int, int, int, int] | None = None
        if params.point is not None:
            point = self._validated_pointer_point(params.point.x, params.point.y, hwnd)
        else:
            point, retried, control_bounds = self._resolve_pointer_coords_with_bounds(params, hwnd, validate_center=False)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        approach = self._hover_approach_point(point, hwnd, control_bounds=control_bounds)
        mouse = self._mouse_module()
        self._require_foreground(hwnd)
        if approach is not None:
            mouse.move(coords=approach)
            time.sleep(_HOVER_APPROACH_SETTLE_SECONDS)
        mouse.move(coords=point)
        return self._passed()

    @_windows_driver_tool("scrollOn", description="Scroll over a Windows control or explicit screen point.")
    def scroll_on(self, params: WindowsScrollOnParams) -> dict[str, object]:
        return self._run_sync(lambda: self._scroll_on(params))

    def _scroll_on(self, params: WindowsScrollOnParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        retried = False
        if params.point is not None:
            point = self._validated_pointer_point(params.point.x, params.point.y, hwnd)
        else:
            point, retried = self._resolve_pointer_coords(params, hwnd, validate_center=False)
        if retried:
            hwnd = self._ensure_window_foreground_if_configured()
        mouse = self._mouse_module()
        self._require_foreground(hwnd)
        mouse.scroll(coords=point, wheel_dist=params.wheel_dist)
        return self._passed()

    @_windows_driver_tool("dragTo", description="Drag between Windows controls or points.")
    def drag_to(self, params: WindowsDragToParams) -> dict[str, object]:
        return self._run_sync(lambda: self._drag_to(params))

    def _drag_to(self, params: WindowsDragToParams) -> dict[str, object]:
        hwnd = self._ensure_window_foreground_if_configured()
        start, start_retried = self._mouse_source_point(params, hwnd=hwnd)
        if start_retried:
            hwnd = self._ensure_window_foreground_if_configured()
        self._require_foreground(hwnd)
        end, end_retried = self._mouse_destination_point(params, start, hwnd=hwnd)
        if end_retried:
            hwnd = self._ensure_window_foreground_if_configured()
        mouse = self._mouse_module()
        self._require_foreground(hwnd)
        pressed = False
        try:
            mouse.press(coords=start, button=params.mouse_button)
            pressed = True
            for point in self._drag_path(start, end):
                self._require_foreground(hwnd)
                mouse.move(coords=point)
            self._require_foreground(hwnd)
            mouse.release(coords=end, button=params.mouse_button)
            pressed = False
        finally:
            if pressed:
                # Release an already pressed button without moving to the drag destination on failure.
                with suppress(Exception):
                    cleanup_point = end
                    if hwnd is not None:
                        from win32api import GetCursorPos

                        cleanup_point = GetCursorPos()
                    mouse.release(coords=cleanup_point, button=params.mouse_button)
        return self._passed()

    @_windows_driver_tool("assertVisible", description="Assert that a Windows control is visible.")
    def assert_visible(self, params: WindowsAssertVisibleParams) -> dict[str, object]:
        return self._run_sync(lambda: self._assert_visible(params))

    def _assert_visible(self, params: WindowsAssertVisibleParams) -> dict[str, object]:
        deadline = time.monotonic() + _LOCATOR_LOOKUP_TIMEOUT_SECONDS
        locator = params.locator.model_dump(mode="python", exclude_none=True)
        while True:
            control, _ = self._poll_control_from_kwargs(locator, deadline=deadline)
            try:
                if self._control_is_visible(control):
                    return self._passed()
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self._target_missing(params)
            time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))

    @_windows_driver_tool("assertNotVisible", description="Assert that a Windows control is absent or not visible.")
    def assert_not_visible(self, params: WindowsAssertNotVisibleParams) -> dict[str, object]:
        return self._run_sync(lambda: self._assert_not_visible(params))

    @_windows_driver_tool(
        "assertState",
        description="Assert deterministic text and/or boolean state on one uniquely located Windows control.",
    )
    def assert_state(self, params: WindowsAssertStateParams) -> dict[str, object]:
        return self._run_sync(lambda: self._assert_state(params))

    def _assert_state(self, params: WindowsAssertStateParams) -> dict[str, object]:
        deadline = time.monotonic() + _LOCATOR_LOOKUP_TIMEOUT_SECONDS
        locator = params.locator.model_dump(mode="python", exclude_none=True)
        state_checks = tuple(
            (field, expected)
            for field, expected in (
                ("enabled", params.enabled),
                ("visible", params.visible),
                ("focused", params.focused),
                ("selected", params.selected),
                ("checked", params.checked),
            )
            if expected is not None
        )
        while True:
            try:
                control, _ = self._poll_control_from_kwargs(locator, deadline=deadline)
            except LookupError:
                if params.optional:
                    return self._passed({"matched": False, "optional": True, "reason": "target_not_found"})
                raise
            except Exception as exc:
                if _is_transient_uia_com_error(exc) and params.optional:
                    return self._passed({"matched": False, "optional": True, "reason": "transient_error"})
                raise
            try:
                passed, details = self._evaluate_control_state(control, params, state_checks)
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if params.optional:
                        return self._passed({"matched": False, "optional": True, "reason": "transient_error"})
                    raise
                time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))
                continue
            if passed:
                return self._passed(details)
            if details.get("field") == "text" and details.get("state") == "not_applicable":
                if params.optional:
                    return self._passed({"matched": False, "optional": True, **details})
                return self._failed(
                    "assertion_error",
                    "Windows control state assertion failed.",
                    output=details,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if params.optional:
                    return self._passed({"matched": False, "optional": True, **details})
                return self._failed(
                    "assertion_error",
                    "Windows control state assertion failed.",
                    output=details,
                )
            time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))

    def _evaluate_control_state(
        self,
        control: Any,
        params: WindowsAssertStateParams,
        state_checks: tuple[tuple[str, bool], ...],
    ) -> tuple[bool, dict[str, object]]:
        verified: dict[str, object] = {}
        if params.text is not None:
            text_assertion = params.text
            actual_text, resolved_attr, text_state = self._read_control_text_for_assertion(control, text_assertion.attribute)
            if text_assertion.equals is not None:
                matched = actual_text is not None and actual_text == text_assertion.equals
                expected_text: object = text_assertion.equals
                operator = "equals"
            else:
                matched = actual_text is not None and text_assertion.contains is not None and text_assertion.contains in actual_text
                expected_text = text_assertion.contains
                operator = "contains"
            if not matched:
                return False, {
                    "field": "text",
                    "attribute": resolved_attr,
                    "operator": operator,
                    "expected": expected_text,
                    "actual": actual_text,
                    "state": text_state,
                }
            verified["text"] = {
                "attribute": resolved_attr,
                "operator": operator,
                "expected": expected_text,
                "actual": actual_text,
            }
        for field, expected in state_checks:
            obs = self._read_control_inspect_attribute(control, field, is_password=False, control_type=None)
            actual = obs["value"] if obs["state"] == "value" else None
            if actual is not expected:
                return False, {
                    "field": field,
                    "expected": expected,
                    "actual": actual,
                    "state": obs["state"],
                }
            verified[field] = expected
        return True, verified

    def _read_control_text_for_assertion(self, control: Any, attribute: str) -> tuple[str | None, str, str]:
        control_type = self._element_attr(control, "control_type")
        is_password = self._is_password_element(control, control_type=control_type)
        if is_password:
            return None, attribute, "not_applicable"
        if attribute != "auto":
            obs = self._read_control_inspect_attribute(control, attribute, is_password=False, control_type=control_type)
            value = obs["value"] if obs["state"] == "value" and isinstance(obs["value"], str) else None
            return value, attribute, str(obs["state"])
        for candidate in ("value", "title", "text"):
            obs = self._read_control_inspect_attribute(control, candidate, is_password=False, control_type=control_type)
            if obs["state"] == "value" and isinstance(obs["value"], str):
                return obs["value"], candidate, "value"
        return None, "auto", "unavailable"

    def _deduplicate_controls_by_runtime_id(self, controls: list[Any]) -> list[Any]:
        seen_runtime_ids: set[tuple[Any, ...]] = set()
        deduped: list[Any] = []
        for control in controls:
            runtime_id = self._element_runtime_id(control)
            if runtime_id is not None:
                if runtime_id in seen_runtime_ids:
                    continue
                seen_runtime_ids.add(runtime_id)
            deduped.append(control)
        return deduped

    def _assert_not_visible(self, params: WindowsAssertNotVisibleParams) -> dict[str, object]:
        window = self._require_window()
        locator = params.locator.model_dump(exclude_none=True)
        parent_kwargs = self._parent_locator_kwargs(locator)
        target_kwargs = self._target_locator_kwargs(locator)
        deadline: float | None = None
        attempts = 0
        while True:
            try:
                windows = [window, *self._active_auxiliary_windows(window)]
                if parent_kwargs:
                    raw_parents: list[Any] = []
                    for candidate_window in windows:
                        raw_parents.extend(
                            self._matching_controls(
                                candidate_window,
                                allow_children_fallback=candidate_window is not window,
                                **parent_kwargs,
                            )
                        )
                    parent_matches = self._deduplicate_controls_by_runtime_id(raw_parents)
                    visible_parents = [control for control in parent_matches if self._control_is_visible(control)]
                    if not visible_parents:
                        return self._passed()
                    if len(visible_parents) > 1:
                        return self._failed(
                            "target_resolution_error",
                            "Multiple visible parent controls matched the Windows locator scope.",
                            metadata={
                                "params": params.model_dump(mode="json", exclude_none=True),
                                "parent_match_count": len(parent_matches),
                                "visible_parent_match_count": len(visible_parents),
                            },
                        )
                    scopes = [visible_parents[0]]
                else:
                    scopes = windows
                raw_matches: list[Any] = []
                for scope in scopes:
                    raw_matches.extend(
                        self._matching_controls(
                            scope,
                            allow_children_fallback=(scope is not window),
                            **target_kwargs,
                        )
                    )
                matches = self._deduplicate_controls_by_runtime_id(raw_matches)
                visible_matches = [control for control in matches if self._control_is_visible(control)]
                if not visible_matches:
                    return self._passed()
                return self._failed(
                    "assertion_error",
                    "Windows control is visible.",
                    metadata={
                        "params": params.model_dump(mode="json", exclude_none=True),
                        "match_count": len(matches),
                        "visible_match_count": len(visible_matches),
                    },
                )
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                attempts += 1
                now = time.monotonic()
                if deadline is None:
                    deadline = now + _UIA_TRANSIENT_RETRY_MAX_SECONDS
                remaining = deadline - now
                if attempts >= _UIA_TRANSIENT_RETRY_MAX_ATTEMPTS or remaining <= 0:
                    raise
                time.sleep(min(remaining, _UIA_TRANSIENT_RETRY_POLL_SECONDS))

    @_windows_driver_tool("assertElementsOrder", description="Assert that Windows controls appear in the expected left-to-right or top-to-bottom order.")
    def assert_elements_order(self, params: WindowsAssertElementsOrderParams) -> dict[str, object]:
        return self._run_sync(lambda: self._assert_elements_order(params))

    def _resolve_order_element_control(
        self,
        window: Any,
        aux_windows: list[Any],
        locator_dict: dict[str, Any],
    ) -> Any | None:
        for aux_window in aux_windows:
            try:
                return self._visible_control_from_locator(
                    aux_window,
                    locator_dict,
                    exact_control_titles=True,
                    allow_children_fallback=True,
                )
            except LookupError as exc:
                if "Multiple visible" in str(exc):
                    return None
        try:
            return self._visible_control_from_locator(window, locator_dict, exact_control_titles=True)
        except LookupError:
            return None

    def _assert_elements_order(self, params: WindowsAssertElementsOrderParams) -> dict[str, object]:
        window = self._require_window()
        horizontal = params.direction == "horizontal"
        order_deadline: float | None = None
        transient_deadline: float | None = None
        transient_attempts = 0
        while True:
            coordinates: dict[int, float] = {}
            control_identities: set[tuple | int] = set()
            missing_indexes: list[int] = []
            aux_windows: list[Any] | None = None
            prioritize_popups = self._should_prioritize_auxiliary_popups(window)
            if prioritize_popups:
                aux_windows = self._active_auxiliary_windows(window)
            try:
                for index, element in enumerate(params.elements):
                    locator_dict = element.locator.model_dump(exclude_none=True)
                    if not prioritize_popups:
                        try:
                            control = self._visible_control_from_locator(window, locator_dict, exact_control_titles=True)
                        except LookupError as exc:
                            control = None
                            if "Multiple visible" not in str(exc):
                                if aux_windows is None:
                                    aux_windows = self._active_auxiliary_windows(window)
                                for aux_window in aux_windows:
                                    try:
                                        control = self._visible_control_from_locator(
                                            aux_window,
                                            locator_dict,
                                            exact_control_titles=True,
                                            allow_children_fallback=True,
                                        )
                                        break
                                    except LookupError as aux_exc:
                                        if "Multiple visible" in str(aux_exc):
                                            break
                    else:
                        control = self._resolve_order_element_control(
                            window,
                            aux_windows or [],
                            locator_dict,
                        )
                    if control is None:
                        missing_indexes.append(index)
                        continue
                    rect = self._element_rectangle(control)
                    if rect is None or rect["left"] >= rect["right"] or rect["top"] >= rect["bottom"]:
                        missing_indexes.append(index)
                        continue
                    if (runtime_id := self._element_runtime_id(control)) is not None:
                        control_identities.add(runtime_id)
                    elif (hwnd := self._native_win32_hwnd(control)) is not None:
                        control_identities.add(hwnd)
                    first, last = (rect["left"], rect["right"]) if horizontal else (rect["top"], rect["bottom"])
                    coordinates[index] = (first + last) / 2
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                transient_attempts += 1
                now = time.monotonic()
                if transient_deadline is None:
                    transient_deadline = now + _UIA_TRANSIENT_RETRY_MAX_SECONDS
                remaining = transient_deadline - now
                if transient_attempts >= _UIA_TRANSIENT_RETRY_MAX_ATTEMPTS or remaining <= 0:
                    raise
                time.sleep(min(remaining, _UIA_TRANSIENT_RETRY_POLL_SECONDS))
                continue

            if params.require_all and missing_indexes:
                now = time.monotonic()
                if order_deadline is None:
                    order_deadline = now + _ASSERT_ELEMENTS_ORDER_WAIT_SECONDS
                remaining = order_deadline - now
                if remaining > 0:
                    time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))
                    continue
            break

        total = len(params.elements)
        expected = params.expected_order if params.expected_order is not None else list(range(total))
        if not params.require_all:
            expected = [index for index in expected if index in coordinates]
        output = {
            "direction": params.direction,
            "elements_total": total,
            "elements_found": len(coordinates),
            "missing_indexes": missing_indexes,
            "expected_order": expected,
            "actual_order": sorted(coordinates, key=coordinates.__getitem__),
            "positions": [{"index": index, "coordinate": center} for index, center in coordinates.items()],
        }
        if params.require_all and missing_indexes:
            return self._failed("target_resolution_error", "Could not resolve enough Windows controls with usable bounds for the order assertion.", output=output)
        if not params.require_all and len(control_identities) < 2:
            return self._failed("target_resolution_error", "Could not verify at least two distinct Windows controls for the order assertion.", output=output)
        tolerance = params.tolerance or 0
        if any(previous > following + tolerance for previous, following in pairwise(coordinates[index] for index in expected)):
            return self._failed("assertion_error", "Windows controls are not in the expected order.", output=output)
        return self._passed(output)

    @_windows_driver_tool("inspectWithAI", description="Read pixel-only Windows visual content or locate visual candidates without performing an action.")
    def inspect_with_ai(self, params: WindowsInspectWithAIParams) -> dict[str, object]:
        return _run_host_visual_inspection(self, params, platform="windows")

    @_windows_driver_tool("sampleColor", description="Measure exact local RGB from a current Windows frame point or region without uploading an image.")
    def sample_color(self, params: SampleColorParams) -> dict[str, object]:
        return self._run_sync(lambda: self._sample_color_impl(params))

    def _sample_color_impl(self, params: SampleColorParams) -> dict[str, object]:
        try:
            png_bytes, window_rect, pointer_size = self._capture_visual_frame_with_mapping()
            output = _sample_local_png_color(
                png_bytes,
                params,
                window_rect=window_rect,
                pointer_size=pointer_size,
            )
            return self._passed(output)
        except ConfigurationError:
            raise
        except LocalColorSampleError as exc:
            return self._failed(
                "observation_error",
                "Windows color sampling failed.",
                metadata={"stage": "sample_color", "error_type": type(exc).__name__, "reason": exc.code},
            )
        except Exception as exc:  # noqa: BLE001 - observation failures are normalized without leaking raw buffers.
            return self._failed(
                "observation_error",
                "Windows color sampling failed.",
                metadata={"stage": "sample_color", "error_type": type(exc).__name__},
            )

    @_windows_driver_tool("assertWithAI", description="Evaluate a scoped Windows image-space visual assertion with AI.")
    def assert_with_ai(self, params: WindowsAssertWithAIParams) -> dict[str, object]:
        return self._run_ai_assertion_tool(params)

    @_windows_driver_tool("uiSnapshot", description="Return the current Windows window control tree snapshot.")
    def ui_snapshot(self, params: WindowsUiSnapshotParams) -> dict[str, object]:
        return self._run_sync(self._ui_snapshot)

    @_windows_driver_tool(
        "inspectElement",
        description=("Inspect one uniquely resolved Windows control via locator. Returns unclipped safe values and explicit observation states; password control title, text, and value are withheld."),
    )
    def inspect_element(self, params: WindowsInspectElementParams) -> dict[str, object]:
        return self._run_sync(lambda: self._inspect_element(params))

    def _inspect_element(self, params: WindowsInspectElementParams) -> dict[str, object]:
        deadline = time.monotonic() + _LOCATOR_LOOKUP_TIMEOUT_SECONDS
        locator = params.locator.model_dump(mode="python", exclude_none=True)
        while True:
            control, _ = self._poll_control_from_kwargs(locator, deadline=deadline)
            try:
                control_type = self._element_attr(control, "control_type")
                is_password = self._is_password_element(control, control_type=control_type)
                projected: dict[str, dict[str, object]] = {}
                for attr in params.attributes:
                    projected[attr] = self._read_control_inspect_attribute(
                        control,
                        attr,
                        is_password=is_password,
                        control_type=control_type,
                    )
                return self._passed({"attributes": projected})
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))

    def _read_control_inspect_attribute(
        self,
        control: Any,
        attr: str,
        *,
        is_password: bool,
        control_type: str | None,
    ) -> dict[str, object]:
        if is_password and attr in {"title", "text", "value"}:
            return {"state": "not_applicable", "value": None}
        if attr == "title":
            raw = self._read_control_property(getattr(control, "window_text", None))
            if isinstance(raw, str):
                return {"state": "value", "value": raw}
            return {"state": "unavailable", "value": None}
        if attr == "text":
            raw = self._read_control_property(getattr(control, "texts", None))
            if isinstance(raw, (list, tuple)):
                parts = [item for item in raw if isinstance(item, str) and item]
                if parts:
                    return {"state": "value", "value": "\n".join(parts)}
            fallback = self._read_control_property(getattr(control, "window_text", None))
            if isinstance(fallback, str):
                return {"state": "value", "value": fallback}
            return {"state": "unavailable", "value": None}
        if attr == "value":
            raw = self._read_control_property(getattr(control, "get_value", None))
            if isinstance(raw, str):
                return {"state": "value", "value": raw}
            return {"state": "unavailable", "value": None}
        if attr == "control_type":
            val = control_type if control_type is not None else self._element_attr(control, "control_type")
            return {"state": "value", "value": val} if val is not None else {"state": "unavailable", "value": None}
        if attr in {"automation_id", "class_name"}:
            val = self._element_attr(control, attr)
            return {"state": "value", "value": val} if val is not None else {"state": "unavailable", "value": None}
        if attr == "enabled":
            raw = self._read_control_property(getattr(control, "is_enabled", None))
            return {"state": "value", "value": raw} if type(raw) is bool else {"state": "unavailable", "value": None}
        if attr == "visible":
            raw = self._read_control_visibility_for_inspect(control)
            return {"state": "value", "value": raw} if type(raw) is bool else {"state": "unavailable", "value": None}
        if attr == "focused":
            raw = self._read_control_property(getattr(control, "has_keyboard_focus", None))
            return {"state": "value", "value": raw} if type(raw) is bool else {"state": "unavailable", "value": None}
        if attr == "selected":
            raw = self._read_control_property(getattr(control, "is_selected", None))
            return {"state": "value", "value": raw} if type(raw) is bool else {"state": "unavailable", "value": None}
        if attr == "checked":
            toggle = self._read_control_property(getattr(control, "get_toggle_state", None))
            if type(toggle) is int:
                return {"state": "value", "value": toggle == 1}
            return {"state": "unavailable", "value": None}
        if attr == "bounds":
            rect_fn = getattr(control, "rectangle", None)
            rect = self._read_control_property(rect_fn)
            if rect is not None:
                try:
                    left = int(rect.left)
                    top = int(rect.top)
                    right = int(rect.right)
                    bottom = int(rect.bottom)
                except (AttributeError, TypeError, ValueError):
                    return {"state": "unavailable", "value": None}
                return {
                    "state": "value",
                    "value": {"x": left, "y": top, "width": right - left, "height": bottom - top},
                }
            return {"state": "unavailable", "value": None}
        return {"state": "unavailable", "value": None}

    def _read_control_property(self, func: Any) -> Any:
        if not callable(func):
            return None
        try:
            return func()
        except Exception as exc:
            if _is_transient_uia_com_error(exc):
                raise
            return None

    def _read_control_visibility_for_inspect(self, control: Any) -> bool | None:
        if self._native_uia_element(control) is not None or self._native_win32_hwnd(control) is not None:
            try:
                return self._control_is_visible(control)
            except Exception as exc:
                if _is_transient_uia_com_error(exc):
                    raise
                return None
        is_visible = getattr(control, "is_visible", None)
        if callable(is_visible):
            raw = self._read_control_property(is_visible)
            return raw if type(raw) is bool else None
        return is_visible if type(is_visible) is bool else None

    def _ui_snapshot(self) -> dict[str, object]:
        window = self._require_window()
        deadline: float | None = None
        attempts = 0
        while True:
            state = {"count": 0, "truncated": False}
            seen: set[Any] = set()
            aux_elements: list[ElementTree.Element] = []
            try:
                for aux_window in self._active_auxiliary_windows(window):
                    if state["count"] >= UI_SNAPSHOT_MAX_NODES:
                        state["truncated"] = True
                        break
                    aux_el = self._extract_xml_element(aux_window, depth=1, seen=seen, state=state)
                    if aux_el is not None:
                        aux_elements.append(aux_el)
                xml_root = self._extract_xml_element(window, depth=0, seen=seen, state=state)
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                attempts += 1
                now = time.monotonic()
                if deadline is None:
                    deadline = now + _UIA_TRANSIENT_RETRY_MAX_SECONDS
                remaining = deadline - now
                if attempts >= _UIA_TRANSIENT_RETRY_MAX_ATTEMPTS or remaining <= 0:
                    raise
                time.sleep(min(remaining, _UIA_TRANSIENT_RETRY_POLL_SECONDS))
            else:
                break
        if xml_root is None:
            return empty_compacted_envelope(empty_root_tag="Window", max_depth=UI_SNAPSHOT_MAX_DEPTH, max_xml_chars=UI_SNAPSHOT_MAX_XML_CHARS)
        for aux_el in aux_elements:
            xml_root.append(aux_el)
        try:
            compacted = compact_xml_element_tree(
                xml_root,
                policy=WINDOWS_SNAPSHOT_POLICY,
                secret_values=self._snapshot_secret_values,
                max_depth=UI_SNAPSHOT_MAX_DEPTH,
                max_xml_chars=UI_SNAPSHOT_MAX_XML_CHARS,
                depth_stepdowns=WINDOWS_COMPACT_DEPTH_STEPDOWNS,
                sibling_stepdowns=WINDOWS_COMPACT_SIBLING_STEPDOWNS,
            )
            return build_compacted_envelope(
                compacted,
                policy=WINDOWS_SNAPSHOT_POLICY,
                requested_max_depth=UI_SNAPSHOT_MAX_DEPTH,
                complete_for_scope=not bool(state["truncated"]),
                upstream_reason="raw_scan_limit" if state["truncated"] else "requested_scope",
            )
        except Exception as exc:  # noqa: BLE001 - safe fallback on unexpected compaction failure.
            return unparsed_fallback_envelope(
                xml_root=xml_root,
                policy=WINDOWS_SNAPSHOT_POLICY,
                secret_values=self._snapshot_secret_values,
                max_depth=UI_SNAPSHOT_MAX_DEPTH,
                max_xml_chars=UI_SNAPSHOT_MAX_XML_CHARS,
                error=exc,
            )

    def _extract_xml_element(self, element: Any, *, depth: int, seen: set[Any], state: dict[str, Any]) -> ElementTree.Element | None:
        if state["count"] >= UI_SNAPSHOT_MAX_NODES:
            state["truncated"] = True
            return None
        runtime_id = self._element_runtime_id(element)
        if runtime_id is not None and runtime_id in seen:
            return None
        if runtime_id is not None:
            seen.add(runtime_id)
        state["count"] += 1

        raw_control_type = self._element_attr(element, "control_type")
        fallback_tag = "Window" if depth == 0 else "Control"
        private_type = bool(raw_control_type and any(secret in raw_control_type for secret in self._snapshot_secret_values if secret))
        tag, was_sanitized = (fallback_tag, True) if private_type else sanitize_xml_tag(raw_control_type, fallback=fallback_tag)
        attribs: dict[str, str] = {}
        if was_sanitized and raw_control_type:
            attribs["control_type"] = raw_control_type

        is_password = self._is_password_element(element, control_type=raw_control_type)
        if is_password:
            attribs["_secure"] = "true"

        automation_id = self._element_attr(element, "automation_id")
        if automation_id:
            attribs["automation_id"] = automation_id

        raw_title = self._safe_call(getattr(element, "window_text", None))
        if not is_password and isinstance(raw_title, str) and raw_title.strip():
            attribs["title"] = raw_title

        class_name = self._element_attr(element, "class_name")
        if class_name:
            attribs["class_name"] = class_name

        if not is_password:
            value = self._safe_call(getattr(element, "get_value", None))
            if isinstance(value, str) and value.strip():
                attribs["value"] = value

        is_enabled = self._safe_call(getattr(element, "is_enabled", None))
        if type(is_enabled) is bool:
            attribs["enabled"] = "true" if is_enabled else "false"

        is_visible = self._safe_call(getattr(element, "is_visible", None))
        if type(is_visible) is bool:
            attribs["visible"] = "true" if is_visible else "false"

        is_selected = self._safe_call(getattr(element, "is_selected", None))
        if type(is_selected) is bool:
            attribs["selected"] = "true" if is_selected else "false"

        if raw_control_type in {"CheckBox", "RadioButton"} or hasattr(element, "get_toggle_state"):
            toggle = self._safe_call(getattr(element, "get_toggle_state", None))
            if type(toggle) is int:
                attribs["checked"] = "true" if toggle == 1 else "false"

        is_focused = self._safe_call(getattr(element, "has_keyboard_focus", None))
        if type(is_focused) is bool:
            attribs["focused"] = "true" if is_focused else "false"

        rect = self._element_rectangle(element)
        if rect is not None:
            attribs["bounds"] = f"[{rect['left']},{rect['top']}][{rect['right']},{rect['bottom']}]"

        xml_el = ElementTree.Element(tag, attribs)
        if depth < UI_SNAPSHOT_MAX_DEPTH:
            raw_children = self._safe_call(getattr(element, "children", None)) or []
            child_list = list(raw_children)
            if len(child_list) > UI_SNAPSHOT_MAX_CHILDREN:
                state["truncated"] = True
            for child in child_list[:UI_SNAPSHOT_MAX_CHILDREN]:
                if state["count"] >= UI_SNAPSHOT_MAX_NODES:
                    state["truncated"] = True
                    break
                child_el = self._extract_xml_element(child, depth=depth + 1, seen=seen, state=state)
                if child_el is not None:
                    xml_el.append(child_el)
        else:
            raw_children = self._safe_call(getattr(element, "children", None)) or []
            if raw_children:
                state["truncated"] = True
        return xml_el

    def _is_password_element(self, element: Any, *, control_type: str | None) -> bool:
        if control_type == "PasswordBox":
            return True
        class_name = self._element_attr(element, "class_name") or ""
        if "password" in class_name.lower():
            return True
        info = getattr(element, "element_info", None)
        for holder in (info, getattr(info, "element", None), element):
            if holder is None:
                continue
            for attr_name in ("is_password", "CurrentIsPassword"):
                attr = getattr(holder, attr_name, None)
                val = self._safe_call(attr) if callable(attr) else attr
                if val is True or val == 1:
                    return True
        return False

    def _safe_call(self, func: Any) -> Any:
        if not callable(func):
            return None
        try:
            return func()
        # Snapshot probes call heterogeneous pywinauto wrappers whose exception hierarchy is not stable.
        except Exception:  # noqa: BLE001
            return None

    def _element_attr(self, element: Any, name: str) -> str | None:
        info = getattr(element, "element_info", None)
        value = getattr(info, name, None)
        return value if isinstance(value, str) and value else None

    def _element_rectangle(self, element: Any) -> dict[str, int] | None:
        rect = self._safe_call(getattr(element, "rectangle", None))
        if rect is None:
            return None
        try:
            return {"left": int(rect.left), "top": int(rect.top), "right": int(rect.right), "bottom": int(rect.bottom)}
        except (AttributeError, TypeError, ValueError):
            return None

    def _element_runtime_id(self, element: Any) -> tuple | None:
        info = getattr(element, "element_info", None)
        runtime_id = getattr(info, "runtime_id", None)
        if isinstance(runtime_id, (list, tuple)) and runtime_id:
            return tuple(runtime_id)
        return None

    def screenshot(self, params: object | None = None) -> bytes:
        return self._run_sync(self._screenshot)

    def capture_visual_frame_with_mapping(self) -> tuple[bytes, _WindowRect | None, tuple[int, int] | None]:
        return self._run_sync(self._capture_visual_frame_with_mapping)

    def _screenshot(self) -> bytes:
        from io import BytesIO

        window = self._require_window()
        hwnd = self._real_window_handle(window)
        image = self._capture_bound_window(hwnd) if hwnd is not None else window.capture_as_image()
        if image is None:
            raise ConfigurationError(
                "Windows screenshot capture returned no image. Pillow is required for pywinauto screenshots.",
                context={"action": "Reinstall or repair fsq-agent."},
            )
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def _capture_bound_window(self, hwnd: int) -> Any:
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            raise RuntimeError(f"Cannot verify the Windows screenshot target (hwnd={hwnd}).")

        was_iconic = self._is_window_iconic(hwnd)
        try:
            if was_iconic:
                self._restore_window(hwnd, activate=False)
                if self._is_window_iconic(hwnd):
                    raise RuntimeError(f"Cannot restore the minimized Windows screenshot target (hwnd={hwnd}).")
            if self._window_process_id(hwnd) != target_pid:
                raise RuntimeError(f"Windows screenshot target disappeared or changed ownership (hwnd={hwnd}).")
            base_rect = self._win32_window_rect(hwnd)
            image = self._capture_window_via_print_window(hwnd)
            if not was_iconic and base_rect is not None:
                image = self._composite_owned_popups(image, hwnd, target_pid, base_rect, expand_canvas=True)
        finally:
            if was_iconic and self._window_process_id(hwnd) == target_pid:
                self._minimize_window_no_activate(hwnd)
                if not self._is_window_iconic(hwnd):
                    raise RuntimeError(f"Cannot return the Windows screenshot target to its minimized state (hwnd={hwnd}).")
        if self._window_process_id(hwnd) != target_pid:
            image.close()
            raise RuntimeError(f"Windows screenshot target disappeared or changed ownership (hwnd={hwnd}).")
        return image

    def _capture_visual_frame_with_mapping(self) -> tuple[bytes, _WindowRect | None, tuple[int, int] | None]:
        from io import BytesIO

        window = self._require_window()
        hwnd = self._real_window_handle(window)
        if hwnd is None:
            image = window.capture_as_image()
            if image is None:
                raise ConfigurationError(
                    "Windows screenshot capture returned no image. Pillow is required for pywinauto screenshots.",
                    context={"action": "Reinstall or repair fsq-agent."},
                )
            buffer = BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue(), self._wrapper_window_rect(window), self._primary_screen_size(window)

        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            raise RuntimeError(f"Cannot verify the Windows screenshot target (hwnd={hwnd}).")

        was_iconic = self._is_window_iconic(hwnd)
        active_rect: _WindowRect | None = None
        try:
            if was_iconic:
                self._restore_window(hwnd, activate=False)
                if self._is_window_iconic(hwnd):
                    raise RuntimeError(f"Cannot restore the minimized Windows screenshot target (hwnd={hwnd}).")
            if self._window_process_id(hwnd) != target_pid:
                raise RuntimeError(f"Windows screenshot target disappeared or changed ownership (hwnd={hwnd}).")
            rect_before = self._win32_window_rect(hwnd)
            image = self._capture_window_via_print_window(hwnd)
            if not was_iconic and rect_before is not None:
                image = self._composite_owned_popups(image, hwnd, target_pid, rect_before, expand_canvas=False)
            rect_after = self._win32_window_rect(hwnd)
            if not was_iconic and rect_before is not None and rect_before == rect_after:
                active_rect = rect_after
        finally:
            if was_iconic and self._window_process_id(hwnd) == target_pid:
                self._minimize_window_no_activate(hwnd)
                if not self._is_window_iconic(hwnd):
                    raise RuntimeError(f"Cannot return the Windows screenshot target to its minimized state (hwnd={hwnd}).")
        if self._window_process_id(hwnd) != target_pid:
            image.close()
            raise RuntimeError(f"Windows screenshot target disappeared or changed ownership (hwnd={hwnd}).")

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        png_bytes = buffer.getvalue()
        pointer_size = self._primary_screen_size(window) if active_rect is not None else None
        return png_bytes, active_rect, pointer_size

    def close(self) -> None:
        try:
            self._run_sync(self._kill_app)
        finally:
            self._shutdown_executor()

    def _run_sync(self, func: Callable[[], _T]) -> _T:
        def _wrapped() -> _T:
            self._action_set_focus_attempted = False
            self._action_pre_dispatch_recovered = False
            self._observed_foreground_hwnd = None
            return func()

        if self._executor is None:
            return _wrapped()
        return self._executor.submit(_wrapped).result()

    def _shutdown_executor(self) -> None:
        executor = self._executor
        self._executor = None
        if executor is not None:
            executor.shutdown(wait=True)

    def _application_cls(self) -> Any:
        try:
            from pywinauto import Application
        except ImportError as exc:
            raise ConfigurationError(
                "pywinauto is required for PywinautoWindowsDriver.",
                context={"action": "Reinstall or repair fsq-agent."},
            ) from exc
        return Application

    def _list_top_windows(self, **kwargs: Any) -> list[Any]:
        try:
            from pywinauto import findwindows
        except ImportError as exc:
            raise ConfigurationError(
                "pywinauto is required for PywinautoWindowsDriver.",
                context={"action": "Reinstall or repair fsq-agent."},
            ) from exc
        query = {"top_level_only": True, "backend": self.backend_kind, **kwargs}
        try:
            return list(findwindows.find_elements(**query))
        except Exception:  # noqa: BLE001 - empty or transient desktop enumeration returns no matches.
            return []

    def _window_handle_exists(self, handle: int) -> bool:
        return len(self._list_top_windows(handle=handle, visible_only=False)) > 0

    def _list_process_ids(self) -> list[int]:
        try:
            import win32process

            return [pid for pid in win32process.EnumProcesses() if isinstance(pid, int) and pid > 0]
        except Exception:  # noqa: BLE001 - non-Windows test environments or unavailable process enumeration fall back to window PIDs.
            return []

    def _process_executable_path(self, pid: int) -> str | None:
        import win32api
        import win32con
        import win32process

        query_flag = getattr(win32con, "PROCESS_QUERY_LIMITED_INFORMATION", 0x1000)
        handle = win32api.OpenProcess(query_flag, 0, pid)
        if not handle:
            return None
        try:
            return str(win32process.GetModuleFileNameEx(handle, 0))
        finally:
            win32api.CloseHandle(handle)

    def _mouse_module(self) -> Any:
        if not self._has_window_target():
            raise RuntimeError("Windows mouse actions require a configured target window.")
        try:
            from pywinauto import mouse
        except ImportError as exc:
            raise ConfigurationError(
                "pywinauto is required for Windows mouse actions.",
                context={"action": "Reinstall or repair fsq-agent."},
            ) from exc
        return mouse

    def _control_center(self, control: Any, *, require_positive_area: bool = False) -> tuple[int, int]:
        point, _bounds = self._control_center_with_bounds(control, require_positive_area=require_positive_area)
        return point

    def _control_center_with_bounds(
        self,
        control: Any,
        *,
        require_positive_area: bool = False,
    ) -> tuple[tuple[int, int], tuple[int, int, int, int] | None]:
        rect = control.rectangle()
        bounds = self._extract_positive_rect_bounds(rect)
        if require_positive_area and bounds is None and all(hasattr(rect, attr) for attr in ("left", "top", "right", "bottom")):
            left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            if right <= left or bottom <= top:
                raise LookupError(f"Windows control has non-positive bounds ({left}, {top}, {right}, {bottom}).")
        midpoint = rect.mid_point()
        if hasattr(midpoint, "x") and hasattr(midpoint, "y"):
            return (int(midpoint.x), int(midpoint.y)), bounds
        x, y = midpoint
        return (int(x), int(y)), bounds

    def _anchored_control_point(self, control: Any, anchor: WindowsAnchor, hwnd: int | None) -> tuple[int, int]:
        point, _bounds = self._anchored_control_point_with_bounds(control, anchor, hwnd)
        return point

    def _anchored_control_point_with_bounds(
        self,
        control: Any,
        anchor: WindowsAnchor,
        hwnd: int | None,
    ) -> tuple[tuple[int, int], tuple[int, int, int, int]]:
        bounds = self._read_control_anchor_bounds(control)
        return self._anchored_point_for_bounds(bounds, anchor, hwnd), bounds

    def _point_in_authorized_popup(self, x: int, y: int, hwnd: int | None) -> bool:
        if hwnd is None:
            return False
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            return False
        for _popup_hwnd, popup_rect in self._enumerate_visible_owned_popups(hwnd, target_pid, None):
            p_left, p_top, p_right, p_bottom = popup_rect
            if p_right > p_left and p_bottom > p_top and p_left <= x < p_right and p_top <= y < p_bottom:
                return True
        return False

    def _point_in_active_system_menu(self, x: int, y: int, hwnd: int | None) -> bool:
        if hwnd is None:
            return False
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            return False
        for menu_hwnd in self._enumerate_visible_system_menu_handles(hwnd, target_pid):
            menu_rect = self._win32_window_rect(menu_hwnd)
            if menu_rect is None:
                continue
            m_left, m_top, m_right, m_bottom = menu_rect
            if m_right > m_left and m_bottom > m_top and m_left <= x < m_right and m_top <= y < m_bottom:
                return True
        return False

    def _settle_system_menu_hover(self, mouse: Any, coords: tuple[int, int], hwnd: int | None) -> None:
        if not self._point_in_active_system_menu(coords[0], coords[1], hwnd):
            return
        move = getattr(mouse, "move", None)
        if callable(move):
            move(coords=coords)
            time.sleep(_SYSTEM_MENU_HOVER_SETTLE_SECONDS)

    def _settle_right_click_hover(self, mouse: Any, coords: tuple[int, int]) -> None:
        move = getattr(mouse, "move", None)
        if callable(move):
            move(coords=coords)
            time.sleep(_RIGHT_CLICK_HOVER_SETTLE_SECONDS)

    def _hover_bounds_for_point(
        self,
        point: tuple[int, int],
        hwnd: int | None,
        *,
        control_bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int, int, int] | None:
        x, y = point
        if control_bounds is not None:
            left, top, right, bottom = control_bounds
            if right > left and bottom > top and left <= x < right and top <= y < bottom:
                return control_bounds
        if hwnd is not None:
            rect = self._win32_window_rect(hwnd)
            if rect is not None:
                left, top, right, bottom = rect
                if right > left and bottom > top and left <= x < right and top <= y < bottom:
                    return rect
            target_pid = self._window_process_id(hwnd)
            if target_pid is not None:
                for _popup_hwnd, popup_rect in self._enumerate_visible_owned_popups(hwnd, target_pid, None):
                    p_left, p_top, p_right, p_bottom = popup_rect
                    if p_right > p_left and p_bottom > p_top and p_left <= x < p_right and p_top <= y < p_bottom:
                        return popup_rect
                for menu_hwnd in self._enumerate_visible_system_menu_handles(hwnd, target_pid):
                    menu_rect = self._win32_window_rect(menu_hwnd)
                    if menu_rect is None:
                        continue
                    m_left, m_top, m_right, m_bottom = menu_rect
                    if m_right > m_left and m_bottom > m_top and m_left <= x < m_right and m_top <= y < m_bottom:
                        return menu_rect
        return None

    def _hover_approach_point(
        self,
        point: tuple[int, int],
        hwnd: int | None,
        *,
        control_bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int] | None:
        bounds = self._hover_bounds_for_point(point, hwnd, control_bounds=control_bounds)
        if bounds is None:
            return None
        left, top, right, bottom = bounds
        x, y = point
        for offset in range(_HOVER_APPROACH_OFFSET_PX, 0, -1):
            for cand_x, cand_y in ((x - offset, y), (x + offset, y), (x, y - offset), (x, y + offset)):
                if left <= cand_x < right and top <= cand_y < bottom and (cand_x, cand_y) != point:
                    return (cand_x, cand_y)
        return None

    def _validated_pointer_point(self, x: int, y: int, hwnd: int | None) -> tuple[int, int]:
        if not self._has_window_target():
            return int(x), int(y)
        window = self._require_window()
        rect = self._win32_window_rect(hwnd) if hwnd is not None else self._wrapper_window_rect(window)
        if rect is None:
            raise LookupError("Cannot verify the active bound Windows rectangle for explicit pointer coordinates.")
        left, top, right, bottom = rect
        if right <= left or bottom <= top:
            raise LookupError(f"Windows bound window has non-positive bounds ({left}, {top}, {right}, {bottom}).")
        if not (left <= x < right and top <= y < bottom) and not self._point_in_authorized_popup(x, y, hwnd):
            raise LookupError(f"Windows pointer coordinate ({x}, {y}) is outside the bound window bounds ({left}, {top}, {right}, {bottom}).")
        return int(x), int(y)

    def _wrapper_window_rect(self, window: Any) -> _WindowRect | None:
        rect = self._element_rectangle(window)
        if rect is None:
            return None
        return rect["left"], rect["top"], rect["right"], rect["bottom"]

    def _primary_screen_size(self, window: Any = None) -> tuple[int, int] | None:
        if os.name == "nt":
            with suppress(Exception):
                import ctypes

                user32 = ctypes.windll.user32
                width = int(user32.GetSystemMetrics(0))
                height = int(user32.GetSystemMetrics(1))
                if width > 0 and height > 0:
                    return width, height
        if window is not None:
            rect = self._wrapper_window_rect(window)
            if rect is not None and rect[2] > 0 and rect[3] > 0:
                return max(rect[2], rect[2] - rect[0]), max(rect[3], rect[3] - rect[1])
        return None

    def _mouse_source_point(self, params: WindowsDragToParams, *, hwnd: int | None = None) -> tuple[tuple[int, int], bool]:
        if params.source.locator is not None:
            locator = params.source.locator.model_dump(mode="python", exclude_none=True)
            return self._resolve_locator_point(locator, anchor=params.source.anchor, hwnd=hwnd, validate_center=False)
        point = params.source.point
        if point is None:
            raise ValueError("Windows drag source is missing.")
        return self._validated_pointer_point(point.x, point.y, hwnd), False

    def _mouse_destination_point(self, params: WindowsDragToParams, start: tuple[int, int], *, hwnd: int | None = None) -> tuple[tuple[int, int], bool]:
        destination = params.destination
        if destination.locator is not None:
            locator = destination.locator.model_dump(mode="python", exclude_none=True)
            return self._resolve_locator_point(locator, anchor=destination.anchor, hwnd=hwnd, validate_center=False)
        if destination.point is not None:
            return self._validated_pointer_point(destination.point.x, destination.point.y, hwnd), False
        offset = destination.offset
        if offset is None:
            raise ValueError("Windows drag destination is missing.")
        if params.source.point is not None:
            return self._validated_pointer_point(start[0] + offset.x, start[1] + offset.y, hwnd), False
        return (start[0] + offset.x, start[1] + offset.y), False

    def _drag_path(self, start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
        distance = hypot(end[0] - start[0], end[1] - start[1])
        steps = max(1, ceil(distance / MOUSE_DRAG_STEP_PIXELS))
        return [
            (
                round(start[0] + (end[0] - start[0]) * index / steps),
                round(start[1] + (end[1] - start[1]) * index / steps),
            )
            for index in range(1, steps + 1)
        ]

    def _extract_window_handle(self, window: Any = None) -> int | None:
        if window is not None:
            spec_query = self._window_specification_query(window)
            if spec_query is not None:
                query, _ = spec_query
                criteria_handle = query.get("handle")
                if isinstance(criteria_handle, int) and not isinstance(criteria_handle, bool) and criteria_handle > 0:
                    return criteria_handle
                with suppress(Exception):
                    from pywinauto import findwindows

                    elem = findwindows.find_element(**query)
                    elem_handle = getattr(elem, "handle", None)
                    if isinstance(elem_handle, int) and not isinstance(elem_handle, bool) and elem_handle > 0:
                        return elem_handle
            else:
                direct = getattr(window, "handle", None)
                if isinstance(direct, int) and direct > 0:
                    return direct
                info = getattr(window, "element_info", None)
                info_handle = getattr(info, "handle", None)
                if isinstance(info_handle, int) and info_handle > 0:
                    return info_handle
                wrapper_fn = getattr(window, "wrapper_object", None)
                if callable(wrapper_fn):
                    wrapper = self._safe_call(wrapper_fn)
                    if wrapper is not None and wrapper is not window:
                        wrapped_handle = getattr(wrapper, "handle", None)
                        if isinstance(wrapped_handle, int) and wrapped_handle > 0:
                            return wrapped_handle
                        wrapped_info = getattr(getattr(wrapper, "element_info", None), "handle", None)
                        if isinstance(wrapped_info, int) and wrapped_info > 0:
                            return wrapped_info
        if isinstance(self._bound_handle, int) and self._bound_handle > 0:
            return self._bound_handle
        return None

    def _real_window_handle(self, window: Any) -> int | None:
        hwnd = self._extract_window_handle(window)
        if hwnd is not None and self._is_win32_window(hwnd):
            return hwnd
        if type(window).__module__.startswith("pywinauto."):
            raise RuntimeError(f"The Windows target no longer has a valid native window handle (hwnd={hwnd}).")
        # Injected wrappers may not have a native window at all.
        return None

    def _has_window_target(self) -> bool:
        if self.app_path is not None or self.window_title_re is not None or self._bound_handle is not None:
            return True
        return "_resolve_main_window" in self.__dict__ or "_require_window" in self.__dict__

    def _ensure_window_foreground_if_configured(self) -> int | None:
        if not self._has_window_target():
            return None
        _, hwnd = self._ensure_window_foreground()
        return hwnd

    def _ensure_window_foreground(self, window: Any = None) -> tuple[Any, int | None]:
        if window is None:
            window = self._require_window()
        hwnd = self._real_window_handle(window)
        if hwnd is not None:
            if self._is_window_iconic(hwnd):
                self._restore_window(hwnd)
            elif self._is_target_foreground_during_activation(hwnd):
                self._set_focus_error = "not_called"
                return window, hwnd
        else:
            is_minimized = getattr(window, "is_minimized", None)
            restore = getattr(window, "restore", None)
            minimized = bool(is_minimized()) if callable(is_minimized) else bool(is_minimized)
            if minimized and callable(restore):
                restore()
        set_focus = getattr(window, "set_focus", None)
        if callable(set_focus):
            self._action_set_focus_attempted = True
            self._set_focus_error = _focus_request_outcome(set_focus)
        else:
            self._set_focus_error = "not_called"
        if hwnd is not None:
            self._wait_for_foreground(hwnd)
        return window, hwnd

    def _is_target_foreground_during_activation(self, hwnd: int) -> bool:
        # A popup may close between its PID and owner queries. Fall back to activation/retry only during activation.
        try:
            return self._is_target_foreground(hwnd)
        except _PopupWindowDisappearedError:
            return False
        except OSError as exc:
            if getattr(exc, "winerror", None) != _ERROR_INVALID_WINDOW_HANDLE:
                raise
            return False

    def _wait_for_foreground(self, hwnd: int) -> None:
        self._observed_foreground_hwnd = None
        deadline = time.monotonic() + _FOREGROUND_WAIT_SECONDS
        while time.monotonic() < deadline:
            verified = self._is_target_foreground_during_activation(hwnd)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if verified:
                return
            time.sleep(min(remaining, _FOREGROUND_POLL_SECONDS))
        raise self._foreground_error(hwnd, phase="activation_wait")

    def _require_foreground(self, hwnd: int | None) -> None:
        if hwnd is None or self._is_target_foreground(hwnd):
            return
        if not self._action_set_focus_attempted and not self._action_pre_dispatch_recovered and self._set_focus_error == "not_called" and not self._is_window_iconic(hwnd):
            fg_hwnd = self._observed_foreground_hwnd
            target_pid = _probe_foreground_diagnostic(self._window_process_id, hwnd)
            fg_pid = _probe_foreground_diagnostic(self._window_process_id, fg_hwnd) if fg_hwnd else None
            if target_pid is not None and fg_pid is not None and fg_pid != target_pid:
                window = self._require_window()
                if callable(getattr(window, "set_focus", None)):
                    self._action_pre_dispatch_recovered = True
                    self._ensure_window_foreground(window)
                    if self._is_target_foreground(hwnd):
                        return
        raise self._foreground_error(hwnd, phase="pre_dispatch")

    def _is_target_foreground(self, hwnd: int) -> bool:
        self._observed_foreground_hwnd = None
        if self._bound_handle in (None, hwnd) and not self._is_window_iconic(hwnd):
            foreground = self._foreground_window_handle()
            self._observed_foreground_hwnd = foreground
            if foreground == hwnd:
                return True
            target_pid = self._window_process_id(hwnd)
            if target_pid is not None:
                try:
                    owned = self._is_owned_popup(foreground, hwnd, target_pid)
                except _PopupWindowDisappearedError:
                    current = self._foreground_window_handle()
                    self._observed_foreground_hwnd = current
                    if current == hwnd or (current not in (0, foreground) and self._is_owned_popup(current, hwnd, target_pid)):
                        return True
                    raise
                except OSError as exc:
                    if getattr(exc, "winerror", None) != _ERROR_INVALID_WINDOW_HANDLE:
                        raise
                    current = self._foreground_window_handle()
                    self._observed_foreground_hwnd = current
                    if current == hwnd or (current not in (0, foreground) and self._is_owned_popup(current, hwnd, target_pid)):
                        return True
                    raise
                if owned:
                    current = self._foreground_window_handle()
                    self._observed_foreground_hwnd = current
                    if current in (foreground, hwnd):
                        return True
                    try:
                        return self._is_owned_popup(current, hwnd, target_pid)
                    except _PopupWindowDisappearedError:
                        return False
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != _ERROR_INVALID_WINDOW_HANDLE:
                            raise
                        return False
        return False

    def _foreground_error(self, hwnd: int, *, phase: str) -> RuntimeError:
        # Preserve the gate's observation; only sample anew if the gate never read the foreground.
        fg_hwnd = self._observed_foreground_hwnd
        fg_source = "gate"
        if fg_hwnd is None:
            fg_source = "diagnostic"
            fg_hwnd = _probe_foreground_diagnostic(self._foreground_window_handle)
        target_pid = _probe_foreground_diagnostic(self._window_process_id, hwnd)
        target_iconic = _probe_foreground_diagnostic(self._is_window_iconic, hwnd)
        fg_pid = _probe_foreground_diagnostic(self._window_process_id, fg_hwnd) if fg_hwnd else None
        fg_owner = _probe_foreground_diagnostic(self._window_owner_handle, fg_hwnd) if fg_hwnd else None
        fg_class = _probe_foreground_diagnostic(self._window_class_name, fg_hwnd) if fg_hwnd else None
        process_path = _probe_foreground_diagnostic(self._process_executable_path, fg_pid) if fg_pid else None
        fg_process = self._foreground_diagnostic_token(ntpath.basename(process_path)) if process_path else None
        return RuntimeError(
            f"{_FOREGROUND_ERROR.format(hwnd=hwnd)} phase={phase} target_pid={target_pid} target_iconic={target_iconic}"
            f" fg_hwnd={fg_hwnd} fg_source={fg_source} fg_pid={fg_pid} fg_process={fg_process} fg_class={self._foreground_diagnostic_token(fg_class)}"
            f" fg_owner_hwnd={fg_owner} set_focus_error={self._set_focus_error}"
        )

    def _foreground_diagnostic_token(self, value: str | None) -> str | None:
        if not value or len(value) > 255 or any(ord(char) < 32 or char in "/\\:" for char in value):
            return None
        if any(secret and secret in value for secret in self._snapshot_secret_values):
            return None
        return quote(value, safe="#", errors="surrogatepass")

    def _window_class_name(self, hwnd: int) -> str:
        from win32gui import GetClassName

        return GetClassName(hwnd)

    def _window_title_text(self, hwnd: int) -> str:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return ""
        from win32gui import GetWindowText

        return GetWindowText(hwnd) or ""

    def _is_win32_window_enabled(self, hwnd: int) -> bool:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return True
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        is_window = user32.IsWindow
        is_window.argtypes = [wintypes.HWND]
        is_window.restype = wintypes.BOOL
        if not is_window(hwnd):
            return True
        is_enabled = user32.IsWindowEnabled
        is_enabled.argtypes = [wintypes.HWND]
        is_enabled.restype = wintypes.BOOL
        if bool(is_enabled(hwnd)):
            return True
        # Re-verify window existence so a handle destroyed mid-call is not misclassified as modal-disabled.
        return not bool(is_window(hwnd))

    def _virtual_screen_rect(self) -> _WindowRect | None:
        if os.name != "nt":
            return None
        import ctypes

        with suppress(Exception):
            user32 = ctypes.windll.user32
            left = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
            top = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
            width = int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
            height = int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
            if width > 0 and height > 0:
                return left, top, left + width, top + height
        return None

    def _is_window_cloaked(self, hwnd: int) -> bool:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return False
        import ctypes
        from ctypes import wintypes

        cloaked = wintypes.DWORD(0)
        with suppress(Exception):
            dwm_get_attr = ctypes.windll.dwmapi.DwmGetWindowAttribute
            dwm_get_attr.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
            dwm_get_attr.restype = ctypes.c_long
            if dwm_get_attr(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                return bool(cloaked.value)
        return False

    def _is_win32_window(self, hwnd: int) -> bool:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        is_window = user32.IsWindow
        is_window.argtypes = [wintypes.HWND]
        is_window.restype = wintypes.BOOL
        return bool(is_window(hwnd))

    def _is_win32_window_visible(self, hwnd: int) -> bool:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        is_visible = user32.IsWindowVisible
        is_visible.argtypes = [wintypes.HWND]
        is_visible.restype = wintypes.BOOL
        return bool(is_visible(hwnd))

    def _is_window_iconic(self, hwnd: int) -> bool:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        is_iconic = user32.IsIconic
        is_iconic.argtypes = [wintypes.HWND]
        is_iconic.restype = wintypes.BOOL
        return bool(is_iconic(hwnd))

    def _restore_window(self, hwnd: int, *, activate: bool = True) -> None:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        show_window = user32.ShowWindow
        show_window.argtypes = [wintypes.HWND, ctypes.c_int]
        show_window.restype = wintypes.BOOL
        show_window(hwnd, SW_RESTORE if activate else SW_SHOWNOACTIVATE)

    def _minimize_window_no_activate(self, hwnd: int) -> None:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        show_window = user32.ShowWindow
        show_window.argtypes = [wintypes.HWND, ctypes.c_int]
        show_window.restype = wintypes.BOOL
        show_window(hwnd, SW_SHOWMINNOACTIVE)

    def _foreground_window_handle(self) -> int:
        if os.name != "nt":
            return 0
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        get_fg = user32.GetForegroundWindow
        get_fg.argtypes = []
        get_fg.restype = wintypes.HWND
        fg = get_fg()
        return int(fg) if fg else 0

    def _window_process_id(self, hwnd: int) -> int | None:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return None
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        get_pid = user32.GetWindowThreadProcessId
        get_pid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        get_pid.restype = wintypes.DWORD
        pid = wintypes.DWORD(0)
        thread_id = get_pid(hwnd, ctypes.byref(pid))
        if not thread_id or pid.value <= 0:
            return None
        return int(pid.value)

    def _host_frame_core_window_pids(self, hwnd: int) -> list[int]:
        if os.name != "nt" or not isinstance(hwnd, int) or isinstance(hwnd, bool) or hwnd <= 0:
            return []
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_child_windows = user32.EnumChildWindows
        enum_child_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_child_windows.argtypes = [wintypes.HWND, enum_child_proc, wintypes.LPARAM]
        enum_child_windows.restype = wintypes.BOOL
        get_class_name = user32.GetClassNameW
        get_class_name.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        get_class_name.restype = ctypes.c_int
        class_buf = ctypes.create_unicode_buffer(256)
        found: list[int] = []
        seen: set[int] = set()

        def _callback(child_hwnd: int, _lparam: int) -> bool:
            length = get_class_name(child_hwnd, class_buf, len(class_buf))
            if length > 0 and class_buf.value.casefold() == _UWP_CORE_WINDOW_CLASS:
                child_pid = self._window_process_id(int(child_hwnd))
                if child_pid is not None and child_pid not in seen:
                    seen.add(child_pid)
                    found.append(child_pid)
            return True

        with suppress(OSError):
            enum_child_windows(hwnd, enum_child_proc(_callback), 0)
        return found

    def _win32_window_rect(self, hwnd: int) -> _WindowRect | None:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return None
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        get_rect = user32.GetWindowRect
        get_rect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        get_rect.restype = wintypes.BOOL
        rect = wintypes.RECT()
        if not get_rect(hwnd, ctypes.byref(rect)):
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)

    def _window_owner_handle(self, hwnd: int) -> int:
        import ctypes

        get_window = _get_window_api()
        ctypes.set_last_error(0)
        owner = get_window(hwnd, GW_OWNER)
        if not owner:
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)
            if not self._is_win32_window(hwnd):
                raise _PopupWindowDisappearedError(f"Window disappeared during Win32 popup ownership check (hwnd={hwnd}).")
            return 0
        return int(owner)

    def _is_same_target_executable_pid(self, pid: int, target_pid: int) -> bool:
        if pid == target_pid:
            return True
        target_exe = self._safe_normalized_process_path(target_pid)
        if target_exe is None:
            return False
        return self._safe_normalized_process_path(pid) == target_exe

    def _rects_intersect(self, first: _WindowRect, second: _WindowRect) -> bool:
        f_left, f_top, f_right, f_bottom = first
        s_left, s_top, s_right, s_bottom = second
        if f_right <= f_left or f_bottom <= f_top or s_right <= s_left or s_bottom <= s_top:
            return False
        return not (f_right <= s_left or f_left >= s_right or f_bottom <= s_top or f_top >= s_bottom)

    def _is_system_menu_window(self, candidate: int, target_pid: int) -> bool:
        if candidate <= 0 or self._window_process_id(candidate) != target_pid:
            return False
        if not self._is_win32_window_visible(candidate):
            return False
        try:
            class_name = self._window_class_name(candidate)
        except Exception:  # noqa: BLE001 - treat inaccessible/disappeared windows as non-menu.
            return False
        return class_name == _SYSTEM_MENU_WINDOW_CLASS

    def _is_hidden_owner_bound_window(self, hwnd: int) -> bool:
        owner = self._window_owner_handle(hwnd)
        return owner > 0 and not self._is_win32_window_visible(owner)

    def _is_post_launch_same_pid_overlay(self, candidate: int, hwnd: int, target_pid: int, *, owner_verified_zero: bool = False) -> bool:
        if not self._launched or candidate <= 0 or candidate == hwnd or candidate in self._pre_existing_handles:
            return False
        cand_pid = self._window_process_id(candidate)
        if cand_pid is None:
            return False
        if not owner_verified_zero and self._window_owner_handle(candidate) != 0:
            return False
        cand_rect = self._win32_window_rect(candidate)
        if cand_rect is None:
            return False
        if self._is_hidden_owner_bound_window(hwnd):
            if not self._is_same_target_executable_pid(cand_pid, target_pid):
                return False
            left, top, right, bottom = cand_rect
            return (right - left) >= _MIN_HIDDEN_OWNER_WIDGET_EXTENT and (bottom - top) >= _MIN_HIDDEN_OWNER_WIDGET_EXTENT
        if cand_pid != target_pid:
            return False
        base_rect = self._win32_window_rect(hwnd)
        if base_rect is None:
            return False
        return self._rects_intersect(base_rect, cand_rect)

    def _is_post_launch_hidden_owner_widget(self, candidate: int, hwnd: int, target_pid: int, *, first_owner: int) -> bool:
        if not self._launched or candidate <= 0 or candidate == hwnd or candidate in self._pre_existing_handles:
            return False
        if first_owner <= 0:
            return False
        cand_pid = self._window_process_id(candidate)
        if cand_pid is None or not self._is_same_target_executable_pid(cand_pid, target_pid):
            return False
        owner_pid = self._window_process_id(first_owner)
        if owner_pid is None or not self._is_same_target_executable_pid(owner_pid, target_pid):
            return False
        if self._is_win32_window_visible(first_owner):
            return False
        cand_rect = self._win32_window_rect(candidate)
        if cand_rect is None:
            return False
        left, top, right, bottom = cand_rect
        return (right - left) >= _MIN_HIDDEN_OWNER_WIDGET_EXTENT and (bottom - top) >= _MIN_HIDDEN_OWNER_WIDGET_EXTENT

    def _is_same_process_owned_chain(self, candidate: int, hwnd: int, target_pid: int) -> bool:
        seen: set[int] = set()
        current = candidate
        while current != hwnd:
            if not current or current in seen or len(seen) >= 2048:
                return False
            cand_pid = self._window_process_id(current)
            if cand_pid is None or not self._is_same_target_executable_pid(cand_pid, target_pid):
                return False
            seen.add(current)
            current = self._window_owner_handle(current)
        return current == hwnd

    def _is_target_or_owned_modal_disabled(self, hwnd: int, target_pid: int) -> bool:
        if not self._is_win32_window_enabled(hwnd):
            return True
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0:
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_windows = user32.EnumWindows
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_windows.argtypes = [enum_proc, wintypes.LPARAM]
        enum_windows.restype = wintypes.BOOL
        found_disabled = False

        def _callback(candidate: int, _lparam: int) -> bool:
            nonlocal found_disabled
            cand = int(candidate)
            if cand <= 0 or cand == hwnd:
                return True
            if not self._is_win32_window_visible(cand) or self._is_window_iconic(cand):
                return True
            with suppress(_PopupWindowDisappearedError, OSError):
                if self._is_same_process_owned_chain(cand, hwnd, target_pid) and not self._is_win32_window_enabled(cand):
                    found_disabled = True
                    return False
            return True

        with suppress(OSError):
            enum_windows(enum_proc(_callback), 0)
        return found_disabled

    def _has_valid_external_popup_owner(
        self,
        candidate: int,
        hwnd: int,
        target_pid: int,
        cand_pid: int | None,
    ) -> bool:
        seen: set[int] = {candidate}
        try:
            current = self._window_owner_handle(candidate)
        except (_PopupWindowDisappearedError, OSError, LookupError):
            return False
        while current not in (0, hwnd):
            if current in seen or len(seen) >= 64:
                return False
            seen.add(current)
            try:
                owner_pid = self._window_process_id(current)
            except Exception:  # noqa: BLE001 -- treat unreadable owner PID as unverified.
                return False
            if owner_pid is None:
                return False
            if self._is_same_target_executable_pid(owner_pid, target_pid):
                try:
                    return self._is_same_process_owned_chain(current, hwnd, target_pid)
                except (_PopupWindowDisappearedError, OSError, LookupError):
                    return False
            if cand_pid is not None and owner_pid == cand_pid and not self._is_win32_window_visible(current):
                try:
                    current = self._window_owner_handle(current)
                except (_PopupWindowDisappearedError, OSError, LookupError):
                    return False
                continue
            return False
        return True

    def _is_external_popup(
        self,
        candidate: int,
        hwnd: int,
        target_pid: int,
    ) -> bool:
        if not self._compiled_external_popup_rules or candidate <= 0 or candidate == hwnd:
            return False
        if not self._is_win32_window_visible(candidate) or self._is_window_iconic(candidate) or self._is_window_cloaked(candidate):
            return False
        class_name: str | None = None
        with suppress(Exception):
            class_name = self._window_class_name(candidate)
        if class_name in _EXTERNAL_POPUP_DENY_CLASSES:
            return False

        cand_pid: int | None = None
        pid_checked = False
        cand_process_name: str | None = None
        process_checked = False
        cand_title: str | None = None
        target_iconic: bool | None = None
        owner_validated: bool | None = None
        cache_key = (hwnd, target_pid)
        local_disabled: bool | None = self._scan_target_disabled_cache.get(cache_key) if self._scan_target_disabled_cache is not None else None

        for rule, compiled_title_re in self._compiled_external_popup_rules:
            if rule.lifecycle == "post_launch_only":
                if not self._launched or candidate in self._pre_existing_handles:
                    continue
            if rule.class_name is not None and class_name != rule.class_name:
                continue
            if rule.process_name is not None:
                if not process_checked:
                    process_checked = True
                    if not pid_checked:
                        pid_checked = True
                        with suppress(Exception):
                            cand_pid = self._window_process_id(candidate)
                    with suppress(Exception):
                        if cand_pid is not None:
                            exe_path = self._process_executable_path(cand_pid)
                            if exe_path:
                                cand_process_name = ntpath.basename(exe_path).casefold()
                if cand_process_name != rule.process_name.casefold():
                    continue
            if compiled_title_re is not None:
                if cand_title is None:
                    with suppress(Exception):
                        cand_title = self._window_title_text(candidate)
                    if cand_title is None:
                        cand_title = ""
                if compiled_title_re.search(cand_title) is None:
                    continue
            if rule.require_target_disabled:
                if local_disabled is None:
                    local_disabled = self._is_target_or_owned_modal_disabled(hwnd, target_pid)
                    if self._scan_target_disabled_cache is not None:
                        self._scan_target_disabled_cache[cache_key] = local_disabled
                if not local_disabled:
                    continue
            if target_iconic is None:
                target_iconic = self._is_window_iconic(hwnd)
            if target_iconic:
                return False
            if owner_validated is None:
                if not pid_checked:
                    pid_checked = True
                    with suppress(Exception):
                        cand_pid = self._window_process_id(candidate)
                owner_validated = self._has_valid_external_popup_owner(candidate, hwnd, target_pid, cand_pid)
            return owner_validated
        return False

    def _is_owned_popup(
        self,
        candidate: int,
        hwnd: int,
        target_pid: int,
    ) -> bool:
        if candidate <= 0:
            return False
        if candidate == hwnd:
            return True
        seen: set[int] = set()
        current = candidate
        first_owner: int | None = None
        while current != hwnd:
            if not current or current in seen or len(seen) >= 2048:
                break
            cand_pid = self._window_process_id(current)
            if cand_pid is None or not self._is_same_target_executable_pid(cand_pid, target_pid):
                break
            seen.add(current)
            owner = self._window_owner_handle(current)
            if current == candidate:
                first_owner = owner
            current = owner
        if current == hwnd:
            return True
        if self._is_system_menu_window(candidate, target_pid):
            return True
        if first_owner is not None and first_owner != 0:
            if self._is_post_launch_hidden_owner_widget(candidate, hwnd, target_pid, first_owner=first_owner):
                return True
        elif self._is_post_launch_same_pid_overlay(candidate, hwnd, target_pid, owner_verified_zero=(first_owner == 0)):
            return True
        return self._is_external_popup(candidate, hwnd, target_pid)

    def _enumerate_visible_system_menu_handles(self, hwnd: int, target_pid: int) -> list[int]:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0 or not self._window_handle_exists(hwnd):
            return []
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_windows = user32.EnumWindows
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_windows.argtypes = [enum_proc, wintypes.LPARAM]
        enum_windows.restype = wintypes.BOOL
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = [wintypes.HWND]
        is_window_visible.restype = wintypes.BOOL

        menus: list[int] = []

        def _callback(candidate: int, _lparam: int) -> bool:
            cand = int(candidate)
            if cand <= 0 or cand == hwnd:
                return True
            if not is_window_visible(cand) or self._is_window_iconic(cand):
                return True
            if self._is_system_menu_window(cand, target_pid):
                menus.append(cand)
            return True

        with suppress(OSError):
            enum_windows(enum_proc(_callback), 0)
        return menus

    def _active_system_menu_windows(self, window: Any) -> list[Any]:
        hwnd = self._real_window_handle(window)
        if hwnd is None:
            return []
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            return []
        handles = self._enumerate_visible_system_menu_handles(hwnd, target_pid)
        if not handles:
            return []
        result: list[Any] = []
        with suppress(Exception):
            application_cls = self._application_cls()
            for menu_hwnd in handles:
                with suppress(Exception):
                    connected = application_cls(backend=self.backend_kind).connect(handle=menu_hwnd)
                    result.append(connected.window(handle=menu_hwnd).wrapper_object())
        return result

    def _active_auxiliary_windows(self, window: Any) -> list[Any]:
        result: list[Any] = []
        seen_handles: set[int] = set()
        for menu_window in self._active_system_menu_windows(window):
            result.append(menu_window)
            menu_hwnd = self._extract_window_handle(menu_window)
            if menu_hwnd is not None:
                seen_handles.add(menu_hwnd)

        hwnd = self._real_window_handle(window)
        if hwnd is None:
            return result
        seen_handles.add(hwnd)
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            return result
        popups = self._enumerate_visible_owned_popups(hwnd, target_pid, base_rect=None)
        if not popups:
            return result
        with suppress(Exception):
            application_cls = self._application_cls()
            for popup_hwnd, _rect in reversed(popups):
                if popup_hwnd in seen_handles:
                    continue
                seen_handles.add(popup_hwnd)
                with suppress(Exception):
                    connected = application_cls(backend=self.backend_kind).connect(handle=popup_hwnd)
                    result.append(connected.window(handle=popup_hwnd).wrapper_object())
        return result

    def _enumerate_visible_owned_popups(self, hwnd: int, target_pid: int, base_rect: _WindowRect | None) -> list[tuple[int, _WindowRect]]:
        if os.name != "nt" or not isinstance(hwnd, int) or hwnd <= 0 or not self._window_handle_exists(hwnd):
            return []
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_windows = user32.EnumWindows
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_windows.argtypes = [enum_proc, wintypes.LPARAM]
        enum_windows.restype = wintypes.BOOL
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = [wintypes.HWND]
        is_window_visible.restype = wintypes.BOOL

        popups_top_to_bottom: list[tuple[int, _WindowRect]] = []
        owns_scan_cache = self._scan_target_disabled_cache is None
        if owns_scan_cache:
            self._scan_target_disabled_cache = {}

        def _callback(candidate: int, _lparam: int) -> bool:
            cand = int(candidate)
            if cand <= 0:
                return True
            if cand == hwnd:
                # EnumWindows iterates top-to-bottom in Z-order; stop at hwnd so windows behind hwnd are excluded.
                return False
            if not is_window_visible(cand) or self._is_window_iconic(cand) or self._is_window_cloaked(cand):
                return True
            try:
                if not self._is_owned_popup(cand, hwnd, target_pid):
                    return True
            except (_PopupWindowDisappearedError, OSError):
                return True
            popup_rect = self._win32_window_rect(cand)
            if popup_rect is None:
                return True
            p_left, p_top, p_right, p_bottom = popup_rect
            if p_right <= p_left or p_bottom <= p_top:
                return True
            if base_rect is not None and not self._rects_intersect(popup_rect, base_rect):
                return True
            popups_top_to_bottom.append((cand, popup_rect))
            return True

        try:
            with suppress(OSError):
                enum_windows(enum_proc(_callback), 0)
        finally:
            if owns_scan_cache:
                self._scan_target_disabled_cache = None
        popups_top_to_bottom.reverse()
        return popups_top_to_bottom

    def _capture_verified_popups(
        self,
        hwnd: int,
        target_pid: int,
        filter_rect: _WindowRect | None,
    ) -> list[tuple[_WindowRect, Any]]:
        captured: list[tuple[_WindowRect, Any]] = []
        owns_scan_cache = self._scan_target_disabled_cache is None
        if owns_scan_cache:
            self._scan_target_disabled_cache = {}
        try:
            for popup_hwnd, popup_rect in self._enumerate_visible_owned_popups(hwnd, target_pid, filter_rect):
                popup_image: Any | None = None
                accepted = False
                try:
                    with suppress(Exception):
                        popup_image = self._capture_window_via_print_window(popup_hwnd)
                        popup_pid = self._window_process_id(popup_hwnd)
                        if popup_pid is None or (popup_pid != target_pid and not self._is_owned_popup(popup_hwnd, hwnd, target_pid)):
                            continue
                        captured.append((popup_rect, popup_image))
                        accepted = True
                finally:
                    if popup_image is not None and not accepted:
                        with suppress(Exception):
                            popup_image.close()
        finally:
            if owns_scan_cache:
                self._scan_target_disabled_cache = None
        return captured

    @staticmethod
    def _union_within_canvas_budget(rect: _WindowRect) -> bool:
        width = rect[2] - rect[0]
        height = rect[3] - rect[1]
        return 0 < width <= _MAX_COMPOSITE_CANVAS_SIDE and 0 < height <= _MAX_COMPOSITE_CANVAS_SIDE and (width * height) <= _MAX_COMPOSITE_CANVAS_PIXELS

    def _composite_owned_popups(
        self,
        base_image: Any,
        hwnd: int,
        target_pid: int,
        base_rect: _WindowRect,
        *,
        expand_canvas: bool = False,
    ) -> Any:
        captured = self._capture_verified_popups(hwnd, target_pid, base_rect if not expand_canvas else None)
        if not captured:
            return base_image

        try:
            if not expand_canvas:
                base_left, base_top, _base_right, _base_bottom = base_rect
                for popup_rect, popup_image in captured:
                    base_image.paste(popup_image, (popup_rect[0] - base_left, popup_rect[1] - base_top))
                return base_image

            virt_rect = self._virtual_screen_rect()
            union_rect = base_rect
            eligible: list[tuple[_WindowRect, Any]] = []
            for popup_rect, popup_image in captured:
                if virt_rect is not None and not self._rects_intersect(popup_rect, virt_rect):
                    continue
                candidate_union = (
                    min(union_rect[0], popup_rect[0]),
                    min(union_rect[1], popup_rect[1]),
                    max(union_rect[2], popup_rect[2]),
                    max(union_rect[3], popup_rect[3]),
                )
                if not self._union_within_canvas_budget(candidate_union):
                    continue
                union_rect = candidate_union
                eligible.append((popup_rect, popup_image))

            if not eligible:
                return base_image

            min_left, min_top, max_right, max_bottom = union_rect
            base_left, base_top, _base_right, _base_bottom = base_rect
            result_image = base_image
            if union_rect != base_rect:
                from PIL import Image

                try:
                    canvas = Image.new(base_image.mode, (max_right - min_left, max_bottom - min_top))
                    canvas.paste(base_image, (base_left - min_left, base_top - min_top))
                except Exception:
                    with suppress(Exception):
                        base_image.close()
                    raise
                with suppress(Exception):
                    base_image.close()
                result_image = canvas

            for popup_rect, popup_image in eligible:
                result_image.paste(popup_image, (popup_rect[0] - min_left, popup_rect[1] - min_top))
            return result_image
        finally:
            for _popup_rect, popup_image in captured:
                with suppress(Exception):
                    popup_image.close()

    def _capture_window_via_print_window(self, hwnd: int) -> Any:
        if os.name != "nt":
            raise RuntimeError(f"Win32 PrintWindow capture is only supported on Windows (hwnd={hwnd}).")
        import ctypes
        from ctypes import wintypes

        try:
            from PIL import Image
        except ImportError as exc:
            raise ConfigurationError(
                "Pillow is required for Windows PrintWindow screenshots.",
                context={"action": "Reinstall or repair fsq-agent."},
            ) from exc

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        rect = self._win32_window_rect(hwnd)
        if rect is None:
            raise RuntimeError(f"Failed to read window bounds for Win32 PrintWindow capture (hwnd={hwnd}).")
        width = rect[2] - rect[0]
        height = rect[3] - rect[1]
        if width <= 0 or height <= 0:
            raise RuntimeError(f"Window has non-positive dimensions ({width}x{height}) for Win32 PrintWindow capture (hwnd={hwnd}).")

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        get_window_dc = user32.GetWindowDC
        get_window_dc.argtypes = [wintypes.HWND]
        get_window_dc.restype = wintypes.HDC

        release_dc = user32.ReleaseDC
        release_dc.argtypes = [wintypes.HWND, wintypes.HDC]
        release_dc.restype = ctypes.c_int

        print_window = user32.PrintWindow
        print_window.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        print_window.restype = wintypes.BOOL

        create_compatible_dc = gdi32.CreateCompatibleDC
        create_compatible_dc.argtypes = [wintypes.HDC]
        create_compatible_dc.restype = wintypes.HDC

        delete_dc = gdi32.DeleteDC
        delete_dc.argtypes = [wintypes.HDC]
        delete_dc.restype = wintypes.BOOL

        create_compatible_bitmap = gdi32.CreateCompatibleBitmap
        create_compatible_bitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        create_compatible_bitmap.restype = wintypes.HBITMAP

        select_object = gdi32.SelectObject
        select_object.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        select_object.restype = wintypes.HGDIOBJ

        delete_object = gdi32.DeleteObject
        delete_object.argtypes = [wintypes.HGDIOBJ]
        delete_object.restype = wintypes.BOOL

        get_di_bits = gdi32.GetDIBits
        get_di_bits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        get_di_bits.restype = ctypes.c_int

        wnd_dc = None
        mem_dc = None
        bitmap = None
        prev_obj = None
        try:
            wnd_dc = get_window_dc(hwnd)
            if not wnd_dc:
                raise RuntimeError(f"GetWindowDC failed for Win32 PrintWindow capture (hwnd={hwnd}).")
            mem_dc = create_compatible_dc(wnd_dc)
            if not mem_dc:
                raise RuntimeError(f"CreateCompatibleDC failed for Win32 PrintWindow capture (hwnd={hwnd}).")
            bitmap = create_compatible_bitmap(wnd_dc, width, height)
            if not bitmap:
                raise RuntimeError(f"CreateCompatibleBitmap failed for Win32 PrintWindow capture (hwnd={hwnd}).")
            prev_obj = select_object(mem_dc, bitmap)
            if not prev_obj:
                raise RuntimeError(f"SelectObject failed for Win32 PrintWindow capture (hwnd={hwnd}).")
            if not print_window(hwnd, mem_dc, PW_RENDERFULLCONTENT):
                raise RuntimeError(f"Win32 PrintWindow(PW_RENDERFULLCONTENT) failed for the bound window (hwnd={hwnd}).")

            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = width
            bmi.biHeight = -height
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = BI_RGB
            buf_size = width * height * 4
            raw_buf = ctypes.create_string_buffer(buf_size)
            scanlines = get_di_bits(mem_dc, bitmap, 0, height, raw_buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if scanlines != height:
                raise RuntimeError(f"GetDIBits returned {scanlines}/{height} scanlines for Win32 PrintWindow capture (hwnd={hwnd}).")
            raw_bytes = raw_buf.raw
        finally:
            if mem_dc and prev_obj:
                with suppress(Exception):
                    select_object(mem_dc, prev_obj)
            if bitmap:
                with suppress(Exception):
                    delete_object(bitmap)
            if mem_dc:
                with suppress(Exception):
                    delete_dc(mem_dc)
            if wnd_dc:
                with suppress(Exception):
                    release_dc(hwnd, wnd_dc)

        return Image.frombuffer("RGBA", (width, height), raw_bytes, "raw", "BGRA", 0, 1).convert("RGB")

    def _require_window(self) -> Any:
        return self._resolve_main_window()

    def _control(self, params: BaseModel) -> Any:
        control, _ = self._control_with_retry_flag(params)
        return control

    def _control_with_retry_flag(self, params: BaseModel) -> tuple[Any, bool]:
        data = params.model_dump(mode="python", exclude_none=True)
        locator = data["locator"]
        if "_control_from_kwargs" in self.__dict__:
            return self._control_from_kwargs(locator), False
        return self._poll_control_from_kwargs(locator)

    def _control_from_kwargs(self, locator: dict[str, Any]) -> Any:
        control, _ = self._poll_control_from_kwargs(locator)
        return control

    def _poll_control_from_kwargs(self, locator: dict[str, Any], *, deadline: float | None = None) -> tuple[Any, bool]:
        if deadline is None:
            deadline = time.monotonic() + _LOCATOR_LOOKUP_TIMEOUT_SECONDS
        retried = False
        while True:
            try:
                return self._resolve_control_once(locator), retried
            except Exception as exc:
                if not isinstance(exc, LookupError) and not _is_transient_uia_com_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                retried = True
                time.sleep(min(remaining, _LOCATOR_LOOKUP_POLL_SECONDS))

    def _is_native_pywinauto_control(self, control: Any) -> bool:
        return self._native_uia_element(control) is not None or self._native_win32_hwnd(control) is not None

    def _should_prioritize_auxiliary_popups(self, window: Any) -> bool:
        hwnd = self._real_window_handle(window)
        if hwnd is None:
            return False
        if not self._is_win32_window_enabled(hwnd):
            return True
        if "_active_auxiliary_windows" in self.__dict__ or (os.name == "nt" and self._window_handle_exists(hwnd)):
            fg_hwnd = self._foreground_window_handle()
        else:
            return False
        if fg_hwnd <= 0 or fg_hwnd == hwnd:
            return False
        target_pid = self._window_process_id(hwnd)
        if target_pid is None:
            return False
        with suppress(_PopupWindowDisappearedError, OSError, LookupError):
            return self._is_owned_popup(fg_hwnd, hwnd, target_pid)
        return False

    def _resolve_in_main_window(self, window: Any, locator: dict[str, Any]) -> Any:
        if "title_re" in locator or bool(self._parent_locator_kwargs(locator)):
            return self._visible_control_from_locator(window, locator)
        kwargs: dict[str, Any] = {}
        title = locator.get("title")
        if isinstance(title, str):
            kwargs["title"] = title
        if isinstance(locator.get("control_type"), str):
            kwargs["control_type"] = locator["control_type"]
        if isinstance(locator.get("automation_id"), str):
            kwargs["auto_id"] = locator["automation_id"]
        if isinstance(locator.get("class_name"), str):
            kwargs["class_name"] = locator["class_name"]
        index = locator.get("index")
        kwargs["found_index"] = (index - 1) if isinstance(index, int) and index >= 1 else 0
        control = self._child_window(window=window, **kwargs)
        if control is not None and control.exists():
            return control.wrapper_object()
        raise self._control_lookup_error(kwargs)

    def _resolve_in_auxiliary_windows(self, aux_windows: list[Any], locator: dict[str, Any]) -> Any | None:
        exact_titles = not ("title_re" in locator or bool(self._parent_locator_kwargs(locator)))
        for aux_window in aux_windows:
            try:
                return self._visible_control_from_locator(
                    aux_window,
                    locator,
                    exact_control_titles=exact_titles,
                    allow_children_fallback=True,
                    include_self_in_parent_fallback=True,
                )
            except LookupError as exc:
                if "Multiple visible" in str(exc):
                    raise
        return None

    def _resolve_in_scope_children_fallback(self, scope: Any, locator: dict[str, Any], *, exact_control_titles: bool) -> Any | None:
        resolved_scope = self._resolve_scope_wrapper(scope)
        if not callable(getattr(resolved_scope, "children", None)):
            return None
        parent_kwargs = self._parent_locator_kwargs(locator)
        if parent_kwargs:
            if exact_control_titles and "title" in parent_kwargs:
                parent_kwargs["control_title"] = parent_kwargs.pop("title")
            parent_matches = self._children_fallback_controls(
                resolved_scope,
                title=parent_kwargs.get("title"),
                control_type=parent_kwargs.get("control_type"),
                class_name=parent_kwargs.get("class_name"),
                automation_id=parent_kwargs.get("automation_id"),
                title_re=parent_kwargs.get("title_re"),
                control_title=parent_kwargs.get("control_title"),
            )
            visible_parents = [control for control in parent_matches if self._control_is_visible(control)]
            if not visible_parents:
                return None
            if len(visible_parents) > 1:
                raise self._control_lookup_error(locator, "Multiple visible parent controls matched the Windows locator scope.")
            resolved_scope = visible_parents[0]

        target_kwargs = self._target_locator_kwargs(locator)
        if exact_control_titles and "title" in target_kwargs:
            target_kwargs["control_title"] = target_kwargs.pop("title")
        target_matches = self._children_fallback_controls(
            resolved_scope,
            title=target_kwargs.get("title"),
            control_type=target_kwargs.get("control_type"),
            class_name=target_kwargs.get("class_name"),
            automation_id=target_kwargs.get("automation_id"),
            title_re=target_kwargs.get("title_re"),
            control_title=target_kwargs.get("control_title"),
        )
        visible_controls = [control for control in target_matches if self._control_is_visible(control)]
        index = locator.get("index")
        if index is None:
            if len(visible_controls) == 1:
                return visible_controls[0]
            if len(visible_controls) > 1:
                raise self._control_lookup_error(locator, "Multiple visible Windows controls matched; refine the locator or supply an index.")
            return None
        if 1 <= index <= len(visible_controls):
            return visible_controls[index - 1]
        return None

    def _resolve_control_once(self, locator: dict[str, Any]) -> Any:
        window = self._require_window()
        exact_titles = not ("title_re" in locator or bool(self._parent_locator_kwargs(locator)))
        if self._should_prioritize_auxiliary_popups(window):
            found = self._resolve_in_auxiliary_windows(self._active_auxiliary_windows(window), locator)
            if found is not None:
                return found
            try:
                return self._resolve_in_main_window(window, locator)
            except LookupError as exc:
                if "Multiple visible" in str(exc):
                    raise
                fallback = self._resolve_in_scope_children_fallback(window, locator, exact_control_titles=exact_titles)
                if fallback is not None:
                    return fallback
                raise

        try:
            return self._resolve_in_main_window(window, locator)
        except LookupError as exc:
            if "Multiple visible" in str(exc):
                raise
            found = self._resolve_in_auxiliary_windows(self._active_auxiliary_windows(window), locator)
            if found is not None:
                return found
            fallback = self._resolve_in_scope_children_fallback(window, locator, exact_control_titles=exact_titles)
            if fallback is not None:
                return fallback
            raise

    @staticmethod
    def _extract_positive_rect_bounds(raw_rect: Any) -> tuple[int, int, int, int] | None:
        if raw_rect is None or not all(hasattr(raw_rect, attr) for attr in ("left", "top", "right", "bottom")):
            return None
        try:
            left, top, right, bottom = int(raw_rect.left), int(raw_rect.top), int(raw_rect.right), int(raw_rect.bottom)
        except (AttributeError, TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return (left, top, right, bottom)

    def _resolve_pointer_coords(self, params: Any, hwnd: int | None, *, validate_center: bool) -> tuple[tuple[int, int], bool]:
        point, retried, _bounds = self._resolve_pointer_coords_with_bounds(params, hwnd, validate_center=validate_center)
        return point, retried

    def _resolve_pointer_coords_with_bounds(
        self,
        params: Any,
        hwnd: int | None,
        *,
        validate_center: bool,
    ) -> tuple[tuple[int, int], bool, tuple[int, int, int, int] | None]:
        if "_control" in self.__dict__:
            control = self._control(params)
            anchor = getattr(params, "anchor", None)
            if anchor is not None:
                point, bounds = self._anchored_control_point_with_bounds(control, anchor, hwnd)
            else:
                point, bounds = self._control_center_with_bounds(control)
            return point, False, bounds
        data = params.model_dump(mode="python", exclude_none=True)
        return self._resolve_locator_point_with_bounds(
            data["locator"],
            anchor=getattr(params, "anchor", None),
            hwnd=hwnd,
            validate_center=validate_center,
        )

    def _resolve_locator_point(
        self,
        locator: dict[str, Any],
        *,
        anchor: WindowsAnchor | None,
        hwnd: int | None,
        validate_center: bool,
    ) -> tuple[tuple[int, int], bool]:
        point, retried, _bounds = self._resolve_locator_point_with_bounds(
            locator,
            anchor=anchor,
            hwnd=hwnd,
            validate_center=validate_center,
        )
        return point, retried

    def _read_control_positive_bounds(
        self,
        control: Any,
        *,
        propagate_errors: bool = False,
    ) -> tuple[int, int, int, int] | None:
        rect_fn = getattr(control, "rectangle", None)
        if not callable(rect_fn):
            return None
        if propagate_errors:
            raw_rect = rect_fn()
        else:
            try:
                raw_rect = rect_fn()
            except Exception:  # noqa: BLE001 -- best-effort bounds read before settling.
                return None
        return self._extract_positive_rect_bounds(raw_rect)

    def _wait_for_control_bounds_settle(
        self,
        control: Any,
        initial_bounds: tuple[int, int, int, int] | None,
    ) -> tuple[int, int, int, int] | None:
        """Poll BoundingRectangle until two consecutive positive reads match or the 500ms budget expires."""
        rect_fn = getattr(control, "rectangle", None)
        if not callable(rect_fn):
            return initial_bounds
        prev = initial_bounds
        deadline = time.monotonic() + _BOUNDS_SETTLE_TIMEOUT_SECONDS
        for _ in range(_BOUNDS_SETTLE_MAX_POLLS):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return prev
            time.sleep(min(_BOUNDS_SETTLE_INTERVAL_SECONDS, remaining))
            try:
                current = self._extract_positive_rect_bounds(rect_fn())
            except Exception as exc:  # noqa: BLE001 -- transient UIA/COM errors are retried; other failures keep last valid bounds.
                if _is_transient_uia_com_error(exc):
                    continue
                return prev
            if current is None:
                continue
            if prev is not None and current == prev:
                return current
            prev = current
        return prev

    def _read_control_anchor_bounds(self, control: Any) -> tuple[int, int, int, int]:
        rect_fn = getattr(control, "rectangle", None)
        raw_rect = rect_fn() if callable(rect_fn) else None
        if raw_rect is None:
            raise LookupError("Cannot read Windows control rectangle for anchored pointer action.")
        try:
            left, top, right, bottom = int(raw_rect.left), int(raw_rect.top), int(raw_rect.right), int(raw_rect.bottom)
        except (AttributeError, TypeError, ValueError) as exc:
            raise LookupError("Cannot read Windows control rectangle for anchored pointer action.") from exc
        if right <= left or bottom <= top:
            raise LookupError(f"Windows control has non-positive bounds ({left}, {top}, {right}, {bottom}).")
        return left, top, right, bottom

    def _anchored_point_for_bounds(
        self,
        bounds: tuple[int, int, int, int],
        anchor: WindowsAnchor,
        hwnd: int | None,
    ) -> tuple[int, int]:
        left, top, right, bottom = bounds
        width = right - left
        height = bottom - top
        raw_x = round(left + width * anchor.x)
        raw_y = round(top + height * anchor.y)
        x = min(max(raw_x, left), right - 1)
        y = min(max(raw_y, top), bottom - 1)
        return self._validated_pointer_point(x, y, hwnd)

    def _resolve_locator_point_with_bounds(
        self,
        locator: dict[str, Any],
        *,
        anchor: WindowsAnchor | None,
        hwnd: int | None,
        validate_center: bool,
    ) -> tuple[tuple[int, int], bool, tuple[int, int, int, int] | None]:
        lookup_deadline = time.monotonic() + _LOCATOR_LOOKUP_TIMEOUT_SECONDS
        geom_deadline: float | None = None
        geom_attempts = 0
        retried = False
        use_custom_lookup = "_control_from_kwargs" in self.__dict__
        while True:
            if use_custom_lookup:
                control = self._control_from_kwargs(locator)
                control_retried = False
            else:
                control, control_retried = self._poll_control_from_kwargs(locator, deadline=lookup_deadline)
            retried = retried or control_retried
            try:
                is_native_control = hwnd is not None and self._is_native_pywinauto_control(control)
                if anchor is not None:
                    if is_native_control:
                        initial_bounds = self._read_control_positive_bounds(control, propagate_errors=True)
                        settled = self._wait_for_control_bounds_settle(control, initial_bounds)
                        bounds = settled if settled is not None else self._read_control_anchor_bounds(control)
                        point = self._anchored_point_for_bounds(bounds, anchor, hwnd)
                    else:
                        point, bounds = self._anchored_control_point_with_bounds(control, anchor, hwnd)
                elif is_native_control:
                    initial_bounds = self._read_control_positive_bounds(control, propagate_errors=True)
                    settled = self._wait_for_control_bounds_settle(control, initial_bounds)
                    if settled is not None:
                        bounds = settled
                        point = ((settled[0] + settled[2]) // 2, (settled[1] + settled[3]) // 2)
                    else:
                        point, bounds = self._control_center_with_bounds(control, require_positive_area=validate_center)
                else:
                    point, bounds = self._control_center_with_bounds(control, require_positive_area=validate_center)
            except Exception as exc:
                if not _is_transient_uia_com_error(exc):
                    raise
                geom_attempts += 1
                now = time.monotonic()
                if geom_deadline is None:
                    geom_deadline = min(lookup_deadline, now + _UIA_TRANSIENT_RETRY_MAX_SECONDS)
                remaining = min(lookup_deadline, geom_deadline) - now
                if geom_attempts >= _UIA_TRANSIENT_RETRY_MAX_ATTEMPTS or remaining <= 0:
                    raise
                retried = True
                time.sleep(min(remaining, _UIA_TRANSIENT_RETRY_POLL_SECONDS))
            else:
                if anchor is None and validate_center and hwnd is not None:
                    # Validate center against bound window (or authorized popup) when bounds are readable.
                    rect = self._win32_window_rect(hwnd)
                    if rect is not None:
                        left, top, right, bottom = rect
                        if right > left and bottom > top and not (left <= point[0] < right and top <= point[1] < bottom) and not self._point_in_authorized_popup(point[0], point[1], hwnd):
                            raise LookupError(f"Windows pointer coordinate ({point[0]}, {point[1]}) is outside the bound window bounds ({left}, {top}, {right}, {bottom}).")
                return point, retried, bounds

    @staticmethod
    def _title_matches_literal(actual_title: str | None, expected: str) -> bool:
        if actual_title is None:
            return False
        return actual_title == expected or actual_title.strip() == expected

    @staticmethod
    def _title_matches_pattern(actual_title: str | None, pattern: re.Pattern[str]) -> bool:
        if actual_title is None:
            return False
        if pattern.search(actual_title) is not None:
            return True
        stripped = actual_title.strip()
        return stripped != actual_title and pattern.search(stripped) is not None

    def _visible_matching_controls(
        self,
        scope: Any,
        *,
        allow_children_fallback: bool = False,
        include_self_in_fallback: bool = False,
        **kwargs: Any,
    ) -> list[Any]:
        resolved_scope = self._resolve_scope_wrapper(scope)
        matched = self._matching_controls(resolved_scope, allow_children_fallback=False, **kwargs)
        visible = [control for control in matched if self._control_is_visible(control)]
        if not visible and isinstance(kwargs.get("title"), str):
            stripped_kwargs = dict(kwargs)
            stripped_kwargs["control_title"] = stripped_kwargs.pop("title")
            if allow_children_fallback or any(key in stripped_kwargs for key in ("control_type", "class_name", "automation_id")):
                stripped_matched = self._matching_controls(resolved_scope, allow_children_fallback=False, **stripped_kwargs)
                visible = [control for control in stripped_matched if self._control_is_visible(control)]
        if visible or not allow_children_fallback:
            return visible
        fallback_matches = self._children_fallback_controls(
            resolved_scope,
            title=kwargs.get("title"),
            control_type=kwargs.get("control_type"),
            class_name=kwargs.get("class_name"),
            automation_id=kwargs.get("automation_id"),
            title_re=kwargs.get("title_re"),
            control_title=kwargs.get("control_title"),
            include_self=include_self_in_fallback,
        )
        return [control for control in fallback_matches if self._control_is_visible(control)]

    def _visible_control_from_locator(
        self,
        scope: Any,
        locator: dict[str, Any],
        *,
        exact_control_titles: bool = False,
        allow_children_fallback: bool = False,
        include_self_in_parent_fallback: bool = False,
    ) -> Any:
        parent_kwargs = self._parent_locator_kwargs(locator)
        if parent_kwargs:
            if exact_control_titles and "title" in parent_kwargs:
                parent_kwargs["control_title"] = parent_kwargs.pop("title")
            visible_parents = self._visible_matching_controls(
                scope,
                allow_children_fallback=allow_children_fallback,
                include_self_in_fallback=include_self_in_parent_fallback,
                **parent_kwargs,
            )
            if not visible_parents:
                raise self._control_lookup_error(locator, "No visible parent control matched the Windows locator scope.")
            if len(visible_parents) > 1:
                raise self._control_lookup_error(locator, "Multiple visible parent controls matched the Windows locator scope.")
            scope = visible_parents[0]

        target_kwargs = self._target_locator_kwargs(locator)
        if exact_control_titles and "title" in target_kwargs:
            target_kwargs["control_title"] = target_kwargs.pop("title")
        visible_controls = self._visible_matching_controls(
            scope,
            allow_children_fallback=allow_children_fallback or bool(parent_kwargs),
            **target_kwargs,
        )
        index = locator.get("index")
        if index is None:
            if len(visible_controls) == 1:
                return visible_controls[0]
            if len(visible_controls) > 1:
                raise self._control_lookup_error(locator, "Multiple visible Windows controls matched; refine the locator or supply an index.")
        elif 1 <= index <= len(visible_controls):
            return visible_controls[index - 1]
        raise self._control_lookup_error(locator)

    def _control_lookup_error(self, query: dict[str, Any], message: str = "Windows control was not found.") -> LookupError:
        query_dict = json.dumps(query, ensure_ascii=False, sort_keys=True)
        return LookupError(f"{message} query_dict={query_dict}")

    def _child_window(self, *, window: Any = None, **kwargs: Any) -> Any:
        if window is None:
            window = self._require_window()
        return window.child_window(**kwargs)

    def _parent_locator_kwargs(self, locator: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key in ("title", "title_re", "control_type", "automation_id") if isinstance(value := locator.get(f"parent_{key}"), str) and value.strip()}

    def _target_locator_kwargs(self, locator: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key in ("title", "title_re", "control_type", "automation_id", "class_name") if isinstance(value := locator.get(key), str) and value.strip()}

    def _matching_controls(
        self,
        scope: Any,
        *,
        automation_id: str | None = None,
        title_re: str | None = None,
        control_title: str | None = None,
        allow_children_fallback: bool = False,
        **kwargs: Any,
    ) -> list[Any]:
        resolved_scope = self._resolve_scope_wrapper(scope)
        candidates = self._control_descendants(resolved_scope, **kwargs)
        pattern = re.compile(title_re) if title_re is not None else None
        if automation_id is None and pattern is None and control_title is None:
            matched = candidates
        else:
            matched = [
                control
                for control in candidates
                if (automation_id is None or self._control_matches_automation_id(control, automation_id))
                and (control_title is None or self._title_matches_literal(self._control_title(control), control_title))
                and (pattern is None or self._title_matches_pattern(self._control_title(control), pattern))
            ]
        if not matched and isinstance(kwargs.get("title"), str):
            raw_title = kwargs["title"]
            without_title = {key: value for key, value in kwargs.items() if key != "title"}
            if allow_children_fallback or automation_id is not None or any(key in without_title for key in ("control_type", "class_name")):
                broad_candidates = self._control_descendants(resolved_scope, **without_title)
                matched = [
                    control
                    for control in broad_candidates
                    if (automation_id is None or self._control_matches_automation_id(control, automation_id))
                    and self._title_matches_literal(self._control_title(control), raw_title)
                    and (control_title is None or self._title_matches_literal(self._control_title(control), control_title))
                    and (pattern is None or self._title_matches_pattern(self._control_title(control), pattern))
                ]
        if matched or not allow_children_fallback:
            return matched
        return self._children_fallback_controls(
            resolved_scope,
            title=kwargs.get("title"),
            control_type=kwargs.get("control_type"),
            class_name=kwargs.get("class_name"),
            automation_id=automation_id,
            title_re=title_re,
            control_title=control_title,
        )

    def _control_matches_fallback_filters(
        self,
        control: Any,
        *,
        title: str | None = None,
        control_type: str | None = None,
        class_name: str | None = None,
        automation_id: str | None = None,
        pattern: re.Pattern[str] | None = None,
        control_title: str | None = None,
    ) -> bool:
        if control_type is not None and self._element_attr(control, "control_type") != control_type:
            return False
        if class_name is not None and self._element_attr(control, "class_name") != class_name:
            return False
        if automation_id is not None and not self._control_matches_automation_id(control, automation_id):
            return False
        if title is not None or control_title is not None or pattern is not None:
            actual_title = self._control_title(control)
            if title is not None and not self._title_matches_literal(actual_title, title):
                return False
            if control_title is not None and not self._title_matches_literal(actual_title, control_title):
                return False
            if pattern is not None and not self._title_matches_pattern(actual_title, pattern):
                return False
        return True

    def _children_fallback_controls(
        self,
        scope: Any,
        *,
        title: str | None = None,
        control_type: str | None = None,
        class_name: str | None = None,
        automation_id: str | None = None,
        title_re: str | None = None,
        control_title: str | None = None,
        include_self: bool = False,
    ) -> list[Any]:
        """Bounded pre-order children() traversal matching ui_snapshot when FindAll misses nested submenus."""
        pattern = re.compile(title_re) if title_re is not None else None
        seen_runtime_ids: set[tuple[Any, ...]] = set()
        seen_identities: set[int] = set()
        matches: list[Any] = []
        visited = 0
        if include_self:
            stack: list[tuple[Any, int]] = [(scope, 0)]
        else:
            root_children = list(self._safe_call(getattr(scope, "children", None)) or [])[:_CHILDREN_FALLBACK_MAX_CHILDREN]
            stack = [(child, 1) for child in reversed(root_children)]
        while stack and visited < _CHILDREN_FALLBACK_MAX_NODES:
            child, depth = stack.pop()
            runtime_id = self._element_runtime_id(child)
            if runtime_id is not None:
                if runtime_id in seen_runtime_ids:
                    continue
                seen_runtime_ids.add(runtime_id)
            else:
                obj_id = id(child)
                if obj_id in seen_identities:
                    continue
                seen_identities.add(obj_id)
            visited += 1
            if self._control_matches_fallback_filters(
                child,
                title=title,
                control_type=control_type,
                class_name=class_name,
                automation_id=automation_id,
                pattern=pattern,
                control_title=control_title,
            ):
                matches.append(child)
            if depth < _CHILDREN_FALLBACK_MAX_DEPTH:
                sub_children = list(self._safe_call(getattr(child, "children", None)) or [])[:_CHILDREN_FALLBACK_MAX_CHILDREN]
                stack.extend((sub_child, depth + 1) for sub_child in reversed(sub_children))
        return matches

    def _control_descendants(self, scope: Any, **kwargs: Any) -> list[Any]:
        element = self._native_uia_element(scope)
        if element is not None:
            from pywinauto.uia_defines import IUIA

            # pywinauto's UIA descendants() can swallow FindAll and GetElement failures.
            uia = IUIA()
            elements = element.FindAll(uia.tree_scope["descendants"], uia.build_condition(**kwargs))
            backend = scope.backend
            return [backend.generic_wrapper_class(backend.element_info_class(elements.GetElement(i))) for i in range(elements.Length)]
        if (hwnd := self._native_win32_hwnd(scope)) is not None:
            return self._win32_control_descendants(scope, hwnd, **kwargs)
        descendants = getattr(scope, "descendants", None)
        if not callable(descendants):
            raise TypeError("Windows scope object does not support descendant lookup.")
        return descendants(**kwargs)

    def _win32_control_descendants(self, scope: Any, hwnd: int, *, title: str | None = None, control_type: str | None = None, class_name: str | None = None) -> list[Any]:
        from win32gui import EnumChildWindows, GetClassName, IsWindow

        if not IsWindow(hwnd):
            raise RuntimeError("Win32 control disappeared before descendant lookup.")
        handles: list[int] = []

        def append_handle(child: int, context: object) -> bool:
            handles.append(child)
            return True

        # Run property filters outside the ctypes callback in the pywinauto Win32 backend.
        EnumChildWindows(hwnd, append_handle, None)
        if not IsWindow(hwnd):
            raise RuntimeError("Win32 control disappeared during descendant lookup.")
        backend = scope.backend
        matches = []
        for child in handles:
            if class_name is not None:
                actual_class = GetClassName(child)
                if actual_class is None:
                    raise RuntimeError("Could not read the Win32 control class name.")
                if actual_class != class_name:
                    continue
            info = backend.element_info_class(child)
            if control_type is not None:
                actual_type = self._win32_control_property(info, info.wm_get_ctrl_type)
                # Preserve pywinauto's short type name for WinForms controls.
                if "PublicKeyToken" in actual_type:
                    actual_type = actual_type.partition(", ")[0]
                if actual_type != control_type:
                    continue
            if title is None or self._win32_control_title(child) == title:
                matches.append(backend.generic_wrapper_class(info))
        return matches

    @staticmethod
    def _native_uia_element(control: Any) -> Any:
        return getattr(getattr(control, "element_info", None), "element", None)

    @staticmethod
    def _native_win32_hwnd(control: Any) -> int | None:
        if getattr(getattr(control, "backend", None), "name", None) == "win32":
            return control.element_info.handle
        return None

    @staticmethod
    def _win32_control_property(info: Any, message: int) -> str:
        import ctypes

        from pywinauto.remote_memory_block import RemoteMemoryBlock

        length = 1024  # Match pywinauto's registered control-property message buffer size.
        remote = RemoteMemoryBlock(info, size=length * ctypes.sizeof(ctypes.c_wchar))
        try:
            # Keep delivery synchronous: the receiver uses the remote pointer while handling the message.
            send_message = _get_send_message_api()
            ctypes.set_last_error(0)
            if not send_message(info.handle, message, length, remote.mem_address):
                if error := ctypes.get_last_error():
                    raise ctypes.WinError(error)
                return ""
            buffer = ctypes.create_unicode_buffer(length)
            remote.Read(buffer)
            return buffer.value
        finally:
            remote.CleanUp()

    @staticmethod
    def _win32_control_title(hwnd: int) -> str:
        from ctypes import addressof, create_unicode_buffer

        from win32con import SMTO_ABORTIFHUNG, WM_GETTEXT, WM_GETTEXTLENGTH
        from win32gui import SendMessageTimeout

        flags = SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT
        for _ in range(3):
            _, length = SendMessageTimeout(hwnd, WM_GETTEXTLENGTH, 0, 0, flags, 500)
            # Leave one spare character beyond the queried length and the terminator.
            # ANSI conversion can halve the effective WM_GETTEXT capacity.
            capacity = length + 2
            buffer = create_unicode_buffer(2 * capacity)
            _, copied = SendMessageTimeout(hwnd, WM_GETTEXT, len(buffer), addressof(buffer), flags, 500)
            if copied < capacity - 1:
                return buffer.value if copied else ""
        raise RuntimeError("Could not read the complete Win32 control title.")

    def _control_title(self, control: Any) -> str | None:
        element = self._native_uia_element(control)
        if element is None:
            if (hwnd := self._native_win32_hwnd(control)) is not None:
                return self._win32_control_title(hwnd)
            return control.window_text()
        # Match pywinauto's title source without falling back on a failed property or text read.
        if element.CurrentClassName:
            from pywinauto.uia_defines import IUIA

            uia = IUIA()
            if element.GetCurrentPropertyValue(uia.UIA_dll.UIA_IsTextPatternAvailablePropertyId):
                pattern = element.GetCurrentPattern(uia.UIA_dll.UIA_TextPatternId)
                text = pattern.QueryInterface(uia.ui_automation_client.IUIAutomationTextPattern).DocumentRange.GetText(-1)
                if text:
                    return text
        return element.CurrentName or ""

    @staticmethod
    def _resolve_scope_wrapper(scope: Any) -> Any:
        wrapper_fn = getattr(scope, "wrapper_object", None)
        if callable(wrapper_fn):
            wrapped = wrapper_fn()
            if wrapped is not None:
                return wrapped
        return scope

    def _control_matches_automation_id(self, control: Any, expected: str) -> bool:
        if (element := self._native_uia_element(control)) is not None:
            return element.CurrentAutomationId == expected
        if self._native_win32_hwnd(control) is not None:
            info = control.element_info
            return self._win32_control_property(info, info.wm_get_ctrl_name) == expected
        actual = self._element_attr(control, "automation_id")
        if actual is None:
            direct = getattr(control, "automation_id", None)
            if callable(direct):
                direct = direct()
            if isinstance(direct, str) and direct:
                actual = direct
        return actual == expected

    def _control_is_visible(self, control: Any) -> bool:
        if (element := self._native_uia_element(control)) is not None:
            return not element.CurrentIsOffscreen
        if (hwnd := self._native_win32_hwnd(control)) is not None:
            from win32gui import IsWindow, IsWindowVisible

            visible = bool(IsWindowVisible(hwnd))
            if not visible and not IsWindow(hwnd):
                raise RuntimeError("Win32 control disappeared before visibility could be read.")
            return visible
        is_visible = getattr(control, "is_visible", None)
        if callable(is_visible):
            return bool(is_visible())
        return bool(is_visible)

    def _window_size(self) -> tuple[int, int] | None:
        try:
            window = self._require_window()
            rectangle = getattr(window, "rectangle", None)
            if not callable(rectangle):
                return None
            rect = rectangle()
            width = getattr(rect, "width", None)
            height = getattr(rect, "height", None)
            if callable(width) and callable(height):
                return int(width()), int(height())
        except Exception:  # noqa: BLE001 - context must tolerate a missing or closed window.
            return None
        return None

    def _target_missing(self, params: BaseModel) -> dict[str, object]:
        return self._failed(
            "target_resolution_error",
            "Target was not found.",
            metadata={"params": params.model_dump(mode="json", exclude_none=True)},
        )

    def _passed(self, output: object | None = None) -> dict[str, object]:
        return {"status": "passed", "output": output}

    def _failed(
        self,
        failure_category: str,
        error_message: str,
        *,
        output: object | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, object]:
        return {
            "status": "failed",
            "failure_category": failure_category,
            "error_message": error_message,
            "output": output,
            "metadata": metadata or {},
        }
