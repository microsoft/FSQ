# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from browser_rules import get as browser_get
from browser_rules import metric as browser_metric
from format_rules import chart_projection
from format_rules import metric as format_metric
from media_rules import metric as media_metric
from native_rules import NativeEnvironment
from rule_support import BlockedRule, optional


@pytest.fixture
def generic(monkeypatch):
    path = Path(__file__).resolve().parents[1] / ".runtime" / "waa-site"
    if path.is_dir():
        monkeypatch.syspath_prepend(str(path))
    return optional


def test_document_options_and_partial_similarity(tmp_path, generic):
    docx = generic("docx")
    paths = [tmp_path / "a.docx", tmp_path / "b.docx"]
    for path, text in zip(paths, ["Hello world", "Hello worlds"], strict=True):
        document = docx.Document()
        document.add_paragraph(text)
        document.save(path)
    assert format_metric("compare_docx_files", str(paths[0]), str(paths[1]), {}) == 0
    score = format_metric("compare_docx_files", str(paths[0]), str(paths[1]), {"content_only": True})
    assert 0 < score < 1
    document = docx.Document()
    document.add_paragraph("HELLO    WORLD")
    document.save(paths[1])
    assert format_metric("compare_docx_files", str(paths[0]), str(paths[1]), {"ignore_case": True}) == 1
    assert format_metric("compare_docx_files", str(paths[0]), str(paths[1]), {"ignore_case": True, "ignore_blanks": False}) == 0


def test_docx_empty_runs_and_tabstop_fraction(tmp_path, generic):
    docx = generic("docx")
    a, b = tmp_path / "a.docx", tmp_path / "b.docx"
    for path, position in [(a, 914400), (b, 1828800)]:
        document = docx.Document()
        document.add_paragraph("x\ty").paragraph_format.tab_stops.add_tab_stop(position)
        document.save(path)
    score = format_metric("check_tabstops", str(a), str(b), {})
    gold = docx.Document(b).sections[0]
    assert score == 1 - 914400 / (gold.page_width - gold.left_margin - gold.right_margin)
    assert format_metric("has_page_numbers_in_footers", str(a), None, {}) == 0


def test_table_dataframe_headers_rounding_and_false(tmp_path, generic):
    ox = generic("openpyxl")
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    for path, value in [(a, 1.23456), (b, 1.23457)]:
        book = ox.Workbook()
        book.active.append(["Header"])
        book.active.append([value])
        book.save(path)
    options = {"rules": [{"type": "sheet_data", "sheet_idx0": "RI0", "sheet_idx1": "EI0", "precision": 3}]}
    assert format_metric("compare_table", str(a), str(b), options) == 1
    options["rules"][0]["precision"] = 5
    assert format_metric("compare_table", str(a), str(b), options) == 0


def test_chart_projection_title_and_legend_not_whole_xml():
    chart = SimpleNamespace(series=[], title=None, legend=SimpleNamespace(position="r"), tagname="barChart")
    assert chart_projection(SimpleNamespace(_charts=[chart]), ["type", "title", "legend"]) == {"": {"type": "barChart", "title": None, "legend": "r"}}
    with pytest.raises(BlockedRule):
        chart_projection(SimpleNamespace(_charts=[]), ["unimplemented"])


def test_browser_profile_and_sqlite_reference_projections(tmp_path):
    env = NativeEnvironment(tmp_path / "cache", home=tmp_path / "home")
    root = env.home / "AppData/Local/Google/Chrome/User Data/Default"
    root.mkdir(parents=True)
    (root / "Preferences").write_text(json.dumps({"profile": {"name": "test"}, "enable_do_not_track": False, "safebrowsing": {"enhanced": True}}))
    assert browser_get("profile_name", {}, env) == "test"
    assert browser_get("enable_do_not_track", {}, env) == "false"
    assert browser_get("enable_enhanced_safety_browsing", {}, env) == "true"
    with sqlite3.connect(root / "History") as database:
        database.execute("CREATE TABLE urls(url TEXT,title TEXT,last_visit_time INTEGER)")
        database.execute("INSERT INTO urls VALUES ('https://example.test','title',42)")
    assert browser_get("history", {"dest": "history.db"}, env) == [("https://example.test", "title", 42)]


