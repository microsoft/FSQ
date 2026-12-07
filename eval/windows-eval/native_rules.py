# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Evaluation-owned, finite native rules derived from the recorded WAA reference.

No upstream Python is imported or executed. Unknown rules are never substituted.
"""

from __future__ import annotations

import ctypes
import getpass
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from urllib import request
from urllib.parse import urlparse

import browser_rules
import date_rules
import explorer_rules
import format_rules
import image_rules
import media_rules
import process_rules
import ui_rules
import windows_rules
from rule_support import BlockedRule

SETUPS = {
    "create_folder",
    "sleep",
    "launch",
    "download",
    "activate_window",
    "command",
    "open",
    "execute",
    "chrome_open_tabs",
    "chrome_close_tabs",
    "update_browse_history",
    "update_browse_history_edge",
    "recycle_file",
}
GETTERS = (
    {
        "rule",
        "cloud_file",
        "vm_file",
        "vm_command_line",
        "vm_file_exists_in_vm_folder",
        "vm_folder_exists_in_documents",
        "vm_file_exists_in_desktop",
        "is_file_desktop",
        "all_png_file_names",
        "is_all_docx_in_archive",
        "rule_relativeTime",
    }
    | browser_rules.GETTERS
    | windows_rules.GETTERS
    | ui_rules.GETTERS
    | image_rules.GETTERS
    | explorer_rules.GETTERS
)
METRICS = (
    {"exact_match", "compare_text_file", "check_json_settings", "check_json_keybindings", "is_extension_installed", "infeasible"} | format_rules.METRICS | browser_rules.METRICS | media_rules.METRICS
)


def require_guest():
    if os.name != "nt" or getpass.getuser().casefold() != "wdagutilityaccount" or Path.home() != Path(r"C:\Users\WDAGUtilityAccount"):
        raise BlockedRule("guest_only_operation", "environment")


def asset_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _items(value):
    return value if isinstance(value, list) else [value]


def case_coverage(config, *, domain=None):
    """Static implementation coverage, NOT app readiness or a benchmark score."""
    evaluator = config["evaluator"]
    rules = {"setup": [], "result": [], "expected": [], "metric": []}
    gaps = []
    assets = []
    launchers = []
    paint = domain == "microsoft_paint" or any(re.sub(r"[\s-]+", "_", app.strip().lower()) == "microsoft_paint" for app in config.get("related_apps", []) if isinstance(app, str))
    for step in config.get("config", []) + evaluator.get("postconfig", []):
        kind = step["type"]
        rules["setup"].append(kind)
        if kind not in SETUPS:
            gaps.append({"stage": "setup", "rule": kind, "reason": "not_implemented"})
        elif kind == "activate_window" and step["parameters"].get("by_class", False):
            gaps.append({"stage": "setup", "rule": kind, "reason": "original_windows_by_class_not_supported"})
        if kind == "download":
            assets.extend({"url": item["url"], "cache_key": asset_key(item["url"]), "stage": "setup"} for item in step["parameters"]["files"])
        if kind == "launch":
            launchers.append(step["parameters"]["command"])
        command = step["parameters"].get("command")
        if paint and kind == "launch" and not process_rules.paint_launch_supported(command):
            gaps.append({"stage": "setup", "rule": kind, "reason": "paint_launcher_not_supported", "category": "implementation"})
        if paint and kind in {"execute", "command"} and (step["parameters"].get("shell", False) or process_rules.python_operations_plan(command) is None):
            gaps.append({"stage": "setup", "rule": kind, "reason": "python_operations_not_supported", "category": "implementation"})
        if command and re.search(r"\btaskkill\b", str(command), re.IGNORECASE):
            if kind not in {"execute", "command"} or not (
                process_rules.browser_cleanup_domain(command) or (not step["parameters"].get("shell", False) and process_rules.python_operations_plan(command))
            ):
                gaps.append({"stage": "setup", "rule": kind, "reason": "unverified_taskkill_not_supported", "category": "protocol"})
        if command and re.search(r"\bStop-Process\b.*-Name\b", str(command), re.IGNORECASE):
            safe_python = kind in {"execute", "command"} and not step["parameters"].get("shell", False) and process_rules.python_operations_plan(command) is not None
            if not process_rules.supported(command) and not safe_python:
                gaps.append({"stage": "setup", "rule": kind, "reason": "standalone_Stop-Process_is_not_a_Windows_executable", "category": "environment"})
    for stage in ("result", "expected"):
        for getter in _items(evaluator.get(stage, [])):
            if getter:
                kind = getter["type"]
                rules[stage].append(kind)
                if kind not in GETTERS:
                    gaps.append({"stage": stage, "rule": kind, "reason": "not_implemented"})
                if kind == "vm_command_line":
                    command = getter.get("command")
                    if paint and (getter.get("shell", False) or process_rules.python_operations_plan(command) is None):
                        gaps.append({"stage": stage, "rule": kind, "reason": "python_operations_not_supported", "category": "implementation"})
                    if re.search(r"\btaskkill\b", str(command), re.IGNORECASE) and not (
                        process_rules.browser_cleanup_domain(command) or (not getter.get("shell", False) and process_rules.python_operations_plan(command))
                    ):
                        gaps.append({"stage": stage, "rule": kind, "reason": "unverified_taskkill_not_supported", "category": "protocol"})
                if kind == "cloud_file":
                    for url in _items(getter["path"]):
                        assets.append({"url": url, "cache_key": asset_key(url), "stage": stage})
    for name in _items(evaluator["func"]):
        rules["metric"].append(name)
        if name not in METRICS:
            gaps.append({"stage": "metric", "rule": name, "reason": "not_implemented"})
        elif name == "infeasible":
            gaps.append({"stage": "metric", "rule": name, "reason": "fsq_cli_has_no_waa_FAIL_action_protocol"})
    if isinstance(evaluator["func"], list) and evaluator.get("conj", "and") not in {"and", "or"}:
        gaps.append({"stage": "metric", "rule": "composition", "reason": "invalid_conjunction"})
    funcs = _items(evaluator["func"])
    metric_options = evaluator.get("options", [{} for _ in funcs] if isinstance(evaluator["func"], list) else {})
    opts = metric_options if isinstance(metric_options, list) else [metric_options]
    for name, parameters in zip(funcs, opts, strict=False):
        if name == "compare_table":
            for rule in (parameters or {}).get("rules", []):
                if rule["type"] not in format_rules.TABLE_TYPES:
                    gaps.append({"stage": "metric", "rule": "compare_table." + rule["type"], "reason": "table_subrule_not_implemented"})
    for gap in gaps:
        gap.setdefault("category", "protocol" if "FAIL_action_protocol" in gap["reason"] else "implementation")
    for getter in _items(evaluator.get("result", [])):
        if getter and getter["type"] == "is_directory_read_only_for_user" and getter.get("user") == "Docker":
            gaps.append({"stage": "result", "rule": getter["type"], "reason": "Docker_account_SID_not_provided_by_guest_profile_junction", "category": "environment"})
    return {
        "fully_supported": not gaps,
        "rules": rules,
        "gaps": gaps,
        "assets": assets,
        "guest_launch_commands": launchers,
        "environment_readiness": "not_verified",
        "optional_libraries": optional_requirements(evaluator, config.get("config", [])),
        "process_cleanup_targets": process_rules.required_task_images(config),
    }


def optional_requirements(evaluator, setup_steps=None):
    dependencies = set()
    for name in _items(evaluator["func"]):
        if name in format_rules.DOC_METRICS and name not in {"find_default_font", "compare_highlighted_text"}:
            dependencies.add("docx")
        if name == "compare_table":
            dependencies.update(["openpyxl", "pandas"])
        if name == "compare_images":
            dependencies.update(["PIL.Image", "numpy", "skimage.metrics"])
        if name == "compare_audios":
            dependencies.update(["librosa", "fastdtw", "scipy.spatial.distance"])
        if name == "compare_videos":
            dependencies.update(["cv2", "PIL.Image", "imagehash"])
        if name == "compare_pdfs":
            dependencies.update(["fitz", "rapidfuzz.fuzz"])
        if name == "compare_zip_files":
            dependencies.add("PyPDF2")
    for stage in ("result", "expected"):
        for getter in _items(evaluator.get(stage, [])):
            if not getter:
                continue
            kind = getter["type"]
            if kind in ui_rules.GETTERS or kind in {"url_dashPart", "active_tab_info", "active_tab_url_parse"}:
                dependencies.add("comtypes.client")
            if kind in {"pdf_from_url", "page_info", "active_tab_info", "open_tabs_info"}:
                dependencies.add("playwright.sync_api")
            if kind in image_rules.GETTERS or kind == "are_all_images_tagged":
                dependencies.add("PIL.Image")
            if kind == "is_red_circle_present_on_canvas":
                dependencies.add("numpy")
            if kind == "shortcuts_on_desktop":
                dependencies.add("LnkParse3")
            if kind == "zipped_folder_in_desktop":
                dependencies.add("py7zr")
            if kind == "is_directory_read_only_for_user":
                dependencies.update(["win32security", "ntsecuritycon"])
    for step in (setup_steps or []) + evaluator.get("postconfig", []):
        command = step["parameters"].get("command")
        if any(isinstance(part, str) and re.search(r"\b(?:import\s+pyautogui|from\s+pyautogui\s+import)\b", part) for part in _items(command)):
            dependencies.add("pyautogui")
        if step["type"] in {"chrome_open_tabs", "chrome_close_tabs"}:
            dependencies.add("playwright.sync_api")
        if step["type"] == "recycle_file":
            dependencies.add("send2trash")
        if process_rules.supported(step["parameters"].get("command")):
            dependencies.add("psutil")
    return sorted(dependencies)


def metric(name, actual, expected, options):
    """Independent implementations of the supported reference metrics."""
    if name in format_rules.METRICS:
        return format_rules.metric(name, actual, expected, options)
    if name in browser_rules.METRICS:
        return browser_rules.metric(name, actual, expected, options)
    if name in media_rules.METRICS:
        return media_rules.metric(name, actual, expected, options)
    if name in METRICS and name != "infeasible" and expected is None:
        raise TypeError("Reference metric requires expected argument")
    if name == "exact_match":
        if options:
            raise TypeError("Reference exact_match does not accept options")
        return float(actual == expected["expected"])
    if name == "is_extension_installed":
        if expected["type"] == "contain":
            return float(expected["expected"] in actual)
        if expected["type"] == "not_contain":
            return float(expected["expected"] not in actual)
        raise BlockedRule("unsupported_extension_rule_type")
    if name == "compare_text_file":
        if not actual:
            return 0.0
        # Reference uses Python text-mode open: universal newlines, no strip by default.
        with open(actual, encoding="utf-8") as source, open(expected, encoding="utf-8") as gold:
            a, b = source.read(), gold.read()
        if options.get("ignore_blanks", False):
            a = re.sub(r"\s+", " ", re.sub(r"[\t\n]", " ", a).strip())
            b = re.sub(r"\s+", " ", re.sub(r"[\t\n]", " ", b).strip())
        if options.get("ignore_case", False):
            a, b = a.lower(), b.lower()
        return float(a == b)
    if name == "check_json_settings":
        if not actual:
            return 0.0
        with open(actual, encoding="utf-8") as source:
            data = json.load(source)
        updated = data.copy()
        updated.update(expected["expected"])
        return float(data == updated)
    if name == "check_json_keybindings":
        for skip in (False, True):
            try:
                with open(actual, encoding="utf-8") as source:
                    if skip:
                        source.readline()
                    data = json.load(source)
                if type(data) is list:
                    return float(expected["expected"] in data)
            except (FileNotFoundError, json.JSONDecodeError, TypeError):
                continue
        return 0.0
    raise BlockedRule("metric_not_implemented:" + name)


class NativeEnvironment:
    def __init__(self, cache: Path, *, home: Path | None = None, assets: Path | None = None, allow_downloads=False, reference_assets=None, task_processes=None):
        self.cache = cache.resolve()
        self.cache.mkdir(parents=True, exist_ok=True)
        self.home = home or Path.home()
        self.assets = assets
        self.allow_downloads = allow_downloads
        self.action_history = None  # Unknown is NOT an inferred FAIL or DONE.
        self.reference_assets = reference_assets
        self.forwarders = []
        self.task_processes = task_processes
        self.execution_adaptations = []

    def close(self):
        for forwarder in self.forwarders:
            forwarder.close()
        self.forwarders.clear()

    def cache_file(self, dest):
        path = (self.cache / dest).resolve()
        if not path.is_relative_to(self.cache) or path == self.cache:
            raise ValueError("Cache path escape")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def download(self, url, dest: Path):
        if self.assets and (self.assets / asset_key(url)).is_file():
            shutil.copyfile(self.assets / asset_key(url), dest)
            return
        if not self.allow_downloads:
            raise BlockedRule("asset_not_cached:" + asset_key(url), "environment")
        require_guest()  # No implicit network on host, inventory or tests.
        if urlparse(url).scheme not in {"http", "https"}:
            raise BlockedRule("invalid_asset_url")
        with request.urlopen(url, timeout=120) as response, dest.open("wb") as output:
            shutil.copyfileobj(response, output)

    def get(self, config):
        kind = config["type"]
        if kind == "rule_relativeTime":
            return date_rules.get(config)
        if kind in image_rules.GETTERS:
            return image_rules.get(kind, config)
        if kind in explorer_rules.GETTERS:
            if kind == "is_directory_read_only_for_user":
                require_guest()
            return explorer_rules.get(kind, config, self)
        if kind in browser_rules.GETTERS:
            if kind in {"open_tabs_info", "pdf_from_url", "page_info", "active_tab_info", "active_tab_url_parse", "url_dashPart"}:
                require_guest()
            try:
                return browser_rules.get(kind, config, self)
            except FileNotFoundError:
                raise BlockedRule("browser_profile_file_unavailable", "environment") from None
        if kind in windows_rules.GETTERS:
            if kind not in {"is_file_saved_desktop", "vlc_config"}:
                require_guest()
            return windows_rules.get(kind, config, self)
        if kind in ui_rules.GETTERS:
            require_guest()
            return ui_rules.get(kind, config)
        if kind == "rule":
            return config["rules"]
        if kind in {"vm_file", "cloud_file"}:
            paths = _items(config["path"]) if config.get("multi", False) else [config["path"]]
            dests = _items(config["dest"]) if config.get("multi", False) else [config["dest"]]
            if len(paths) != len(dests):
                raise ValueError("File getter length mismatch")
            gives = set(config.get("gives", [0]))
            values = []
            for index, (path, dest) in enumerate(zip(paths, dests, strict=True)):
                if kind == "vm_file" and not config.get("multi", False) and config.get("time_suffix", False):
                    suffix = datetime.now().strftime(config.get("time_format", "%Y_%m_%d"))
                    path = path.split(".")[0] + suffix + "." + path.split(".")[1] if "." in path else path
                    dest = dest.split(".")[0] + suffix + "." + dest.split(".")[1] if "." in dest else dest
                cached = self.cache_file(dest)
                value = str(cached)
                if kind == "cloud_file":
                    if not cached.exists():
                        self.download(path, cached)
                else:
                    try:
                        content = Path(path).read_bytes()
                    except FileNotFoundError:
                        value = None  # Original get_vm_file returns None for absent result.
                    else:
                        cached.write_bytes(content)
                if index in gives:
                    values.append(value)
            return values[0] if len(values) == 1 else values
        if kind == "vm_file_exists_in_vm_folder":
            if not config["folder_name"] or not config["file_name"]:
                return 0.0
            try:
                return float(bool((Path(config["folder_name"]) / config["file_name"]).read_bytes()))
            except FileNotFoundError:
                return 0.0  # Includes WAA's empty-file => zero quirk.
        if kind == "vm_folder_exists_in_documents":
            return (self.home / "Documents" / config["folder_name"]).is_dir()
        if kind == "vm_file_exists_in_desktop":
            return (self.home / "Desktop" / config["file_name"]).is_file()
        if kind == "is_file_desktop":
            path = self.home / "Desktop" / config["filename"]
            try:
                path.read_bytes()
            except FileNotFoundError:
                return "false"
            return "true"
        if kind == "all_png_file_names":
            path = Path(config["file_path"])
            if not path.exists():
                return "false"
            with path.open() as source:
                names = set(source.read().splitlines())
            actual = {name for name in os.listdir(config["folder_path"]) if name.lower().endswith(".png")}
            return "true" if names == actual else "false"
        if kind == "is_all_docx_in_archive":
            folder = Path(config["folder_path"])
            archive = folder / "Archive"
            if not config["folder_path"] or not folder.exists() or not archive.exists():
                return "false"
            archived = [p.name for p in archive.iterdir() if p.is_file()]
            loose = [p.name for p in folder.iterdir() if p.is_file()]
            return "true" if archived and all(p.lower().endswith(".docx") for p in archived) and not any(p.lower().endswith(".docx") for p in loose) else "false"
        if kind == "vm_command_line":
            return self.command(config["command"], config.get("shell", False)).stdout
        raise BlockedRule("getter_not_implemented:" + kind)

    def command(self, command, shell=False):
        require_guest()
        plan = process_rules.python_operations_plan(command)
        if plan is not None and plan.image is not None:
            if shell:
                raise BlockedRule("process_cleanup_requires_direct_python", "protocol")
            process_rules.require_task_owner(self.task_processes, [plan.image])
            adaptation: dict[str, object] = {"policy": "validated_python_operations_then_verified_pid_cleanup/v1", "target_image": plan.image, "status": "executing"}
            self.execution_adaptations.append(adaptation)
            completed = self._run_command(plan.command)
            adaptation["command_exit_code"] = completed.returncode
            if completed.returncode == 0:
                adaptation["status"] = "closing_verified_processes"
                stopped = self.task_processes.close_application(plan.image)
                adaptation.update(status="completed", stopped_processes=stopped)
            else:
                adaptation["status"] = "command_failed"
            return completed
        if plan is not None and not shell:
            return self._run_command(plan.command)
        browser_domain = process_rules.browser_cleanup_domain(command)
        if browser_domain is not None:
            from session_reset import GuestProcesses

            stopped = GuestProcesses(browser_domain).close()
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"verified_process_cleanup": stopped}), stderr="")
        if re.search(r"\btaskkill\b", str(command), re.IGNORECASE):
            raise BlockedRule("unverified_taskkill_not_supported", "protocol")
        if re.search(r"\bStop-Process\b.*-Name\b", str(command), re.IGNORECASE):
            raise BlockedRule("process_name_termination_not_supported")
        return self._run_command(command, shell)

    def _run_command(self, command, shell=False):
        require_guest()
        if isinstance(command, str) and not shell:
            command = shlex.split(command)
        if isinstance(command, list):
            command = [os.path.expanduser(arg) if arg.startswith("~/") else arg for arg in command]
        completed = subprocess.run(command, shell=shell, capture_output=True, text=True, timeout=120, check=False)
        if completed.returncode == 9009:
            raise BlockedRule("command_or_app_unavailable")
        if completed.returncode and "ModuleNotFoundError: No module named" in completed.stderr:
            raise BlockedRule("case_python_dependency_unavailable", "environment")
        return completed  # Nonzero findstr/condition results remain original output, not FSQ success.

    def activate(self, window_name, strict=False, by_class=False):
        require_guest()
        name = window_name
        if by_class:
            raise BlockedRule("original_windows_by_class_not_supported")
        user = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user.GetWindowTextLengthW.restype = ctypes.c_int
        user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.GetWindowTextW.restype = ctypes.c_int
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user.GetClassNameW.restype = ctypes.c_int
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetWindowThreadProcessId.restype = wintypes.DWORD
        user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetWindow.restype = wintypes.HWND
        user.IsWindow.argtypes = [wintypes.HWND]
        user.IsWindow.restype = wintypes.BOOL
        user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetForegroundWindow.argtypes = []
        user.GetForegroundWindow.restype = wintypes.HWND
        windows = []

        def window_info(hwnd):
            info = {"hwnd": int(hwnd) if hwnd else None, "is_window": False, "title": None, "class_name": None, "process_id": None, "owner_hwnd": None}
            if not hwnd or not user.IsWindow(hwnd):
                return info
            info["is_window"] = True
            unavailable = []
            length = user.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(length + 1)
            if user.GetWindowTextW(hwnd, title, len(title)) or length == 0:
                info["title"] = title.value
            else:
                unavailable.append("title")
            class_name = ctypes.create_unicode_buffer(256)
            if user.GetClassNameW(hwnd, class_name, len(class_name)):
                info["class_name"] = class_name.value
            else:
                unavailable.append("class_name")
            pid = wintypes.DWORD()
            if user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
                info["process_id"] = pid.value
            else:
                unavailable.append("process_id")
            owner = user.GetWindow(hwnd, 4)
            info["owner_hwnd"] = int(owner) if owner else None
            if unavailable:
                info["unavailable_fields"] = unavailable
            return info

        def activation_details(foreground, enumeration_succeeded):
            return {
                "captured_at": datetime.now().astimezone().isoformat(),
                "requested_window_name": name,
                "enumeration_succeeded": enumeration_succeeded,
                "matching_window_count": len(windows),
                "target_window": window_info(windows[0]) if windows else None,
                "foreground_window": window_info(foreground),
            }

        @callback_type
        def collect(hwnd, _):
            length = user.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value and name.upper() in title.value.upper():
                windows.append(hwnd)
            return True

        user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        enumeration_succeeded = bool(user.EnumWindows(collect, 0))
        if not enumeration_succeeded or not windows:
            raise BlockedRule("required_guest_window_not_found", details=activation_details(user.GetForegroundWindow(), enumeration_succeeded))
        # Reference Windows server: non-strict only checks the matching window exists.
        if strict:
            user.ShowWindow(windows[0], 6)
            time.sleep(1)
            user.ShowWindow(windows[0], 9)
            time.sleep(1)
            foreground = user.GetForegroundWindow()
            if foreground != windows[0]:
                raise BlockedRule("required_guest_window_not_active", details=activation_details(foreground, enumeration_succeeded))

    def setup(self, config):
        require_guest()
        for step in config:
            kind, p = step["type"], step["parameters"]
            if kind not in SETUPS:
                raise BlockedRule("setup_not_implemented:" + kind)
            if kind == "sleep":
                time.sleep(p["seconds"])
            elif kind == "create_folder":
                try:
                    Path(p["path"]).mkdir(parents=True)
                except FileExistsError:
                    pass  # Reference create_folder also accepts an already-existing path.
            elif kind == "download":
                for item in p["files"]:
                    path = Path(item["path"])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    self.download(item["url"], path)
            elif kind == "open":
                path = Path(os.path.expandvars(os.path.expanduser(p["path"])))
                if not path.exists():
                    raise BlockedRule("required_guest_file_not_found")
                os.startfile(path)
                time.sleep(7)  # Original server 5s + controller 2s.
            elif kind == "activate_window":
                self.activate(**p)
            elif kind in {"chrome_open_tabs", "chrome_close_tabs", "update_browse_history", "update_browse_history_edge"}:
                browser_rules.setup(kind, p, self)
            elif kind == "recycle_file":
                from rule_support import optional

                optional("send2trash").send2trash(p["path"])
            elif kind == "launch":
                command = p["command"]
                if re.search(r"\bStop-Process\b.*-Name\b", str(command), re.IGNORECASE):
                    process_rules.stop_vlc(command, require_guest)
                    continue
                if not p.get("shell", False) and isinstance(command, str) and len(command.split()) > 1:
                    command = command.split()
                if isinstance(command, list) and command and command[0] == "socat":
                    from tcp_forward import start

                    self.forwarders.append(start(command, require_guest))
                    continue
                if isinstance(command, list):
                    from launch_context import normalize_launch_command

                    profile = Path.home() / "waa-chrome-profile"
                    command = normalize_launch_command(command, chrome_profile=profile if profile.is_dir() else None)
                executable = command[0] if isinstance(command, list) else shlex.split(command, posix=False)[0].strip('"')
                if not shutil.which(executable) and not Path(executable).is_file() and executable.lower() not in {"start", "cmd", "cmd.exe"}:
                    raise BlockedRule("required_guest_app_unavailable")
                subprocess.Popen(command, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # Original Windows server forces shell=True.
            else:
                until = p.get("until") or {}
                deadline = time.monotonic() + 120
                while True:
                    completed = self.command(p["command"], p.get("shell", False))
                    for field, value in (("stdout", completed.stdout), ("stderr", completed.stderr)):
                        if p.get(field):
                            self.cache_file(p[field]).write_text(value)
                    if not until:
                        if completed.returncode:
                            raise BlockedRule("setup_command_failed")
                        break
                    if (
                        ("returncode" in until and completed.returncode == until["returncode"])
                        or ("stdout" in until and until["stdout"] in completed.stdout)
                        or ("stderr" in until and until["stderr"] in completed.stderr)
                    ):
                        break
                    if time.monotonic() >= deadline:
                        raise BlockedRule("setup_until_timeout")
                    time.sleep(0.3)


def evaluate(evaluator, env):
    """WAA scalar/list, options, postconfig and short-circuit composition semantics.

    Unlike upstream's silent exception-to-zero paths, failures are explicitly unscored.
    """
    stage = "postconfig"
    try:
        for name in _items(evaluator["func"]):
            if name not in METRICS:
                raise BlockedRule("metric_not_implemented:" + name)
        for key in ("result", "expected"):
            for getter in _items(evaluator.get(key, [])):
                if getter and getter["type"] not in GETTERS:
                    raise BlockedRule("getter_not_implemented:" + getter["type"])
        for step in evaluator.get("postconfig", []):
            if step["type"] not in SETUPS:
                raise BlockedRule("setup_not_implemented:" + step["type"])
        env.setup(evaluator.get("postconfig", []))
        history = env.action_history
        if evaluator["func"] == "infeasible":
            if history is None:
                raise BlockedRule("fsq_cli_has_no_waa_FAIL_action_protocol", "protocol")
            return {"status": "scored", "score": int(bool(history) and history[-1] == "FAIL"), "errors": []}
        if history and history[-1] == "FAIL":
            return {"status": "scored", "score": 0, "errors": []}
        is_list = isinstance(evaluator["func"], list)
        functions = _items(evaluator["func"])
        results = evaluator["result"] if is_list else [evaluator["result"]]
        expected = evaluator["expected"] if is_list else [evaluator.get("expected")]
        options = evaluator.get("options", [{} for _ in functions] if is_list else {})
        options = options if is_list else [options]
        if not (len(functions) == len(results) == len(expected) == len(options)):
            raise ValueError("Evaluator length mismatch")
        conj = evaluator.get("conj", "and")
        if conj not in {"and", "or"}:
            raise ValueError("Invalid conjunction")
        scores = []
        for name, res, exp, opts in zip(functions, results, expected, options, strict=True):
            stage = "result"
            actual = env.get(res)
            stage = "expected"
            gold = env.get(exp) if exp else None
            stage = "metric"
            used_options = (opts or {}) if is_list else opts
            if not isinstance(used_options, dict):
                raise TypeError("Metric options must be a mapping")
            if (
                name == "exact_match"
                and res["type"] == "url_dashPart"
                and isinstance(actual, str)
                and isinstance(gold, dict)
                and isinstance(gold.get("expected"), str)
                and "#" not in gold["expected"]
                and "#" in actual
            ):
                actual = actual.split("#", 1)[0]
            score = metric(name, actual, gold, used_options)
            if not isinstance(score, (int, float, bool)) or not math.isfinite(float(score)):
                raise ValueError("Invalid metric score")
            if is_list and conj == "and" and float(score) == 0:
                return {"status": "scored", "score": 0, "errors": []}
            if is_list and conj == "or" and float(score) == 1:
                return {"status": "scored", "score": 1, "errors": []}
            scores.append(score)
        score = (sum(scores) / len(scores) if conj == "and" else max(scores)) if is_list else scores[0]
        return {"status": "scored", "score": score, "errors": []}
    except BlockedRule as exc:
        error = {"stage": stage, "reason": exc.reason, "category": exc.category}
        if exc.details is not None:
            error["details"] = exc.details
        return {"status": "blocked_rule", "score": None, "errors": [error]}
    except Exception as exc:
        return {"status": "scoring_error", "score": None, "errors": [{"stage": stage, "exception": type(exc).__name__}]}
