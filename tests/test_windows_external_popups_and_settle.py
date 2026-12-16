# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from PIL import Image
from pydantic import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

from fsq_agent.adapters.cli._quick_test_spec import merge_quick_test_replay_inputs, merge_quick_test_run_inputs
from fsq_agent.adapters.cli._windows_sandbox import (
    SandboxCommandSpec,
    _build_guest_cli_args,
    _effective_sandbox_external_popups,
    _resolve_effective_sandbox_spec,
    _stage_guest_target_spec,
)
from fsq_agent.application import ApplicationError, QuickTestPrepareRequest, QuickTestSpec, prepare_quick_test
from fsq_agent.config import load_project_config
from fsq_agent.drivers.windows import _pywinauto
from fsq_agent.drivers.windows._pywinauto import PywinautoWindowsDriver
from fsq_agent.models import (
    ConfigurationError,
    ExternalPopupRule,
    ExternalPopupSettings,
    WindowsAnchor,
    WindowsAssertElementsOrderParams,
    WindowsAssertNotVisibleParams,
    WindowsHarnessSettings,
    WindowsLocator,
    WindowsPressKeyParams,
    WindowsTypeTextParams,
)


def test_external_popup_rule_and_settings_validation() -> None:
    # Default enables system_auth preset with 3 concrete rules.
    default_settings = ExternalPopupSettings()
    assert default_settings.presets == ["system_auth"]
    names = [rule.name for rule in default_settings.resolved_rules()]
    assert names == ["wam_appframe_host", "wam_explorer_frame", "credential_ui_broker"]

    # Preset deduplication and file_dialog expansion.
    both = ExternalPopupSettings(presets=["system_auth", "file_dialog", "system_auth"])
    assert both.presets == ["system_auth", "file_dialog"]
    assert [r.name for r in both.resolved_rules()][-1] == "win32_file_dialog"

    # WindowsHarnessSettings defaults to ExternalPopupSettings().
    assert WindowsHarnessSettings().external_popups == ExternalPopupSettings()

    # Empty filter rule is rejected.
    with pytest.raises(ValidationError, match="at least one"):
        ExternalPopupRule(name="too_broad")

    # Invalid regex is rejected at validation time.
    with pytest.raises(ValidationError, match="Invalid external popup title_re"):
        ExternalPopupRule(name="bad_regex", title_re="[unclosed")


