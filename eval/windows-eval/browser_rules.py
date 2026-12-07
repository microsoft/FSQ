# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Reference-compatible browser profile JSON/SQLite projections and metrics."""

from __future__ import annotations

import ctypes
import itertools
import json
import re
import shutil
import sqlite3
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse, urlunparse

from rule_support import BlockedRule, optional

GETTERS = {
    "bookmarks",
    "favorites",
    "history",
    "history_for_edge",
    "cookie_data",
    "cookie_data_for_edge",
    "enabled_experiments",
    "profile_name",
    "profile_name_from_edge",
    "default_search_engine",
    "default_search_engine_from_edge",
    "chrome_font_size",
    "edge_font_size",
    "enable_do_not_track",
    "enable_do_not_track_from_edge",
    "enable_enhanced_safety_browsing",
    "enable_enhanced_safety_browsing_from_edge",
    "data_delete_automacally",
    "data_delete_automacally_from_edge",
    "url_shortcuts_on_desktop",
    "open_tabs_info",
    "edge_home_page",
    "edge_default_download_folder",
    "pdf_from_url",
    "page_info",
    "active_tab_info",
    "active_tab_url_parse",
    "url_dashPart",
    "shortcuts_on_desktop",
}
METRICS = {
    "is_expected_bookmarks",
    "is_cookie_deleted",
    "check_history_deleted",
    "check_enabled_experiments",
    "check_font_size",
    "check_edge_font_size",
    "is_url_shortcut_on_desktop",
    "is_expected_tabs",
    "is_expected_active_tab",
    "is_added_to_steam_cart",
    "is_shortcut_on_desktop",
    "check_direct_json_object",
}


def same_url(a, b):
    if a is None or b is None:
        return a == b

    def normalized(url):
        value = urlparse(url)
        return urlunparse(value._replace(scheme=(value.scheme or "http").lower(), netloc=value.netloc.lower().replace("www.", ""), path="" if value.path == "/" else value.path))

    return normalized(a) == normalized(b)