def test_browser_set_membership_duplicate_tabs_and_range_boundary():
    bookmarks = {"bookmark_bar": {"children": [{"type": "folder", "name": "A"}]}}
    assert browser_metric("is_expected_bookmarks", bookmarks, {"type": "bookmark_bar_folders_names", "names": ["A"]}, {}) == 1
    assert browser_metric("is_expected_tabs", [{"url": "http://www.a.test/"}], {"type": "url", "urls": ["http://a.test", "http://a.test"]}, {}) == 0
    assert browser_metric("check_font_size", {"default_font_size": 16}, {"type": "range", "min": 16, "max": 20}, {}) == 0
    assert browser_metric("check_edge_font_size", {"default_font_size": 16}, {"type": "range", "min": 16, "max": 20}, {}) == 1


def test_vlc_comment_quirk_and_blackish_threshold(tmp_path):
    config = tmp_path / "vlcrc"
    config.write_text("#qt-max-volume=200\nqt-slider-colours=99;99;99;100;0;0\n")
    assert media_metric("check_qt_max_volume", str(config), {"expected_qt_max_volume": 200}, {}) == 1
    assert media_metric("check_qt_slider_colours", str(config), {"type": "blackish"}, {}) == 0


def test_optional_absence_is_environment_not_score_zero(monkeypatch):
    monkeypatch.setattr("rule_support.importlib.import_module", mock.Mock(side_effect=ModuleNotFoundError()))
    with pytest.raises(BlockedRule) as caught:
        optional("openpyxl")
    assert caught.value.category == "environment"


def test_calendar_next_monday_and_first_replacement_only():
    from date_rules import get

    config = {"rules": {"relativeTime": {"from": "next Monday"}, "expected": {"time": "{Year}-{Month0D}-{Day0D} {Year}"}}}
    assert get(config, datetime(2026, 11, 23))["expected"]["time"] == "2026-11-30 {Year}"
    assert config["rules"]["expected"]["time"] == "{Year}-{Month0D}-{Day0D} {Year}"


def test_url_shortcuts_on_desktop_accepts_url_and_lnk_shortcuts(tmp_path):
    target_url = "https://www.mathsisfun.com/games/2048.html"
    rule = {"type": "url", "url_content": target_url}

    # 1. Classic .url shortcut
    env_url = NativeEnvironment(tmp_path / "cache_url", home=tmp_path / "home_url")
    desktop = env_url.home / "Desktop"
    desktop.mkdir(parents=True)
    (desktop / "2048.url").write_text(f"[InternetShortcut]\nURL={target_url}\n", encoding="utf-8")
    actual = browser_get("url_shortcuts_on_desktop", {}, env_url)
    assert browser_metric("is_url_shortcut_on_desktop", actual, rule, {}) == 1

    # 2. Direct-URL .lnk shortcut (UTF-16LE arguments)
    env_direct = NativeEnvironment(tmp_path / "cache_direct", home=tmp_path / "home_direct")
    desktop_direct = env_direct.home / "Desktop"
    desktop_direct.mkdir(parents=True)
    (desktop_direct / "2048.lnk").write_bytes(f"--app={target_url}".encode("utf-16-le"))
    actual_direct = browser_get("url_shortcuts_on_desktop", {}, env_direct)
    assert browser_metric("is_url_shortcut_on_desktop", actual_direct, rule, {}) == 1

    # 3. Edge Web App .lnk shortcut (--app-id resolved via Sync Data/LevelDB)
    env_pwa = NativeEnvironment(tmp_path / "cache_pwa", home=tmp_path / "home_pwa")
    desktop_pwa = env_pwa.home / "Desktop"
    desktop_pwa.mkdir(parents=True)
    app_id = "poahllcmmahlafplfhgjomkjmeblpapf"
    (desktop_pwa / "Play Puzzle Game 2048.lnk").write_bytes(f"--profile-directory=Default --app-id={app_id}".encode("utf-16-le"))
    leveldb = env_pwa.home / "AppData/Local/Microsoft/Edge/User Data/Default/Sync Data/LevelDB"
    leveldb.mkdir(parents=True)
    (leveldb / "000003.log").write_bytes(b"\x00web_apps-dt-" + app_id.encode("ascii") + b"\x12\x2a" + target_url.encode("ascii") + b"\x1a\x16Play Puzzle Game 2048")
    actual_pwa = browser_get("url_shortcuts_on_desktop", {}, env_pwa)
    assert browser_metric("is_url_shortcut_on_desktop", actual_pwa, rule, {}) == 1

    # 4. Unrelated .lnk does not falsely match
    env_none = NativeEnvironment(tmp_path / "cache_none", home=tmp_path / "home_none")
    desktop_none = env_none.home / "Desktop"
    desktop_none.mkdir(parents=True)
    (desktop_none / "Microsoft Edge.lnk").write_bytes(b"msedge.exe\x00")
    actual_none = browser_get("url_shortcuts_on_desktop", {}, env_none)
    assert browser_metric("is_url_shortcut_on_desktop", actual_none, rule, {}) == 0