def test_project_config_and_spec_external_popups_windows_only(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "fsq.yaml").write_text(
        """
windows:
  app: edge
  external_popups:
    presets:
      - system_auth
      - file_dialog
    custom_rules:
      - name: custom_auth
        process_name: CustomBroker.exe
        title_re: "Sign in"
""",
        encoding="utf-8",
    )
    cfg = load_project_config(tmp_path)
    assert cfg is not None
    assert cfg.windows is not None
    assert cfg.windows.external_popups is not None
    assert cfg.windows.external_popups.presets == ["system_auth", "file_dialog"]
    assert [r.name for r in cfg.windows.external_popups.custom_rules] == ["custom_auth"]

    # Non-Windows platform rejects external_popups in fsq.yaml.
    (tmp_path / "fsq.yaml").write_text(
        "web:\n  external_popups:\n    presets: [system_auth]\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError):
        load_project_config(tmp_path)

    # Non-Windows platform rejects target.external_popups in QuickTestSpec.
    spec = QuickTestSpec.model_validate(
        {
            "platform": "web",
            "goal": "Open page",
            "target": {"external_popups": {"presets": ["system_auth"]}},
        }
    )
    with pytest.raises(ApplicationError, match="external_popups"):
        merge_quick_test_run_inputs(
            spec=spec,
            platform=None,
            goal=None,
            app=None,
            target_id=None,
            url=None,
            sandbox=None,
            save_case=None,
            project_config=None,
        )

    with pytest.raises(ApplicationError, match="external_popups"):
        merge_quick_test_replay_inputs(
            spec=spec,
            case_platform="web",
            app=None,
            device=None,
            url=None,
            sandbox=None,
            project_config=None,
        )


def test_wsb_guest_spec_stages_external_popups(tmp_path: Path) -> None:
    popups = ExternalPopupSettings(
        presets=["system_auth", "file_dialog"],
        custom_rules=[ExternalPopupRule(name="custom", class_name="CustomPopup")],
    )
    spec = SandboxCommandSpec(
        kind="case_create",
        current_directory=tmp_path,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
        external_popups=popups,
    )
    _, cli_args = _build_guest_cli_args(spec)
    assert "--spec" in cli_args
    assert r"C:\fsq_sandbox\_guest_spec.json" in cli_args

    _stage_guest_target_spec(spec, tmp_path)
    guest_spec = json.loads((tmp_path / "_guest_spec.json").read_text(encoding="utf-8"))
    assert guest_spec["target"]["external_popups"]["presets"] == ["system_auth", "file_dialog"]
    assert guest_spec["target"]["external_popups"]["custom_rules"][0]["name"] == "custom"


def test_wsb_inherits_project_config_external_popups_when_spec_omits_it(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "fsq.yaml").write_text(
        """
windows:
  app: edge
  external_popups:
    presets:
      - system_auth
      - file_dialog
""",
        encoding="utf-8",
    )
    spec = SandboxCommandSpec(
        kind="quick_test_run",
        current_directory=repo,
        output_format="jsonl",
        non_interactive=True,
        goal="Sign in",
    )
    effective = _effective_sandbox_external_popups(spec)
    assert effective is not None
    assert effective.presets == ["system_auth", "file_dialog"]

    effective_spec = _resolve_effective_sandbox_spec(spec)
    _, cli_args = _build_guest_cli_args(effective_spec)
    assert "--spec" in cli_args
    staging = tmp_path / "staging"
    staging.mkdir()
    _stage_guest_target_spec(effective_spec, staging)
    guest_spec = json.loads((staging / "_guest_spec.json").read_text(encoding="utf-8"))
    assert guest_spec["target"]["external_popups"]["presets"] == ["system_auth", "file_dialog"]


def test_application_prepare_rejects_external_popups_on_non_windows(tmp_path: Path) -> None:
    req = QuickTestPrepareRequest(
        platform="web",
        goal="Open homepage",
        url="https://example.com/",
        external_popups=ExternalPopupSettings(presets=["system_auth"]),
        project_directory=tmp_path,
    )
    with pytest.raises(ApplicationError, match="external_popups"):
        prepare_quick_test(req)


def test_driver_external_popup_rule_matching_and_shell_denylist() -> None:
    settings = ExternalPopupSettings(
        presets=["system_auth"],
        custom_rules=[
            ExternalPopupRule(name="allow_shell_attempt", class_name="Shell_TrayWnd", lifecycle="any"),
            ExternalPopupRule(name="custom_titled", process_name="Helper.exe", title_re=r"Verify\s+Account", lifecycle="post_launch_only"),
        ],
    )
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe", external_popups=settings)
    driver._launched = True
    driver._pre_existing_handles = {900}

    windows = {
        100: {"pid": 10, "exe": r"C:\Edge\msedge.exe", "class": "Chrome_WidgetWin_1", "title": "Edge", "visible": True, "iconic": False, "enabled": False, "owner": 0},
        200: {
            "pid": 20,
            "exe": r"C:\Windows\System32\ApplicationFrameHost.exe",
            "class": "ApplicationFrameWindow",
            "title": "Microsoft account",
            "visible": True,
            "iconic": False,
            "enabled": True,
            "owner": 0,
        },
        201: {
            "pid": 21,
            "exe": r"C:\Windows\System32\CredentialUIBroker.exe",
            "class": "Credential Dialog Xaml Host",
            "title": "Windows Security",
            "visible": True,
            "iconic": False,
            "enabled": True,
            "owner": 0,
        },
        300: {"pid": 30, "exe": r"C:\Windows\explorer.exe", "class": "Shell_TrayWnd", "title": "", "visible": True, "iconic": False, "enabled": True, "owner": 0},
        400: {"pid": 40, "exe": r"C:\Tools\Helper.exe", "class": "HelperWnd", "title": "Verify Account", "visible": True, "iconic": False, "enabled": True, "owner": 0},
        900: {
            "pid": 20,
            "exe": r"C:\Windows\System32\ApplicationFrameHost.exe",
            "class": "ApplicationFrameWindow",
            "title": "Old App",
            "visible": True,
            "iconic": False,
            "enabled": True,
            "owner": 0,
        },
    }

    driver._window_process_id = lambda h: windows[h]["pid"] if h in windows else None  # type: ignore[method-assign]
    driver._process_executable_path = lambda pid: next((w["exe"] for w in windows.values() if w["pid"] == pid), None)  # type: ignore[method-assign]
    driver._window_class_name = lambda h: windows[h]["class"]  # type: ignore[method-assign]
    driver._window_title_text = lambda h: windows[h]["title"]  # type: ignore[method-assign]
    driver._is_win32_window_visible = lambda h: bool(windows[h]["visible"])  # type: ignore[method-assign]
    driver._is_window_iconic = lambda h: bool(windows[h]["iconic"])  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda h: bool(windows[h]["enabled"])  # type: ignore[method-assign]
    driver._window_owner_handle = lambda h: int(windows[h]["owner"])  # type: ignore[method-assign]

    # WAM ApplicationFrameWindow matches when target (100) is disabled and post-launch.
    assert driver._is_owned_popup(200, 100, 10) is True
    # Pre-existing ApplicationFrameWindow (900) is rejected by post_launch_only.
    assert driver._is_owned_popup(900, 100, 10) is False
    # Shell_TrayWnd is permanently denied even with custom lifecycle="any" rule.
    assert driver._is_owned_popup(300, 100, 10) is False
    # Custom rule AND matching (process_name + title_re) succeeds.
    assert driver._is_owned_popup(400, 100, 10) is True
    windows[400]["title"] = "Other Title"
    assert driver._is_owned_popup(400, 100, 10) is False

    # When main window (100) is enabled again, WAM ApplicationFrameWindow (require_target_disabled=True) no longer matches,
    # while CredentialUIBroker (require_target_disabled=False) still matches.
    windows[100]["enabled"] = True
    driver._is_target_or_owned_modal_disabled = lambda _h, _p: False  # type: ignore[method-assign]
    assert driver._is_owned_popup(200, 100, 10) is False
    assert driver._is_owned_popup(201, 100, 10) is True

    # Foreground check authorizes matched external popup without raising.
    driver._foreground_window_handle = lambda: 201  # type: ignore[method-assign]
    assert driver._is_target_foreground(100) is True


def test_composite_owned_popups_expands_canvas_only_when_requested() -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    base_rect = (100, 100, 300, 300)  # 200x200
    popup_rect = (250, 150, 450, 350)  # extends 150px right and 50px bottom outside base_rect

    driver._enumerate_visible_owned_popups = lambda _h, _p, _r: [(200, popup_rect)]  # type: ignore[method-assign]
    driver._virtual_screen_rect = lambda: (0, 0, 1920, 1080)  # type: ignore[method-assign]
    driver._window_process_id = lambda h: 20 if h == 200 else 10  # type: ignore[method-assign]
    driver._is_owned_popup = lambda c, _h, _p: c == 200  # type: ignore[method-assign]
    driver._capture_window_via_print_window = lambda _h: Image.new("RGB", (200, 200), color=(255, 0, 0))  # type: ignore[method-assign]

    # expand_canvas=True expands to union (100,100)-(450,350) => 350x250.
    base_img = Image.new("RGB", (200, 200), color=(0, 0, 255))
    expanded = driver._composite_owned_popups(base_img, 100, 10, base_rect, expand_canvas=True)
    assert expanded.size == (350, 250)
    assert expanded.getpixel((10, 10)) == (0, 0, 255)
    assert expanded.getpixel((300, 100)) == (255, 0, 0)
    expanded.close()

    # expand_canvas=False keeps exact base_rect dimensions (200x200) for 1:1 visual mapping.
    base_img2 = Image.new("RGB", (200, 200), color=(0, 0, 255))
    fixed = driver._composite_owned_popups(base_img2, 100, 10, base_rect, expand_canvas=False)
    assert fixed.size == (200, 200)
    fixed.close()


def test_bounds_settle_waits_for_animation_and_falls_back_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    now = {"t": 0.0}
    sleeps: list[float] = []

    def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now["t"] += seconds

    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=_fake_sleep))

    # Animating control moves twice, then stabilizes on two consecutive reads.
    rects = iter(
        [
            SimpleNamespace(left=50, top=10, right=150, bottom=50),
            SimpleNamespace(left=100, top=10, right=200, bottom=50),
            SimpleNamespace(left=100, top=10, right=200, bottom=50),
        ]
    )
    control = SimpleNamespace(rectangle=lambda: next(rects))
    settled = driver._wait_for_control_bounds_settle(control, (0, 10, 100, 50))
    assert settled == (100, 10, 200, 50)
    assert len(sleeps) == 3

    # Continuously moving control proceeds with latest valid bounds at 500ms timeout without error.
    now["t"] = 0.0
    sleeps.clear()
    step = {"i": 0}

    def _always_moving():
        step["i"] += 1
        x = step["i"] * 10
        return SimpleNamespace(left=x, top=10, right=x + 100, bottom=50)

    moving_control = SimpleNamespace(rectangle=_always_moving)
    final_bounds = driver._wait_for_control_bounds_settle(moving_control, (0, 10, 100, 50))
    assert final_bounds[0] > 0
    assert now["t"] >= _pywinauto._BOUNDS_SETTLE_TIMEOUT_SECONDS - 1e-6