_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_URL_BYTES_RE = re.compile(rb"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_APP_ID_RE = re.compile(r"--app-id=([a-z0-9]+)", re.IGNORECASE)
_PROFILE_DIR_RE = re.compile(r'--profile-directory=(?:"([^"]+)"|([^\s"]+))', re.IGNORECASE)


def _lnk_command_text(path: Path) -> str:
    raw = path.read_bytes()
    parts: list[str] = []
    try:
        lnk_mod = optional("LnkParse3")
    except BlockedRule:
        lnk_mod = None
    if lnk_mod is not None:
        try:
            parsed = lnk_mod.lnk_file(BytesIO(raw)).get_json()
            data = parsed.get("data") or {}
            args = data.get("command_line_arguments")
            if isinstance(args, str) and args:
                parts.append(args)
        except Exception:
            pass
    if not parts:
        # Fallback: extract ASCII and UTF-16LE text runs when LnkParse3 is unavailable.
        parts.append(raw.decode("latin-1", errors="ignore"))
        parts.append(raw.decode("utf-16-le", errors="ignore"))
    return "\n".join(parts)


def _resolve_web_app_url(home: Path, app_id: str, profile: str = "Default") -> str | None:
    marker = f"web_apps-dt-{app_id.lower()}".encode("ascii")
    for browser in ("Microsoft/Edge", "Google/Chrome"):
        leveldb = home / "AppData/Local" / browser / "User Data" / profile / "Sync Data/LevelDB"
        if not leveldb.is_dir():
            continue
        files = sorted(
            (p for p in leveldb.iterdir() if p.is_file() and p.suffix.lower() in {".log", ".ldb"}),
            key=lambda p: p.name,
            reverse=True,
        )
        for file_path in files:
            try:
                data = file_path.read_bytes()
            except OSError:
                continue
            idx = data.rfind(marker)
            if idx < 0:
                continue
            window = data[idx + len(marker) : idx + len(marker) + 512]
            match = _URL_BYTES_RE.search(window)
            if match is not None:
                return match.group(0).decode("ascii", errors="ignore")
    return None


def _shortcut_content_from_lnk(path: Path, home: Path) -> str | None:
    text = _lnk_command_text(path)
    urls: list[str] = []
    for match in _URL_RE.finditer(text):
        url = match.group(0)
        if url not in urls:
            urls.append(url)
    app_match = _APP_ID_RE.search(text)
    if app_match is not None:
        profile_match = _PROFILE_DIR_RE.search(text)
        profile = (profile_match.group(1) or profile_match.group(2)) if profile_match else "Default"
        resolved = _resolve_web_app_url(home, app_match.group(1), profile)
        if resolved and resolved not in urls:
            urls.append(resolved)
    if not urls:
        return None
    return "[InternetShortcut]\n" + "\n".join(f"URL={url}" for url in urls) + "\n"


def _desktop_url_shortcuts(env) -> dict[str, str]:
    desktop = env.home / "Desktop"
    if not desktop.is_dir():
        return {}
    result: dict[str, str] = {}
    for path in desktop.iterdir():
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix == ".url":
            result[path.name] = path.read_text(encoding="utf-8", errors="replace")
        elif suffix == ".lnk":
            resolved = _shortcut_content_from_lnk(path, env.home)
            if resolved is not None:
                result[path.name] = resolved
    return result


def get(kind, config, env):
    if kind in {"active_tab_info", "active_tab_url_parse", "url_dashPart"}:
        from ui_rules import address_url

        url = address_url(config)
        if url is None:
            return None
        if kind == "url_dashPart":
            part = url.split("/")[config["partIndex"]]
            if config["needDeleteId"]:
                part = part.split("?")[0]
            if "#" in part:
                base, fragment = part.split("#", 1)
                fragment = fragment.split(":~:", 1)[0]
                part = f"{base}#{fragment}" if fragment else base
            return {config["key"]: part} if config["returnType"] == "json" else part
        if kind == "active_tab_url_parse":
            query = parse_qs(urlparse(url).query)
            values = {key: query.get(key, [""])[0] for key in config["parse_keys"]}
            for key, replacement in config.get("replace", {}).items():
                values[replacement] = values.pop(key)
            for key, fallback in config.get("or", {}).items():
                values[key] = values[key] or values[fallback]
            return values
    if kind in {"pdf_from_url", "page_info", "active_tab_info"}:
        playwright = optional("playwright.sync_api")
        with playwright.sync_playwright() as client:
            browser = client.chromium.connect_over_cdp("http://127.0.0.1:9222")
            try:
                page = browser.new_page() if kind != "page_info" else browser.contexts[0].new_page()
                target = url if kind == "active_tab_info" else config["path"] if kind == "pdf_from_url" else config["url"]
                page.goto(target)
                if kind == "pdf_from_url":
                    destination = env.cache_file(config["dest"])
                    page.pdf(path=str(destination))
                    return str(destination)
                try:
                    page.wait_for_load_state(config.get("load_state", "load"))
                    title = page.title()
                except playwright.TimeoutError:
                    title = "Load timeout"
                return {"title": title, "url": page.url, "content": page.content()}
            finally:
                browser.close()
    if kind == "shortcuts_on_desktop":
        result = {}
        for path in (env.home / "Desktop").iterdir():
            if path.name.endswith(".lnk"):
                with BytesIO(path.read_bytes()) as data:
                    link = optional("LnkParse3").lnk_file(data)
                with StringIO() as stream:
                    with redirect_stdout(stream):
                        link.print_json(print_all=True)
                    result[path.name] = stream.getvalue()
        return result
    edge = kind.endswith("_edge") or kind in {"favorites", "edge_font_size", "edge_home_page", "edge_default_download_folder"}
    root = env.home / "AppData/Local" / ("Microsoft/Edge/User Data" if edge else "Google/Chrome/User Data")
    if kind == "url_shortcuts_on_desktop":
        return _desktop_url_shortcuts(env)
    if kind == "open_tabs_info":
        playwright = optional("playwright.sync_api")
        with playwright.sync_playwright() as client:
            browser = client.chromium.connect_over_cdp("http://127.0.0.1:9222")
            try:
                result = []
                for context in browser.contexts:
                    for page in context.pages:
                        try:
                            page.wait_for_load_state("networkidle")
                            title = page.title()
                        except playwright.TimeoutError:
                            title = "Load timeout"
                        result.append({"title": title, "url": page.url})
                return result
            finally:
                browser.close()
    if kind in {"history", "history_for_edge", "cookie_data", "cookie_data_for_edge"}:
        cookie = kind.startswith("cookie")
        path = root / "Default" / ("Network/Cookies" if cookie else "History")
        if cookie and config.get("user_data_dir"):
            from pathlib import Path

            path = Path(config["user_data_dir"]) / "Default/Network/Cookies"
        cached = env.cache_file(config["dest"])
        shutil.copyfile(path, cached)
        with sqlite3.connect(cached) as database:
            return database.execute("SELECT * FROM cookies" if cookie else "SELECT url, title, last_visit_time FROM urls").fetchall()
    if kind in {"bookmarks", "favorites"}:
        return json.loads((root / "Default/Bookmarks").read_bytes()).get("roots", {})
    if kind == "enabled_experiments":
        return json.loads((root / "Local State").read_bytes()).get("browser", {}).get("enabled_labs_experiments", [])
    data = json.loads((root / ("Default/Secure Preferences" if kind == "edge_home_page" else "Default/Preferences")).read_bytes())
    if kind == "edge_home_page":
        page = data.get("homepage", {})
        return page.replace("https://", "").replace("http://", "").replace("/", "") if page else "False"
    if kind == "edge_default_download_folder":
        return data.get("download", {}).get("default_directory", {}) or "False"
    if kind in {"profile_name", "profile_name_from_edge"}:
        return data.get("profile", {}).get("name")
    if kind in {"chrome_font_size", "edge_font_size"}:
        default = {"default_fixed_font_size": 13, "default_font_size": 16}
        if not edge:
            default["minimum_font_size"] = 13
        return data.get("webkit", {}).get("webprefs", default)
    if kind.startswith("enable_do_not_track"):
        value = bool(data.get("enable_do_not_track", {}))
        return float(value) if edge else "true" if value else "false"
    if kind.startswith("enable_enhanced"):
        if edge:
            edge_section = data.get("edge")
            sdsm = edge_section.get("super_duper_secure_mode") if isinstance(edge_section, dict) else None
            if isinstance(sdsm, dict) and bool(sdsm.get("enabled")):
                return 1.0
            smartscreen = data.get("smartscreen")
            if isinstance(smartscreen, dict) and bool(smartscreen.get("enabled")):
                return 1.0
            local_state_path = root / "Local State"
            if local_state_path.exists():
                try:
                    local_state = json.loads(local_state_path.read_bytes())
                except (OSError, ValueError):
                    local_state = {}
                ls_smartscreen = local_state.get("smartscreen") if isinstance(local_state, dict) else None
                if isinstance(ls_smartscreen, dict) and bool(ls_smartscreen.get("enabled")):
                    return 1.0
            return 0.0
        value = data.get("safebrowsing", {}).get("enhanced", {})
        return "true" if value else "false"
    if kind.startswith("data_delete"):
        if edge:
            browser_section = data.get("browser")
            clear_on_exit = browser_section.get("clear_data_on_exit") if isinstance(browser_section, dict) else None
            return float(isinstance(clear_on_exit, dict) and bool(clear_on_exit.get("cookies")))
        profile_section = data.get("profile")
        return "true" if isinstance(profile_section, dict) and profile_section.get("default_content_setting_values") is not None else "false"
    if kind.startswith("default_search"):
        engines = {
            "485bf7d3-0215-45af-87dc-538868000001": "Bing" if edge else "Google",
            "485bf7d3-0215-45af-87dc-538868000003": "Google" if edge else "Bing",
            "485bf7d3-0215-45af-87dc-538868000002": "Yahoo!",
            "485bf7d3-0215-45af-87dc-538868000092": "DuckDuckGo",
        }
        provider = data.get("default_search_provider") or {}
        provider_data = data.get("default_search_provider_data") or {}
        template_data = provider_data.get("template_url_data") or {}
        if edge:
            engines["485bf7d3-0215-45af-87dc-538868000015"] = "Yandex"
            mirrored = provider_data.get("mirrored_template_url_data") or {}
            guid = provider.get("synced_guid") or provider.get("guid") or mirrored.get("synced_guid") or template_data.get("synced_guid")
            fallback = mirrored.get("short_name") or template_data.get("short_name") or "Unknown"
            return engines.get(guid, fallback)
        guid = provider.get("guid")
        return engines.get(guid, template_data.get("short_name", "Google"))
    raise BlockedRule("browser_getter_not_implemented:" + kind)


def metric(kind, actual, rule, options):
    if kind == "is_expected_active_tab":
        if not actual:
            return 0
        return int(same_url(rule["url"], actual.get("url") if isinstance(actual, dict) else actual)) if rule["type"] == "url" else 0
    if kind == "is_added_to_steam_cart":
        return int(all(item in actual["content"] for item in rule["items"]))
    if kind == "is_shortcut_on_desktop":
        if rule["type"] == "name":
            return int(any("Name=" + rule["name"] + "\n" in value for value in actual.values()))
        if rule["type"] == "description":
            for value in actual.values():
                try:
                    if rule["description"] in json.loads(value)["data"]["description"]:
                        return 1
                except (ValueError, KeyError, TypeError):
                    continue
            return 0
        raise BlockedRule("reference_shortcut_rule_not_implemented", "protocol")
    if kind == "check_direct_json_object":
        if isinstance(actual, str):
            actual = json.loads(actual.strip().replace("'", '"'))
        if actual is None:
            return 0
        try:
            for key, expected in rule["expected"].items():
                if not rule.get("expect_in_result", False):
                    if expected != actual.get(key):
                        return 0
                elif isinstance(expected, list):
                    if not isinstance(actual.get(key), list) or not any(value in actual[key] for value in expected):
                        return 0
                elif isinstance(expected, str):
                    if expected not in actual.get(key):
                        return 0
                else:
                    return 0
            return 1
        except (AttributeError, TypeError):
            return 0
    if kind == "is_expected_bookmarks":
        if not actual:
            return 0
        children = actual["bookmark_bar"]["children"]
        if rule["type"] == "bookmark_bar_folders_names":
            return int(set(rule["names"]) <= {x["name"] for x in children if x["type"] == "folder"})
        if rule["type"] == "bookmark_bar_websites_urls":
            return int(set(rule["urls"]) <= {x["url"] for x in children if x["type"] == "url"})
        if rule["type"] == "liked_authors_websites_urls":
            folder = next((x for x in children if x["type"] == "folder" and x["name"] == "Liked Authors"), None)
            if folder is None:
                return 0
            urls = {x["url"] for x in folder["children"] if x["type"] == "url"}
            choices = [[x] if isinstance(x, str) else x for x in rule["urls"]]
            return int(any(set(combination) == urls for combination in itertools.product(*choices)))
    if kind == "is_cookie_deleted" and rule["type"] == "domains":
        return int(not any(same_url(domain, cookie[1]) for domain in rule["domains"] for cookie in actual))
    if kind == "check_history_deleted" and rule["type"] == "keywords":
        return int(not any(keyword in row[0] for keyword in rule["keywords"] for row in actual))
    if kind == "check_enabled_experiments" and rule["type"] == "names":
        return int([name.split("@")[0] for name in actual] == rule["names"])
    if kind in {"check_font_size", "check_edge_font_size"}:
        value = actual["default_font_size"]
        if rule["type"] == "value":
            return int(value == rule["value"])
        if rule["type"] == "range":
            return int((rule["min"] <= value if kind == "check_edge_font_size" else rule["min"] < value) and value < rule["max"])
    if kind == "is_url_shortcut_on_desktop" and rule["type"] == "url":
        expected = rule["url_content"]
        for value in actual.values():
            if expected in value:
                return 1
            for match in _URL_RE.finditer(value):
                if same_url(expected, match.group(0)):
                    return 1
        return 0
    if kind == "is_expected_tabs" and rule["type"] == "url":
        # Reference bipartite equality, not a set comparison (duplicates matter).
        urls = [x["url"] for x in actual]
        remaining = list(urls)
        for url in rule["urls"]:
            index = next((i for i, value in enumerate(remaining) if same_url(url, value)), None)
            if index is None:
                return 0
            remaining.pop(index)
        return int(not remaining)
    raise BlockedRule("browser_rule_variant_not_implemented:" + kind)


def _same_url_host(a, b):
    if not a or not b:
        return False
    host_a = urlparse(a).netloc.lower().removeprefix("www.")
    host_b = urlparse(b).netloc.lower().removeprefix("www.")
    return bool(host_a) and host_a == host_b


def _close_chrome_tab_via_ui(page, context):
    """Close the active Chrome tab via its UIA TabCloseButton so Chrome records it in Recently Closed."""
    if sys.platform != "win32":
        return False
    try:
        page.bring_to_front()
    except Exception:
        pass
    time.sleep(0.3)
    try:
        from pywinauto import Application

        user32 = ctypes.windll.user32
        hwnds = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if "Google Chrome" in buf.value:
                    hwnds.append(hwnd)
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not hwnds:
            return False
        win = Application(backend="uia").connect(handle=hwnds[0]).window(handle=hwnds[0])
        tabs = [t for t in win.descendants(control_type="TabItem") if t.class_name() == "Tab"]
        if not tabs:
            return False
        selected = next((t for t in tabs if t.is_selected()), tabs[-1])
        close_btn = next((b for b in selected.descendants(control_type="Button") if b.class_name() == "TabCloseButton" or "close" in b.window_text().lower()), None)
        if close_btn is None:
            return False
        close_btn.invoke()
    except Exception:
        return False
    for _ in range(15):
        if page.is_closed() or page not in context.pages:
            return True
        time.sleep(0.2)
    return page.is_closed() or page not in context.pages


def setup(kind, parameters, env=None):
    if kind in {"update_browse_history", "update_browse_history_edge"}:
        if env.reference_assets is None or not (env.reference_assets / "history_empty.sqlite").is_file():
            raise BlockedRule("reference_history_seed_unavailable", "environment")
        cached = env.cache_file("history_new.sqlite")
        shutil.copyfile(env.reference_assets / "history_empty.sqlite", cached)
        for item in parameters["history"]:
            instant = datetime.now() - timedelta(seconds=item["visit_time_from_now_in_seconds"])
            timestamp = int((instant - datetime(1601, 1, 1)).total_seconds() * 1000000)
            with sqlite3.connect(cached) as database:
                cursor = database.execute("INSERT INTO urls (url,title,visit_count,typed_count,last_visit_time,hidden) VALUES (?,?,?,?,?,?)", (item["url"], item["title"], 1, 0, timestamp, 0))
                database.execute("INSERT INTO visits (url,visit_time,from_visit,transition,segment_id,visit_duration) VALUES (?,?,?,?,?,?)", (cursor.lastrowid, timestamp, 0, 805306368, 0, 0))
        browser = "Microsoft/Edge" if kind.endswith("_edge") else "Google/Chrome"
        target = env.home / "AppData/Local" / browser / "User Data/Default/History"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, target)
        # Guest-owned Windows file permissions replace the source's Linux chown boundary.
        return
    with optional("playwright.sync_api").sync_playwright() as client:
        try:
            browser = client.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=30000)
        except Exception as error:
            raise BlockedRule("browser_cdp_connection_failed:" + type(error).__name__, "environment") from None
        context = browser.contexts[0]
        if kind == "chrome_open_tabs":
            for index, url in enumerate(parameters["urls_to_open"]):
                page = context.new_page()
                try:
                    page.goto(url, timeout=60000)
                except Exception as error:
                    raise BlockedRule("original_setup_navigation_failed:" + type(error).__name__, "environment") from None
                if index == 0:
                    context.pages[0].close()
        elif kind == "chrome_close_tabs":
            for url in parameters["urls_to_close"]:
                page = next((p for p in context.pages if same_url(p.url, url)), None)
                if page is None:
                    page = next((p for p in context.pages if _same_url_host(p.url, url)), None)
                if page:
                    if not _close_chrome_tab_via_ui(page, context):
                        page.close()
        else:
            raise BlockedRule("browser_setup_not_implemented:" + kind)