def test_msedge_postconfig_taskkill_maps_to_verified_browser_cleanup():
    import process_rules
    from native_rules import case_coverage

    assert process_rules.browser_cleanup_domain("taskkill /IM msedge.exe /F") == "msedge"
    assert process_rules.browser_cleanup_domain("taskkill /IM chrome.exe /F") == "chrome"
    assert process_rules.browser_cleanup_domain("taskkill /IM notepad.exe /F") is None

    case_path = Path(__file__).resolve().parents[1] / "waa_cases/evaluation_examples_windows/examples/msedge/1c9d2c6c-ae4b-4359-9a93-9d3c42f48417-wos.json"
    coverage = case_coverage(json.loads(case_path.read_text(encoding="utf-8")), domain="msedge")
    assert coverage["fully_supported"] is True
    assert coverage["gaps"] == []


def test_url_query_and_dash_projection_use_native_UIA_facts(monkeypatch):
    monkeypatch.setattr("ui_rules.address_url", lambda config: "https://example.test/a-b?departing=2026-12-01")
    env = mock.Mock()
    assert browser_get("url_dashPart", {"partIndex": 3, "needDeleteId": True, "returnType": "string"}, env) == "a-b"
    config = {"parse_keys": ["departing", "missing"], "replace": {"departing": "time"}}
    assert browser_get("active_tab_url_parse", config, env) == {"time": "2026-12-01", "missing": ""}


def test_json_reference_any_list_not_all_items():
    assert browser_metric("check_direct_json_object", {"key": ["A"]}, {"expect_in_result": True, "expected": {"key": ["A", "B"]}}, {}) == 1
    assert browser_metric("check_direct_json_object", {"key": ["C"]}, {"expect_in_result": True, "expected": {"key": ["A", "B"]}}, {}) == 0


def test_pid_cleanup_uses_verified_ID_never_name(monkeypatch):
    from process_rules import stop_vlc

    process = mock.Mock(pid=42)
    process.name.return_value = "vlc.exe"
    process.exe.return_value = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
    process.username.return_value = r"guest\WDAGUtilityAccount"
    process.create_time.return_value = 100
    psutil = SimpleNamespace(process_iter=lambda: [process], Process=lambda pid: process, NoSuchProcess=type("NoSuchProcess", (Exception,), {}))
    monkeypatch.setattr("process_rules.optional", lambda name: psutil)
    run = mock.Mock()
    monkeypatch.setattr("process_rules.subprocess.run", run)
    stop_vlc(["powershell", "-Command", "Stop-Process", "-Name", "vlc"], lambda: None)
    assert run.call_args.args[0][-1] == "Stop-Process -Id 42"
    with pytest.raises(BlockedRule):
        stop_vlc(["Stop-Process", "-Name", "vlc"], lambda: None)


@pytest.mark.parametrize("command", ["taskkill /IM chrome.exe /F", " TASKKILL /im CHROME.EXE /f "])
def test_reference_chrome_stop_uses_verified_guest_cleanup(tmp_path, monkeypatch, command):
    cleanup = mock.Mock()
    cleanup.close.return_value = [{"pid": 42, "created": 100, "image": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}]
    factory = mock.Mock(return_value=cleanup)
    monkeypatch.setattr("native_rules.require_guest", lambda: None)
    monkeypatch.setattr("session_reset.GuestProcesses", factory)
    run = mock.Mock(side_effect=AssertionError("Must not execute the process-name command"))
    monkeypatch.setattr("native_rules.subprocess.run", run)
    result = NativeEnvironment(tmp_path / "cache").command(command, shell=True)
    factory.assert_called_once_with("chrome")
    cleanup.close.assert_called_once_with()
    run.assert_not_called()
    assert result.returncode == 0
    assert json.loads(result.stdout)["verified_process_cleanup"] == cleanup.close.return_value