def test_type_text_settles_bounds_before_click_and_type(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    events: list[str] = []

    class _FakeControl:
        element_info = SimpleNamespace(element=object())

        def rectangle(self):
            return SimpleNamespace(left=10, top=20, right=110, bottom=60)

        def click_input(self) -> None:
            events.append("click_input")

        def set_focus(self) -> None:
            events.append("set_focus")

        def type_keys(self, text: str, **_kwargs) -> None:
            events.append(f"type:{text}")

    fake_ctrl = _FakeControl()
    driver._ensure_window_foreground_if_configured = lambda: 100  # type: ignore[method-assign]
    driver._control_with_retry_flag = lambda _params: (fake_ctrl, False)  # type: ignore[method-assign]
    driver._require_foreground = lambda _hwnd: None  # type: ignore[method-assign]

    def _fake_settle(_ctrl, bounds):
        events.append(f"settle:{bounds}")
        return bounds

    driver._wait_for_control_bounds_settle = _fake_settle  # type: ignore[method-assign]
    monkeypatch.setattr(_pywinauto.time, "sleep", lambda _s: None)

    result = driver._type_text(WindowsTypeTextParams(locator=WindowsLocator(title="Email"), text="hello", clear=True))
    assert result["status"] == "passed"
    assert events[0] == "settle:(10, 20, 110, 60)"
    assert events[1] == "click_input"
    assert events[2] == "set_focus"
    assert events[3] == "type:^a{BACKSPACE}"
    assert events[4] == "type:hello"


def test_resolve_locator_point_settles_sliding_anchored_and_centered_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    now = {"t": 0.0}
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s)))
    driver._win32_window_rect = lambda _h: (100, 100, 500, 500)  # type: ignore[method-assign]
    driver._point_in_authorized_popup = lambda _x, _y, _h: False  # type: ignore[method-assign]
    driver._require_window = lambda: SimpleNamespace(handle=100)  # type: ignore[method-assign]

    # Anchored control starts sliding in from outside window rect (left=0..80), then settles inside (200..300).
    sliding_rects = iter(
        [
            SimpleNamespace(left=0, top=150, right=80, bottom=200),
            SimpleNamespace(left=200, top=150, right=300, bottom=200),
            SimpleNamespace(left=200, top=150, right=300, bottom=200),
        ]
    )
    anchored_ctrl = SimpleNamespace(element_info=SimpleNamespace(element=object()), rectangle=lambda: next(sliding_rects))
    driver._control_from_kwargs = lambda _loc: anchored_ctrl  # type: ignore[method-assign]

    point, _retried, bounds = driver._resolve_locator_point_with_bounds(
        {"title": "Next"},
        anchor=WindowsAnchor(x=0.5, y=0.5),
        hwnd=100,
        validate_center=True,
    )
    assert bounds == (200, 150, 300, 200)
    assert point == (250, 175)

    # Unanchored control recomputes center after settling.
    now["t"] = 0.0

    class _Rect:
        def __init__(self, left: int, top: int, right: int, bottom: int) -> None:
            self.left, self.top, self.right, self.bottom = left, top, right, bottom

        def mid_point(self) -> tuple[int, int]:
            return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    center_rects = iter([_Rect(120, 120, 160, 160), _Rect(300, 200, 400, 300), _Rect(300, 200, 400, 300)])
    centered_ctrl = SimpleNamespace(element_info=SimpleNamespace(element=object()), rectangle=lambda: next(center_rects))
    driver._control_from_kwargs = lambda _loc: centered_ctrl  # type: ignore[method-assign]

    point2, _retried2, bounds2 = driver._resolve_locator_point_with_bounds(
        {"title": "Sign in"},
        anchor=None,
        hwnd=100,
        validate_center=True,
    )
    assert bounds2 == (300, 200, 400, 300)
    assert point2 == (350, 250)


def test_type_text_escapes_pywinauto_metacharacters_and_sanitizes_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    monkeypatch.setattr(_pywinauto.time, "sleep", lambda _s: None)
    driver._ensure_window_foreground_if_configured = lambda: None  # type: ignore[method-assign]
    driver._require_foreground = lambda _hwnd: None  # type: ignore[method-assign]

    typed: list[str] = []
    ctrl = SimpleNamespace(
        click_input=lambda: None,
        type_keys=lambda text, **_kw: typed.append(text),
    )
    driver._control_with_retry_flag = lambda _p: (ctrl, False)  # type: ignore[method-assign]

    complex_sample = "My+Pass^w%1~2(a){2026}!"
    driver._type_text(WindowsTypeTextParams(locator=WindowsLocator(title="Password"), text=complex_sample, clear=False))
    assert typed == ["My{+}Pass{^}w{%}1{~}2{(}a{)}{{}2026{}}!"]
    if os.name == "nt":
        from pywinauto.keyboard import parse_keys

        parsed_actions = parse_keys(typed[0], with_spaces=True)
        reconstructed = "".join(a.key_description() for a in parsed_actions)
        assert reconstructed == complex_sample

    # Dispatch error never echoes raw input or {2026} substring.
    def _boom_type_keys(_text: str, **_kw):
        raise RuntimeError("Unknown code: 2026")

    ctrl_fail = SimpleNamespace(click_input=lambda: None, type_keys=_boom_type_keys)
    driver._control_with_retry_flag = lambda _p: (ctrl_fail, False)  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="Failed to type text into Windows control") as exc_info:
        driver._type_text(WindowsTypeTextParams(locator=WindowsLocator(title="Password"), text=complex_sample, clear=False))
    assert "2026" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_press_key_dispatches_to_foreground_popup_when_bound_window_disabled_or_external() -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    sent_keys: list[str] = []

    class _DisabledMainWindow:
        def type_keys(self, *_a, **_kw) -> None:
            raise AssertionError("window.type_keys must not be called on disabled owner window")

    driver._ensure_window_foreground = lambda: (_DisabledMainWindow(), 100)  # type: ignore[method-assign]
    driver._require_foreground = lambda _h: setattr(driver, "_observed_foreground_hwnd", 200)  # type: ignore[method-assign]
    driver._window_process_id = lambda _h: 10  # type: ignore[method-assign]
    driver._is_external_popup = lambda _fg, _h, _p: False  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda _h: False  # type: ignore[method-assign]
    driver._send_desktop_keys = sent_keys.append  # type: ignore[method-assign]

    res = driver._press_key(WindowsPressKeyParams(key="{ENTER}"))
    assert res["status"] == "passed"
    assert sent_keys == ["{ENTER}"]