def test_reference_chrome_stop_does_not_hide_unverified_pid_failure(tmp_path, monkeypatch):
    from session_reset import ResetFailure

    cleanup = mock.Mock()
    cleanup.close.side_effect = ResetFailure("guest_PID_identity_changed")
    monkeypatch.setattr("native_rules.require_guest", lambda: None)
    monkeypatch.setattr("session_reset.GuestProcesses", mock.Mock(return_value=cleanup))
    monkeypatch.setattr("native_rules.subprocess.run", mock.Mock(side_effect=AssertionError("Must not execute the process-name command")))
    with pytest.raises(ResetFailure, match="guest_PID_identity_changed"):
        NativeEnvironment(tmp_path / "cache").command("taskkill /IM chrome.exe /F", shell=True)


@pytest.mark.parametrize("command", ["taskkill /IM notepad.exe /F", "taskkill /IM chrome.exe", "taskkill /IM chrome.exe /F & echo extra", ["taskkill", "/IM", "chrome.exe", "/F"]])
def test_unrecognized_taskkill_commands_are_not_executed(tmp_path, monkeypatch, command):
    monkeypatch.setattr("native_rules.require_guest", lambda: None)
    run = mock.Mock(side_effect=AssertionError("Must not execute unverified taskkill"))
    monkeypatch.setattr("native_rules.subprocess.run", run)
    with pytest.raises(BlockedRule, match="unverified_taskkill_not_supported"):
        NativeEnvironment(tmp_path / "cache").command(command, shell=True)
    run.assert_not_called()


def test_reference_chrome_stop_checks_guest_guard_before_cleanup(tmp_path, monkeypatch):
    guard = mock.Mock(side_effect=BlockedRule("guest_required"))
    factory = mock.Mock()
    run = mock.Mock(side_effect=AssertionError("Must not execute a real system command"))
    monkeypatch.setattr("native_rules.require_guest", guard)
    monkeypatch.setattr("session_reset.GuestProcesses", factory)
    monkeypatch.setattr("native_rules.subprocess.run", run)
    with pytest.raises(BlockedRule, match="guest_required"):
        NativeEnvironment(tmp_path / "cache").command("taskkill /IM chrome.exe /F", shell=True)
    factory.assert_not_called()
    run.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected_score"),
    [
        ("https://www.drugs.com/sfx/tamiflu-side-effects.html", 1),
        ("https://www.drugs.com/sfx/tamiflu-side-effects.html#common-side-effects", 1),
        ("https://www.drugs.com/sfx/tamiflu-side-effects.html#:~:text=Some%20side%20effects%20of", 1),
        ("https://www.drugs.com/tamiflu.html#side-effects", 1),
        ("https://www.drugs.com/tamiflu.html#side-effects:~:text=Common", 1),
        ("https://www.drugs.com/tamiflu.html", 0),
        ("https://www.drugs.com/tamiflu.html#dosage", 0),
    ],
)
def test_url_dash_part_strips_text_fragments_and_handles_optional_anchors(tmp_path, monkeypatch, url, expected_score):
    from native_rules import evaluate

    monkeypatch.setattr("native_rules.require_guest", lambda: None)
    monkeypatch.setattr("ui_rules.address_url", lambda _cfg: url)
    evaluator = {
        "func": ["exact_match", "exact_match"],
        "conj": "or",
        "result": [
            {"type": "url_dashPart", "goto_prefix": "https://www.", "partIndex": -1, "needDeleteId": False, "returnType": "string"},
            {"type": "url_dashPart", "goto_prefix": "https://www.", "partIndex": -1, "needDeleteId": False, "returnType": "string"},
        ],
        "expected": [
            {"type": "rule", "rules": {"expected": "tamiflu.html#side-effects"}},
            {"type": "rule", "rules": {"expected": "tamiflu-side-effects.html"}},
        ],
    }
    outcome = evaluate(evaluator, NativeEnvironment(tmp_path / "cache"))
    assert outcome["status"] == "scored"
    assert outcome["score"] == expected_score


def test_paint_reference_heuristic_and_missing_result(tmp_path, generic):
    from image_rules import get

    image = generic("PIL.Image")
    path = tmp_path / "canvas.png"
    picture = image.new("RGB", (20, 20), "white")
    for point in ((5, 5), (5, 15), (15, 5), (15, 15)):
        picture.putpixel(point, (255, 0, 0))
    picture.save(path)
    assert get("is_red_circle_present_on_canvas", {"filepath": str(path)}) is True
    assert get("image_dimension_matches_input", {"filepath": str(path), "width": "20", "height": "20"}) is True
    assert get("is_red_circle_present_on_canvas", {"filepath": str(tmp_path / "absent.png")}) == 0