def test_dwm_cloaked_windows_excluded_from_prelaunch_and_external_popups() -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    driver._launched = True
    cloaked_state = {200: True, 300: True}

    driver._list_top_windows = lambda **_kw: [SimpleNamespace(handle=200, process_id=20), SimpleNamespace(handle=300, process_id=30)]  # type: ignore[method-assign]
    driver._list_process_ids = lambda: [20, 30]  # type: ignore[method-assign]
    driver._resolve_window_candidate_pid = lambda _e, h: 20 if h == 200 else 30  # type: ignore[method-assign]
    driver._safe_normalized_process_path = lambda pid: r"c:\windows\system32\applicationframehost.exe" if pid == 20 else r"c:\edge\msedge.exe"  # type: ignore[method-assign]
    driver._is_window_cloaked = lambda h: cloaked_state.get(h, False)  # type: ignore[method-assign]
    driver._is_win32_window_visible = lambda _h: True  # type: ignore[method-assign]
    driver._is_window_iconic = lambda _h: False  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda h: h != 100  # type: ignore[method-assign]
    driver._window_owner_handle = lambda _h: 0  # type: ignore[method-assign]
    driver._window_class_name = lambda _h: "ApplicationFrameWindow"  # type: ignore[method-assign]
    driver._window_process_id = lambda h: 20 if h == 200 else (30 if h == 300 else 10)  # type: ignore[method-assign]
    driver._process_executable_path = lambda pid: r"C:\Windows\System32\ApplicationFrameHost.exe" if pid == 20 else r"C:\Edge\msedge.exe"  # type: ignore[method-assign]

    # Cloaked pooled ApplicationFrameWindow (200) and cloaked other-desktop Edge (300) are NOT added to _pre_existing_handles.
    all_handles, vis_handles, _, _ = driver._snapshot_pre_launch_state(r"c:\edge\msedge.exe")
    assert 200 not in all_handles
    assert 300 not in all_handles
    assert 200 not in vis_handles
    driver._pre_existing_handles = all_handles

    # While still cloaked, _is_external_popup, launch candidate enumeration (including hidden flag), and _try_connect_window_handle reject them.
    assert driver._is_external_popup(200, 100, 10) is False
    new_direct, restored, host_frames, hidden_post_launch = driver._enumerate_launch_window_candidates(r"c:\edge\msedge.exe")
    assert new_direct == []
    assert restored == []
    assert host_frames == []
    assert hidden_post_launch is False
    assert driver._try_connect_window_handle(object, 200, wait_for="exists visible") is None

    # Once Windows uncloaks the pooled frame to show WAM, it becomes eligible.
    cloaked_state[200] = False
    assert driver._is_external_popup(200, 100, 10) is True