def test_explorer_png_exclusion_and_folder_move_projection(tmp_path):
    from explorer_rules import get

    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    (home / "OldDownloads/Folder").mkdir(parents=True)
    (home / "OldDownloads/Folder/note.txt").write_text("test")
    env = NativeEnvironment(tmp_path / "cache", home=home)
    assert get("is_files_moved_downloads", {"folder_name": "Folder", "file_name": "note.txt"}, env) == "true"
    (home / "Downloads/Folder").mkdir()
    (home / "Downloads/Folder/note.txt").write_text("test")
    assert get("is_files_moved_downloads", {"folder_name": "Folder", "file_name": "note.txt"}, env) == "false"


@pytest.mark.parametrize(
    ("preferences", "expected"),
    [
        ({"default_search_provider": {"synced_guid": "485bf7d3-0215-45af-87dc-538868000092"}}, "DuckDuckGo"),
        ({"default_search_provider": {"guid": "485bf7d3-0215-45af-87dc-538868000092", "reset_occurred": False}}, "DuckDuckGo"),
        (
            {"default_search_provider_data": {"mirrored_template_url_data": {"synced_guid": "485bf7d3-0215-45af-87dc-538868000003"}}},
            "Google",
        ),
        (
            {"default_search_provider_data": {"mirrored_template_url_data": {"short_name": "CustomEngine"}}},
            "CustomEngine",
        ),
        ({}, "Unknown"),
    ],
)
def test_edge_default_search_engine_supports_legacy_and_modern_preferences(tmp_path, preferences, expected):
    env = NativeEnvironment(tmp_path / "cache", home=tmp_path / "home")
    root = env.home / "AppData/Local/Microsoft/Edge/User Data/Default"
    root.mkdir(parents=True)
    (root / "Preferences").write_text(json.dumps(preferences), encoding="utf-8")
    assert browser_get("default_search_engine_from_edge", {}, env) == expected


@pytest.mark.parametrize(
    ("preferences", "local_state", "expected"),
    [
        ({}, None, 0.0),
        ({"edge": {}}, None, 0.0),
        ({"edge": {"super_duper_secure_mode": {}}}, None, 0.0),
        ({"edge": {"super_duper_secure_mode": {"enabled": False}}}, {"smartscreen": {"enabled": False}}, 0.0),
        ({"edge": {"super_duper_secure_mode": {"enabled": True}}}, None, 1.0),
        ({"smartscreen": {"enabled": True}}, None, 1.0),
        ({}, {"smartscreen": {"enabled": True}}, 1.0),
    ],
)
def test_edge_enhanced_safety_browsing_handles_missing_keys_and_smartscreen(tmp_path, preferences, local_state, expected):
    env = NativeEnvironment(tmp_path / "cache", home=tmp_path / "home")
    user_data = env.home / "AppData/Local/Microsoft/Edge/User Data"
    root = user_data / "Default"
    root.mkdir(parents=True)
    (root / "Preferences").write_text(json.dumps(preferences), encoding="utf-8")
    if local_state is not None:
        (user_data / "Local State").write_text(json.dumps(local_state), encoding="utf-8")
    assert browser_get("enable_enhanced_safety_browsing_from_edge", {}, env) == expected


@pytest.mark.parametrize(
    ("preferences", "expected"),
    [
        ({}, 0.0),
        ({"browser": {"clear_data_on_exit": {"cookies": False, "hosted_apps_data": False}}}, 0.0),
        ({"browser": {"clear_data_on_exit": {"cookies": True, "hosted_apps_data": False}}}, 1.0),
        (
            {
                "browser": {
                    "clear_data_on_exit": {
                        "browsing_history": True,
                        "cache": True,
                        "cookies": True,
                        "download_history": True,
                        "form_data": True,
                        "hosted_apps_data": False,
                        "passwords": True,
                        "site_settings": True,
                    }
                }
            },
            1.0,
        ),
    ],
)
def test_edge_data_delete_accepts_cookies_and_full_clear_on_exit(tmp_path, preferences, expected):
    env = NativeEnvironment(tmp_path / "cache", home=tmp_path / "home")
    root = env.home / "AppData/Local/Microsoft/Edge/User Data/Default"
    root.mkdir(parents=True)
    (root / "Preferences").write_text(json.dumps(preferences), encoding="utf-8")
    assert browser_get("data_delete_automacally_from_edge", {}, env) == expected