def test_foreground_popup_priority_parent_scope_and_assert_not_visible_across_popups() -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")

    class _Node:
        def __init__(self, title: str, control_type: str, *, children: list[_Node] | None = None) -> None:
            self._title = title
            self._type = control_type
            self._children = list(children or [])
            self.element_info = SimpleNamespace(control_type=control_type, automation_id="", class_name="")

        def window_text(self) -> str:
            return self._title

        def is_visible(self) -> bool:
            return True

        def descendants(self, **kwargs):
            out: list[_Node] = []
            for child in self._children:
                if ("control_type" not in kwargs or child._type == kwargs["control_type"]) and ("title" not in kwargs or child._title == kwargs["title"]):
                    out.append(child)
                out.extend(child.descendants(**kwargs))
            return out

    bg_sign_in = _Node("Sign in", "Button")
    fg_sign_in = _Node("Sign in", "Button")
    popup_group = _Node("Microsoft account", "Pane", children=[fg_sign_in])
    main_win = _Node("Edge", "Window", children=[bg_sign_in])
    popup_win = _Node("WAM", "Window", children=[popup_group])

    driver._require_window = lambda: main_win  # type: ignore[method-assign]
    driver._real_window_handle = lambda w: 100 if w is main_win else None  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda _h: False  # type: ignore[method-assign]
    driver._active_auxiliary_windows = lambda _w: [popup_win]  # type: ignore[method-assign]

    # Disabled background main window's "Sign in" button does not shadow foreground WAM popup's "Sign in" button.
    resolved = driver._resolve_control_once({"title": "Sign in", "control_type": "Button"})
    assert resolved is fg_sign_in

    # Literal parent_title works on positive lookup without regex.
    resolved_scoped = driver._resolve_control_once({"title": "Sign in", "control_type": "Button", "parent_title": "Microsoft account"})
    assert resolved_scoped is fg_sign_in

    # assert_not_visible detects visible controls inside active external popups.
    not_vis = driver._assert_not_visible(WindowsAssertNotVisibleParams(locator=WindowsLocator(title="Sign in", control_type="Button", parent_title="Microsoft account")))
    assert not_vis["status"] == "failed"
    assert not_vis["failure_category"] == "assertion_error"

    # Even when main window is enabled (e.g. CredentialUIBroker), live foreground popup overrides stale _observed_foreground_hwnd.
    driver._observed_foreground_hwnd = 100
    driver._is_win32_window_enabled = lambda _h: True  # type: ignore[method-assign]
    driver._foreground_window_handle = lambda: 201  # type: ignore[method-assign]
    driver._window_process_id = lambda _h: 10  # type: ignore[method-assign]
    driver._is_owned_popup = lambda fg, _h, _p: fg == 201  # type: ignore[method-assign]
    assert driver._resolve_control_once({"title": "Sign in", "control_type": "Button"}) is fg_sign_in


def test_external_popup_rejects_foreign_gw_owner_and_minimized_target() -> None:
    settings = ExternalPopupSettings(presets=["system_auth", "file_dialog"])
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe", external_popups=settings)
    driver._launched = True

    windows = {
        100: {"pid": 10, "exe": r"C:\Edge\msedge.exe", "class": "Chrome_WidgetWin_1", "visible": True, "iconic": False, "enabled": False, "owner": 0},
        101: {"pid": 10, "exe": r"C:\Edge\msedge.exe", "class": "Chrome_WidgetWin_1", "visible": True, "iconic": False, "enabled": False, "owner": 0},
        500: {"pid": 50, "exe": r"C:\Outlook\outlook.exe", "class": "rctrl_renwnd32", "visible": True, "iconic": False, "enabled": False, "owner": 0},
        501: {"pid": 50, "exe": r"C:\Outlook\outlook.exe", "class": "#32770", "visible": True, "iconic": False, "enabled": True, "owner": 500},
        502: {"pid": 10, "exe": r"C:\Edge\msedge.exe", "class": "#32770", "visible": True, "iconic": False, "enabled": True, "owner": 101},
        503: {"pid": 60, "exe": r"C:\Windows\System32\pickerhost.exe", "class": "#32770", "visible": True, "iconic": False, "enabled": True, "owner": 100},
        600: {"pid": 21, "exe": r"C:\Windows\System32\CredentialUIBroker.exe", "class": "HiddenOwner", "visible": False, "iconic": False, "enabled": True, "owner": 0},
        601: {"pid": 21, "exe": r"C:\Windows\System32\CredentialUIBroker.exe", "class": "Credential Dialog Xaml Host", "visible": True, "iconic": False, "enabled": True, "owner": 600},
    }
    driver._window_process_id = lambda h: windows[h]["pid"] if h in windows else None  # type: ignore[method-assign]
    driver._process_executable_path = lambda pid: next((w["exe"] for w in windows.values() if w["pid"] == pid), None)  # type: ignore[method-assign]
    driver._window_class_name = lambda h: windows[h]["class"]  # type: ignore[method-assign]
    driver._is_win32_window_visible = lambda h: bool(windows[h]["visible"])  # type: ignore[method-assign]
    driver._is_window_iconic = lambda h: bool(windows[h]["iconic"])  # type: ignore[method-assign]
    driver._is_window_cloaked = lambda _h: False  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda h: bool(windows[h]["enabled"])  # type: ignore[method-assign]
    driver._window_owner_handle = lambda h: int(windows[h]["owner"])  # type: ignore[method-assign]

    # Foreign app's #32770 owned by Outlook (500) is rejected.
    assert driver._is_external_popup(501, 100, 10) is False
    # Sibling Edge window's #32770 owned by 101 (not 100) is rejected.
    assert driver._is_external_popup(502, 100, 10) is False
    # Out-of-process #32770 owned by bound hwnd (100) is accepted.
    assert driver._is_external_popup(503, 100, 10) is True
    # Broker popup owned by non-visible internal helper window (600) of same broker PID is accepted.
    assert driver._is_external_popup(601, 100, 10) is True
    # Minimized bound target window never claims external popups.
    windows[100]["iconic"] = True
    assert driver._is_external_popup(601, 100, 10) is False
    windows[100]["iconic"] = False

    # Transient owner disappearance along a target-executable chain returns False cleanly.
    driver._is_same_process_owned_chain = lambda *_a: (_ for _ in ()).throw(_pywinauto._PopupWindowDisappearedError("gone"))  # type: ignore[method-assign]
    assert driver._is_external_popup(502, 100, 10) is False


def test_composite_popups_z_order_left_expansion_and_offscreen_budget_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    # Z-order check via EnumWindows: 201 is ABOVE 100 (hwnd), 202 is BELOW 100 (behind hwnd).
    z_order = [201, 100, 202]

    def _fake_enum_windows(callback, lparam):
        for handle in z_order:
            if not callback(handle, lparam):
                break
        return 1

    fake_user32 = SimpleNamespace(
        EnumWindows=_fake_enum_windows,
        IsWindowVisible=lambda _h: 1,
    )
    fake_wintypes = SimpleNamespace(BOOL=int, HWND=int, LPARAM=int)
    monkeypatch.setattr(_pywinauto, "os", SimpleNamespace(name="nt"))
    monkeypatch.setitem(sys.modules, "ctypes.wintypes", fake_wintypes)
    monkeypatch.setattr(ctypes, "wintypes", fake_wintypes, raising=False)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=fake_user32), raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *_a: lambda fn: fn, raising=False)

    driver._window_handle_exists = lambda _h: True  # type: ignore[method-assign]
    driver._is_window_iconic = lambda _h: False  # type: ignore[method-assign]
    driver._is_window_cloaked = lambda _h: False  # type: ignore[method-assign]
    driver._is_owned_popup = lambda c, _h, _p, **_kw: c in {201, 202}  # type: ignore[method-assign]
    driver._win32_window_rect = lambda h: (200, 200, 350, 350) if h == 201 else (220, 220, 360, 360)  # type: ignore[method-assign]

    enumerated = driver._enumerate_visible_owned_popups(100, 10, base_rect=None)
    assert enumerated == [(201, (200, 200, 350, 350))]

    # Left-extending popup (200,200)-(350,350) with base_rect (300,200)-(500,400) expands origin to (200,200),
    # while off-screen (-10000,-10000) and budget-exceeding popups are skipped cleanly.
    driver._virtual_screen_rect = lambda: (0, 0, 3840, 2160)  # type: ignore[method-assign]
    driver._enumerate_visible_owned_popups = lambda _h, _p, _r: [  # type: ignore[method-assign]
        (201, (200, 200, 350, 350)),
        (203, (-10000, -10000, -9800, -9800)),
        (204, (0, 0, 20000, 400)),
    ]
    driver._window_process_id = lambda _h: 20  # type: ignore[method-assign]
    driver._is_owned_popup = lambda c, _h, _p, **_kw: c in {201, 203, 204}  # type: ignore[method-assign]
    driver._capture_window_via_print_window = lambda h: Image.new("RGB", (150, 150) if h == 201 else (200, 200), color=(255, 0, 0))  # type: ignore[method-assign]

    base_img = Image.new("RGB", (200, 200), color=(0, 0, 255))
    composited = driver._composite_owned_popups(base_img, 100, 10, (300, 200, 500, 400), expand_canvas=True)
    # Union of (300,200,500,400) and (200,200,350,350) => (200,200,500,400) = 300x200!
    assert composited.size == (300, 200)
    assert composited.getpixel((10, 10)) == (255, 0, 0)  # popup at left (200,200)
    assert composited.getpixel((250, 10)) == (0, 0, 255)  # base window shifted right by +100px
    composited.close()


def test_initial_zero_bounds_settle_and_assert_elements_order_popup_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = PywinautoWindowsDriver(app_path=r"C:\Edge\msedge.exe")
    now = {"t": 0.0}
    monkeypatch.setattr(_pywinauto, "time", SimpleNamespace(monotonic=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s)))
    driver._win32_window_rect = lambda _h: (0, 0, 800, 600)  # type: ignore[method-assign]
    driver._require_window = SimpleNamespace  # type: ignore[method-assign]
    driver._point_in_authorized_popup = lambda _x, _y, _h: False  # type: ignore[method-assign]

    # Native XAML control enters UIA tree at 0x0 on frame 1, then settles to (100, 200, 300, 260).
    frames = iter(
        [
            SimpleNamespace(left=0, top=0, right=0, bottom=0),
            SimpleNamespace(left=100, top=200, right=300, bottom=260),
            SimpleNamespace(left=100, top=200, right=300, bottom=260),
        ]
    )
    zero_first_ctrl = SimpleNamespace(element_info=SimpleNamespace(element=object()), rectangle=lambda: next(frames))
    driver._control_from_kwargs = lambda _loc: zero_first_ctrl  # type: ignore[method-assign]

    point, _retried, bounds = driver._resolve_locator_point_with_bounds(
        {"title": "Password"},
        anchor=WindowsAnchor(x=0.5, y=0.5),
        hwnd=100,
        validate_center=True,
    )
    assert bounds == (100, 200, 300, 260)
    assert point == (200, 230)

    # _assert_elements_order prioritizes foreground popup over disabled background main window.
    class _Item:
        def __init__(self, title: str, x: int) -> None:
            self._title = title
            self._x = x
            self.element_info = SimpleNamespace(control_type="Button", automation_id="", class_name="", runtime_id=(x,))

        def window_text(self) -> str:
            return self._title

        def is_visible(self) -> bool:
            return True

        def rectangle(self):
            return SimpleNamespace(left=self._x, top=10, right=self._x + 40, bottom=40)

    class _Win:
        def __init__(self, items: list[_Item]) -> None:
            self._items = items
            self.element_info = SimpleNamespace(control_type="Window", automation_id="", class_name="")

        def descendants(self, **_kw):
            return list(self._items)

    # Background disabled main window has reversed order (Back at x=300, Next at x=100);
    # foreground popup has expected order (Back at x=50, Next at x=150).
    main_win = _Win([_Item("Back", 300), _Item("Next", 100)])
    popup_win = _Win([_Item("Back", 50), _Item("Next", 150)])
    driver._require_window = lambda: main_win  # type: ignore[method-assign]
    driver._real_window_handle = lambda w: 100 if w is main_win else None  # type: ignore[method-assign]
    driver._is_win32_window_enabled = lambda _h: False  # type: ignore[method-assign]
    driver._active_auxiliary_windows = lambda _w: [popup_win]  # type: ignore[method-assign]

    order_res = driver._assert_elements_order(
        WindowsAssertElementsOrderParams(
            direction="horizontal",
            elements=[
                {"locator": WindowsLocator(title="Back", control_type="Button")},
                {"locator": WindowsLocator(title="Next", control_type="Button")},
            ],
        )
    )
    assert order_res["status"] == "passed"
    assert order_res["output"]["actual_order"] == [0, 1]


def test_should_prioritize_auxiliary_popups_skips_win32_handle_lookup_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_pywinauto, "os", SimpleNamespace(name="posix"))
    monkeypatch.setitem(sys.modules, "pywinauto.findwindows", None)
    driver = PywinautoWindowsDriver(window_title_re=".*Edge")
    fake_window = SimpleNamespace(handle=7001)
    assert driver._should_prioritize_auxiliary_popups(fake_window) is False
