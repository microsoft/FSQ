# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import plistlib
from types import SimpleNamespace

import pytest

from fsq_agent.agent_engine import ModelResult
from fsq_agent.ai_services import QuickTestIntent, QuickTestIntentAnalyzer
from fsq_agent.application import ApplicationError, QuickTestContextRequest, QuickTestPrepareRequest, get_quick_test_context, prepare_quick_test
from fsq_agent.config import save_openai_provider
from fsq_agent.environments import AndroidDeviceDiscovery, PlatformRuntimeService
from fsq_agent.models import (
    AndroidDevice,
    AndroidDeviceDiscoveryResult,
    ApplicationCandidate,
    ApplicationInventoryResult,
    ApplicationLookupResult,
    IOSDevice,
    IOSDeviceDiscoveryResult,
    PlatformPrerequisiteCheck,
    PlatformRuntimeCheck,
)

_DEFAULT_ANDROID_CANDIDATE = ApplicationCandidate(
    candidate_id="c001",
    identity="com.calc",
    label="Calculator",
    app_id="com.calc",
    source="android_package",
)


@pytest.fixture
def ready(monkeypatch, tmp_path):
    root = tmp_path / "user"
    save_openai_provider(model="gpt-4.1", api_key="sk-fsq-unit-test-not-a-real-key", user_config_root=root)
    monkeypatch.setattr(PlatformRuntimeService, "check", lambda self, platform: PlatformRuntimeCheck(platform=platform, status="ready", ready=True, message="Ready."))

    def prerequisites(self, settings, **kwargs):
        if settings.harness.platform == "android":
            serial = settings.harness.android.serial
            discovery = AndroidDeviceDiscovery().discover()
            online = any(device.serial == serial and device.state == "device" for device in discovery.devices)
            return (PlatformPrerequisiteCheck(identifier="device_selection", status="ready" if online else "unavailable", message="Device selection fixture."),)
        return ()

    monkeypatch.setattr(PlatformRuntimeService, "check_prerequisites", prerequisites)
    monkeypatch.setattr(PlatformRuntimeService, "check_target_availability", lambda *args: (True, "Ready.", ""))
    monkeypatch.setattr(AndroidDeviceDiscovery, "discover", lambda self: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="serial-1", state="device")]))
    monkeypatch.setattr("fsq_agent.application.doctor.check_provider_readiness", lambda settings: SimpleNamespace(ready=True, message="Ready.", action=""))
    intent = QuickTestIntent(True, "sufficient", target_name="Calculator", candidate_id="c001")
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=lambda **kwargs: intent))
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(
            status="complete",
            candidates=(_DEFAULT_ANDROID_CANDIDATE,),
            from_cache=False,
            fingerprint="fp-calc-1",
        ),
    )
    monkeypatch.setattr(
        PlatformRuntimeService,
        "lookup_application",
        lambda self, **kwargs: ApplicationLookupResult(status="complete", candidates=(_DEFAULT_ANDROID_CANDIDATE,)),
    )
    return root


def request(root, **updates):
    params = {"platform": "android", "target_id": "serial-1", "goal": "Calculator: 1+1=2", "user_config_root": root}
    params.update(updates)
    return QuickTestPrepareRequest(**params)


@pytest.fixture
def ios_ready(ready, monkeypatch):
    devices = [
        IOSDevice(udid="sim-1", name="iPhone Simulator", kind="simulator", state="booted"),
        IOSDevice(udid="sim-off", name="Inactive Simulator", kind="simulator", state="shutdown"),
        IOSDevice(udid="phone-1", name="iPhone", kind="device", state="connected"),
    ]
    monkeypatch.setattr("fsq_agent.application._quick_test.IOSDeviceDiscovery.discover", lambda self: IOSDeviceDiscoveryResult(devices=devices))

    def prerequisites(self, settings, **kwargs):
        ios = settings.harness.ios
        selection = PlatformPrerequisiteCheck(identifier="device_selection", status="ready" if ios.udid in {"sim-1", "phone-1"} else "unavailable", message="Select a device.")
        if ios.udid != "phone-1":
            return (selection,)
        signed = bool(ios.xcode_org_id and ios.xcode_signing_id)
        return (selection, PlatformPrerequisiteCheck(identifier="wda_signing", status="ready" if signed else "unavailable", message="Configure WDA signing.", code="ios.wda_signing_invalid"))

    monkeypatch.setattr(PlatformRuntimeService, "check_prerequisites", prerequisites)
    return ready


def test_ios_simulator_first_prepare_does_not_create_target_files(ios_ready, monkeypatch):
    app = ApplicationCandidate(identity="com.apple.Preferences", candidate_id="settings", label="Settings", bundle_id="com.apple.Preferences")
    monkeypatch.setattr(PlatformRuntimeService, "list_applications", lambda *a, **k: ApplicationInventoryResult(status="complete", candidates=(app,)))
    intent = QuickTestIntent(True, "sufficient", candidate_id="settings")
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda *a: SimpleNamespace(analyze=lambda **k: intent))
    result = prepare_quick_test(request(ios_ready, platform="ios", target_id="sim-1", goal="Open Settings and read the header"))
    assert result.target_id == result.settings.harness.ios.udid == "sim-1"
    assert result.target.bundle_id == result.settings.harness.ios.bundle_id == "com.apple.Preferences"
    assert not (ios_ready / "quick-test").exists()
    assert result.settings.harness.ios.xcode_org_id is None


@pytest.mark.parametrize("changed", [False, True])
def test_ios_simulator_refreshes_cached_miss_once_and_preserves_saved_target(ios_ready, monkeypatch, changed):
    def candidate(bundle_id):
        return ApplicationCandidate(candidate_id=bundle_id, identity=bundle_id, label=bundle_id, bundle_id=bundle_id)

    old = candidate("com.example.old")
    new = candidate("com.example.new")
    calls = []
    decisions = []

    def list_apps(self, *, platform, target_id, force_refresh, **kwargs):
        calls.append((platform, target_id, force_refresh))
        if force_refresh and changed:
            return ApplicationInventoryResult(status="complete", candidates=(new,), fingerprint="new")
        return ApplicationInventoryResult(status="complete", candidates=(old,), fingerprint="old", from_cache=not force_refresh)

    def analyze(**kwargs):
        ids = tuple(item.bundle_id for item in kwargs["candidates"])
        decisions.append(ids)
        if ids == (old.bundle_id,):
            return QuickTestIntent(False, "application_not_found")
        return QuickTestIntent(True, "sufficient", candidate_id=new.candidate_id)

    config = ios_ready / "quick-test/.fsq/config/config.ios.yaml"
    config.parent.mkdir(parents=True)
    before = b"legacy malformed target: ["
    config.write_bytes(before)
    monkeypatch.setattr(PlatformRuntimeService, "list_applications", list_apps)
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))
    query = request(ios_ready, platform="ios", target_id="sim-1", goal="Open the new app and read the header")
    if changed:
        result = prepare_quick_test(query)
        assert result.target.bundle_id == result.settings.harness.ios.bundle_id == new.bundle_id
        assert result.target_id == result.settings.harness.ios.udid == "sim-1"
        assert decisions == [(old.bundle_id,), (new.bundle_id,)]
    else:
        with pytest.raises(ApplicationError, match="No matching application"):
            prepare_quick_test(query)
        assert decisions == [(old.bundle_id,)]
    assert calls == [("ios", "sim-1", False), ("ios", "sim-1", True)]
    assert config.read_bytes() == before


def test_ios_choice_and_signing_gate_are_read_only(ios_ready, monkeypatch):
    monkeypatch.setattr(PlatformRuntimeService, "list_applications", lambda *a, **k: pytest.fail("Signing gate reached inventory"))
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda *a: pytest.fail("Signing gate reached inference"))
    unselected = get_quick_test_context(QuickTestContextRequest(platform="ios", user_config_root=ios_ready))
    assert not unselected.can_start
    assert [(item.id, item.kind, item.state, item.selectable) for item in unselected.choices] == [
        ("sim-1", "simulator", "booted", True),
        ("sim-off", "simulator", "shutdown", False),
        ("phone-1", "device", "connected", True),
    ]
    assert get_quick_test_context(QuickTestContextRequest(platform="ios", target_id="sim-1", user_config_root=ios_ready)).can_start
    physical = get_quick_test_context(QuickTestContextRequest(platform="ios", target_id="phone-1", user_config_root=ios_ready))
    assert not physical.can_start
    assert any(item.id == "wda_signing" and "ios-signing.yaml" in item.action for item in physical.checks)
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ios_ready, platform="ios", target_id="phone-1"))
    assert error.value.code.value == "quick_test.prerequisites"
    assert "ios-signing.yaml" in error.value.action
    assert not (ios_ready / "quick-test").exists()


def test_ios_physical_unsupported_inventory_binds_only_explicit_app_with_local_signing(ios_ready, monkeypatch):
    config = ios_ready / "ios-signing.yaml"
    before = b"xcode_org_id: TEAM123456\nxcode_signing_id: Unit Signing\nupdated_wda_bundle_id: com.example.wda\n"
    config.write_bytes(before)
    monkeypatch.setattr(PlatformRuntimeService, "list_applications", lambda *a, **k: ApplicationInventoryResult(status="unsupported", code="unsupported"))
    candidate = ApplicationCandidate(identity="com.example.actual", label="com.example.actual", bundle_id="com.example.actual")
    monkeypatch.setattr(PlatformRuntimeService, "lookup_application", lambda *a, **k: ApplicationLookupResult(status="complete", candidates=(candidate,)))
    decisions = []

    def analyze(**kwargs):
        decisions.append(kwargs)
        if "com.example.actual" not in kwargs["goal"]:
            return QuickTestIntent(False, "application_not_found")
        return QuickTestIntent(True, "sufficient", explicit_reference="com.example.actual")

    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))
    with pytest.raises(ApplicationError) as missing:
        prepare_quick_test(request(ios_ready, platform="ios", target_id="phone-1", goal="Open Notes and read the header"))
    assert missing.value.details["reason"] == "ios_physical_inventory_unsupported"
    assert "bundle ID" in missing.value.action
    assert len(decisions) == 1
    assert not decisions.pop()["candidates"]
    with pytest.raises(ApplicationError) as private:
        prepare_quick_test(request(ios_ready, platform="ios", target_id="phone-1", goal="Open com.example.actual with TEAM123456"))
    assert private.value.details["reason"] == "ios_signing_in_goal"
    assert not decisions
    result = prepare_quick_test(request(ios_ready, platform="ios", target_id="phone-1", goal="Open com.example.actual and read the header"))
    assert len(decisions) == 1
    assert not decisions[0]["candidates"]
    assert result.installation_unverified
    assert result.target.bundle_id == result.settings.harness.ios.bundle_id == "com.example.actual"
    assert result.settings.harness.ios.xcode_org_id == "TEAM123456"
    assert result.settings.harness.ios.xcode_signing_id == "Unit Signing"
    assert result.settings.harness.ios.updated_wda_bundle_id == "com.example.wda"
    assert "TEAM123456" not in result.model_dump_json()
    assert config.read_bytes() == before


@pytest.fixture
def windows_catalogue(ready, monkeypatch):
    from fsq_agent.models import WindowsApplicationConfig

    executable = ready / "msedge.exe"
    executable.write_bytes(b"filesystem fixture only")
    missing = ready / "missing.exe"
    entries = (
        WindowsApplicationConfig(
            id="edge",
            name="Microsoft Edge",
            description="Web browser",
            path_candidates=[str(missing), str(executable)],
            window_title_re=".*Microsoft Edge.*",
        ),
    )
    monkeypatch.setattr("fsq_agent.application._quick_test.load_windows_application_catalogue", lambda: entries)
    return entries, executable


def test_windows_catalogue_candidate_hides_window_title_re_from_model_and_binds_it_to_runtime(ready, monkeypatch, windows_catalogue):
    entries, executable = windows_catalogue
    candidate = ApplicationCandidate(
        candidate_id="c001",
        identity=str(executable),
        label="Microsoft Edge",
        aliases=("edge",),
        app_path=executable,
        window_title_re=entries[0].window_title_re,
        source="windows_catalogue",
    )
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=(candidate,), fingerprint="fp-win-1"),
    )
    requests = []
    payload = json.dumps(
        {
            "sufficient": True,
            "reason": "sufficient",
            "target_name": "Microsoft Edge",
            "candidate_id": "c001",
            "explicit_reference": None,
            "base_url": None,
            "candidate_ids": [],
            "explanation": None,
        }
    )

    class Session:
        def complete_sync(self, req):
            requests.append(req)
            return ModelResult(text=payload, parsed_output=req.output.parse(payload))

        def close_sync(self):
            pass

    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: QuickTestIntentAnalyzer(Session()))
    monkeypatch.setattr("fsq_agent.core.HarnessFactory.create_harness", lambda *args, **kwargs: pytest.fail("No GUI/Driver construction"))

    result = prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="打开edge\uff0c访问www.google.com", user_config_root=ready))
    assert len(requests) == 1
    assert "window_title_re" not in requests[0].input
    assert "launch_args" not in requests[0].input
    assert result.target.app_path == executable
    assert result.target.window_title_re == entries[0].window_title_re
    assert result.application == "Microsoft Edge"
    assert result.settings.harness.windows.app_path == executable
    assert result.settings.harness.windows.window_title_re == entries[0].window_title_re
    assert not (ready / "quick-test").exists()


def test_windows_unknown_model_candidate_id_is_inference_failure(ready, monkeypatch, windows_catalogue):
    _, executable = windows_catalogue
    candidate = ApplicationCandidate(
        candidate_id="c001",
        identity=str(executable),
        label="Microsoft Edge",
        app_path=executable,
        source="windows_catalogue",
    )
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=(candidate,), fingerprint="fp-win-1"),
    )

    class Session:
        def complete_sync(self, req):
            payload = json.dumps(
                {
                    "sufficient": True,
                    "reason": "sufficient",
                    "target_name": "edge",
                    "candidate_id": "c999",
                    "explicit_reference": None,
                    "base_url": None,
                    "candidate_ids": [],
                    "explanation": None,
                }
            )
            return ModelResult(text=payload, parsed_output=req.output.parse(payload))

        def close_sync(self):
            pass

    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: QuickTestIntentAnalyzer(Session()))
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(QuickTestPrepareRequest(platform="windows", goal="打开edge\uff0c访问www.google.com", user_config_root=ready))
    assert error.value.code.value == "quick_test.inference_failed"
    assert not (ready / "quick-test").exists()


def test_cache_miss_refreshes_inventory_once_and_reinvokes_only_when_changed(ready, monkeypatch):
    cached_candidate = ApplicationCandidate(candidate_id="c001", identity="com.calc", label="Calculator", app_id="com.calc", source="android_package")
    fresh_candidate = ApplicationCandidate(candidate_id="c002", identity="com.tencent.mm", label="WeChat", app_id="com.tencent.mm", source="android_package")
    inventory_calls = []

    def list_apps(self, **kwargs):
        inventory_calls.append(kwargs["force_refresh"])
        if not kwargs["force_refresh"]:
            return ApplicationInventoryResult(status="complete", candidates=(cached_candidate,), from_cache=True, fingerprint="fp-old")
        return ApplicationInventoryResult(status="complete", candidates=(cached_candidate, fresh_candidate), from_cache=False, fingerprint="fp-new")

    analyze_calls = []

    def analyze(**kwargs):
        analyze_calls.append(tuple(item.candidate_id for item in kwargs["candidates"]))
        if len(analyze_calls) == 1:
            return QuickTestIntent(False, "application_not_found", target_name="WeChat", explanation="Not in cached inventory.")
        return QuickTestIntent(True, "sufficient", target_name="WeChat", candidate_id="c002")

    monkeypatch.setattr(PlatformRuntimeService, "list_applications", list_apps)
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))

    result = prepare_quick_test(request(ready, goal="打开微信发消息"))
    assert inventory_calls == [False, True]
    assert analyze_calls == [("c001",), ("c001", "c002")]
    assert result.target.app_id == "com.tencent.mm"
    assert result.application == "WeChat"


def test_cache_miss_skips_second_model_call_when_refreshed_inventory_is_unchanged(ready, monkeypatch):
    cached_candidate = ApplicationCandidate(candidate_id="c001", identity="com.calc", label="Calculator", app_id="com.calc", source="android_package")
    inventory_calls = []

    def list_apps(self, **kwargs):
        inventory_calls.append(kwargs["force_refresh"])
        return ApplicationInventoryResult(
            status="complete",
            candidates=(cached_candidate,),
            from_cache=not kwargs["force_refresh"],
            fingerprint="fp-same",
        )

    analyze_calls = []

    def analyze(**kwargs):
        analyze_calls.append(kwargs)
        return QuickTestIntent(False, "application_not_found", target_name="WeChat", explanation="WeChat is not installed.")

    monkeypatch.setattr(PlatformRuntimeService, "list_applications", list_apps)
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))

    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ready, goal="打开微信发消息"))
    assert error.value.code.value == "quick_test.application_not_found"
    assert error.value.details == {"target_name": "WeChat", "reason": "WeChat is not installed."}
    assert inventory_calls == [False, True]
    assert len(analyze_calls) == 1
    assert not (ready / "quick-test").exists()


def test_application_ambiguous_carries_structured_candidate_diagnostics(ready, monkeypatch):
    first = ApplicationCandidate(candidate_id="c001", identity="com.tencent.mm", label="WeChat", app_id="com.tencent.mm", source="android_package")
    second = ApplicationCandidate(candidate_id="c002", identity="com.tencent.wework", label="WeCom", app_id="com.tencent.wework", source="android_package")
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=(first, second), from_cache=False, fingerprint="fp-2"),
    )
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(
            analyze=lambda **kwargs: QuickTestIntent(
                False,
                "ambiguous_application",
                target_name="微信",
                candidate_ids=("c001", "c002"),
                explanation="Both WeChat and WeCom are installed.",
            )
        ),
    )
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ready, goal="打开微信发消息"))
    assert error.value.code.value == "quick_test.application_ambiguous"
    assert error.value.details["target_name"] == "微信"
    assert error.value.details["reason"] == "Both WeChat and WeCom are installed."
    assert [item["candidate_id"] for item in error.value.details["candidates"]] == ["c001", "c002"]
    assert not (ready / "quick-test").exists()


def test_explicit_reference_fallback_resolves_via_lookup_application(ready, monkeypatch):
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=(), from_cache=False, fingerprint="fp-empty"),
    )
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(True, "sufficient", target_name="CustomCalc", explicit_reference="com.custom.calc")),
    )
    seen = []

    def lookup(self, **kwargs):
        seen.append(kwargs)
        return ApplicationLookupResult(
            status="complete",
            candidates=(ApplicationCandidate(identity="com.custom.calc", label="CustomCalc", app_id="com.custom.calc"),),
        )

    monkeypatch.setattr(PlatformRuntimeService, "lookup_application", lookup)
    result = prepare_quick_test(request(ready, goal="Open com.custom.calc and verify 1+1=2"))
    assert seen[0]["explicit_reference"] == "com.custom.calc"
    assert result.target.app_id == "com.custom.calc"


def test_context_needs_no_workspace_and_app_checks_do_not_deadlock(ready):
    result = get_quick_test_context(QuickTestContextRequest(platform="android", target_id="serial-1", user_config_root=ready))
    assert result.can_start
    assert any(check.id == "application" and check.status == "pending" for check in result.checks)
    assert not (ready / "quick-test").exists()


def test_context_requires_explicit_device_selection(ready):
    result = get_quick_test_context(QuickTestContextRequest(platform="android", user_config_root=ready))
    assert not result.can_start
    assert [item.id for item in result.choices] == ["serial-1"]


def test_two_preparations_keep_distinct_targets_without_creating_shared_files(ready, monkeypatch):
    legacy = ready / "quick-test/.fsq/config/config.android.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"not a readable platform document")
    first = prepare_quick_test(request(ready, app="com.fixture.first"))
    second = prepare_quick_test(request(ready, app="com.fixture.second"))
    assert first.settings.harness.android.app_id == "com.fixture.first"
    assert second.settings.harness.android.app_id == "com.fixture.second"
    assert legacy.read_bytes() == b"not a readable platform document"
    assert not (ready / "quick-test/.fsq/runs").exists()
    assert set(first.model_dump()).isdisjoint({"workspace_name", "root_path", "platform_revision", "settings"})


@pytest.mark.parametrize("reason", ["insufficient", "missing_application", "application_not_found", "ambiguous_application"])
def test_insufficient_never_uses_old_target(ready, monkeypatch, reason):
    prepare_quick_test(request(ready))
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(False, reason)),
    )
    with pytest.raises(ApplicationError):
        prepare_quick_test(request(ready))
    assert not (ready / "quick-test").exists()


def test_cancel_after_inference_prevents_persistence(ready, monkeypatch):
    cancelled = False

    def analyze(**kwargs):
        nonlocal cancelled
        cancelled = True
        return QuickTestIntent(True, "sufficient", target_name="Calculator", candidate_id="c001")

    def check():
        if cancelled:
            raise InterruptedError

    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))
    with pytest.raises(InterruptedError):
        prepare_quick_test(request(ready), check_cancelled=check)
    assert not (ready / "quick-test").exists()


def test_web_multiple_navigation_addresses_with_explicit_start_are_valid(ready, monkeypatch):
    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_text("browser")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])
    goal = "Start at http://example.test then navigate to https://example.test/login and verify the login form."
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(True, "sufficient", target_name="example.test", base_url="http://example.test")),
    )
    result = prepare_quick_test(QuickTestPrepareRequest(platform="web", target_id="chrome", goal=goal, user_config_root=ready))
    assert result.application == "http://example.test"
    assert result.settings.harness.web.base_url == "http://example.test"
    assert result.target_id == "chrome"
    assert not result.requires_web_search_evidence


@pytest.mark.parametrize("subject", ["Node.js", "Acme.SDK"])
@pytest.mark.parametrize("address", [None, "https://github.com"])
def test_dotted_search_subjects_are_not_supplied_navigation_addresses(ready, monkeypatch, subject, address):
    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_text("browser")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])
    goal = f"Open {address} and search for {subject}; find its official website." if address else f"Search {subject} on GitHub and find its official website."
    seen = []

    def analyze(**kwargs):
        seen.append(kwargs["goal"])
        return QuickTestIntent(True, "sufficient" if address else "web_search", target_name=subject, base_url=address)

    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))
    result = prepare_quick_test(QuickTestPrepareRequest(platform="web", target_id="chrome", goal=goal, user_config_root=ready))
    assert seen == [goal]
    assert result.application == (address or subject)
    assert result.settings.harness.web.base_url == address
    assert result.requires_web_search_evidence is (address is None)


@pytest.mark.parametrize("goal", ["搜索 FSQ github\uff0c并且帮我找到FSQ 的官网地址", "Goal: search FSQ on GitHub and find its official site"])
def test_web_search_clears_initial_and_frozen_url_and_keeps_subject(ready, monkeypatch, goal):
    from fsq_agent.config import load_platform_settings

    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_text("browser")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])
    analyzed = []
    initial = []

    def load(*args, **kwargs):
        settings = load_platform_settings(*args, **kwargs)
        settings.harness.web.base_url = "https://prior-preset.test"
        initial.append(settings)
        return settings

    def analyze(**kwargs):
        analyzed.append(kwargs["goal"])
        return QuickTestIntent(True, "web_search", target_name="FSQ", base_url=None)

    monkeypatch.setattr("fsq_agent.application._quick_test.load_platform_settings", load)
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: SimpleNamespace(analyze=analyze))
    result = prepare_quick_test(QuickTestPrepareRequest(platform="web", target_id="chrome", goal=goal, user_config_root=ready))
    assert analyzed == [goal]
    assert result.requires_web_search_evidence
    assert result.application == "FSQ"
    assert result.settings.harness.web.base_url is None
    assert initial[0].harness.web.base_url is None
    assert result.settings.harness.web.browser_executable_path == browser
    assert not (ready / "quick-test").exists()


@pytest.mark.parametrize(
    "bad_url",
    ["https://user:pass@example.test", "javascript:alert(1)", "file:///tmp/test", "ftp://example.test", "https://example.test:0"],
)
def test_invalid_model_extracted_web_url_is_rejected_safely(ready, monkeypatch, bad_url):
    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_text("browser")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(True, "sufficient", target_name="site", base_url=bad_url)),
    )
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(QuickTestPrepareRequest(platform="web", target_id="chrome", goal=f"Open {bad_url} and verify", user_config_root=ready))
    assert error.value.code.value == "quick_test.invalid_web_address"
    assert "user:pass" not in str(error.value.to_record())
    assert not (ready / "quick-test").exists()


def test_search_whole_prepare_execution_handoff_and_terminal_evidence_result(ready, monkeypatch):
    import time

    from fsq_agent.adapters.control_plane import ControlPlaneServer, ControlPlaneServerOptions
    from fsq_agent.execution import DynamicExecutionService
    from fsq_agent.models import DynamicAgentOutcome, VerificationResult

    goal = "搜索 FSQ github\uff0c并且帮我找到FSQ 的官网地址"
    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_text("browser")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(True, "web_search", target_name="FSQ", base_url=None)),
    )
    seen = []
    execute = DynamicExecutionService.execute

    async def checked_execute(self, req):
        seen.append(req)
        return await execute(self, req)

    class Agent:
        async def run_in_context(self, task, context, **kwargs):
            assert task.description == task.planning_reference_text == goal
            return DynamicAgentOutcome(task=task, steps=[], verification=VerificationResult(status="success", summary="Unsupported model claim"))

    async def run(task, context, event_sink=None, **kwargs):
        return await Agent().run_in_context(task, context, **kwargs)

    monkeypatch.setattr(DynamicExecutionService, "execute", checked_execute)
    monkeypatch.setattr("fsq_agent.adapters.control_plane._execution.FsqAgent.from_settings", lambda *args: SimpleNamespace(run_in_context=run))
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=ready))
    status, accepted = server.handle_post("/api/control-plane/quick-test/runs", {"platform": "web", "targetId": "chrome", "goal": goal})
    assert status == 202
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = server.state.snapshot(accepted["requestId"])
        if snapshot["terminal"]:
            break
        time.sleep(0.01)
    assert snapshot["terminal"]
    assert snapshot["status"] == snapshot["result"]["status"] == "inconclusive"
    assert snapshot["application"] == "FSQ"
    assert snapshot["reportAvailable"]
    assert "Unsupported model claim" not in snapshot["summary"]
    assert len(seen) == 1
    assert seen[0].requires_web_search_evidence
    assert seen[0].settings.harness.web.base_url is None


def test_missing_provider_prevents_inference_and_preserves_runtime_checks(monkeypatch, ready):
    monkeypatch.setattr("fsq_agent.application.doctor.check_provider_readiness", lambda settings: SimpleNamespace(ready=False, message="Provider unavailable.", action="Configure Provider."))
    monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda settings: pytest.fail("Inference before Provider readiness"))
    context = get_quick_test_context(QuickTestContextRequest(platform="android", target_id="serial-1", user_config_root=ready))
    assert not context.can_start
    assert next(check for check in context.checks if check.id == "runtime").status == "ready"
    with pytest.raises(ApplicationError):
        prepare_quick_test(request(ready))


def test_targetless_context_ignores_removed_macos_appium_endpoint_env(ready, monkeypatch):
    observed = []
    monkeypatch.setenv("FSQ_MACOS_APPIUM_SERVER_URL", "http://127.0.0.1:4799")
    monkeypatch.setattr(PlatformRuntimeService, "check_prerequisites", lambda self, settings, **kwargs: observed.append(settings.harness.macos.backend) or ())
    context = get_quick_test_context(QuickTestContextRequest(platform="macos", user_config_root=ready))
    assert context.can_start
    assert observed == ["appium_connect_agent"]


def test_context_probe_errors_preserve_independent_provider_facts(ready, monkeypatch):
    def fail(*args):
        raise OSError("private host details")

    monkeypatch.setattr(PlatformRuntimeService, "check", fail)
    context = get_quick_test_context(QuickTestContextRequest(platform="android", target_id="serial-1", user_config_root=ready))
    assert not context.can_start
    assert next(check for check in context.checks if check.id == "provider").status == "ready"
    assert next(check for check in context.checks if check.id == "runtime").status == "error"
    assert "private host details" not in context.model_dump_json()


@pytest.mark.parametrize(("stage", "code"), [("inference", "inference_failed"), ("discovery", "discovery_failed"), ("availability", "prerequisites"), ("persistence", "persistence_failed")])
def test_preparation_stage_failures_are_safe_and_do_not_allocate_workspace(ready, monkeypatch, stage, code):
    def fail(*args, **kwargs):
        raise OSError("PRIVATE provider or host output")

    if stage == "inference":
        monkeypatch.setattr("fsq_agent.application._quick_test.build_quick_test_intent_analyzer", fail)
    elif stage == "discovery":
        monkeypatch.setattr(PlatformRuntimeService, "list_applications", lambda *args, **kwargs: ApplicationInventoryResult(status="failed", code="discovery_failed"))
    elif stage == "availability":
        monkeypatch.setattr(PlatformRuntimeService, "check_target_availability", lambda *args: (False, "PRIVATE", "PRIVATE"))
    else:
        monkeypatch.setattr("fsq_agent.application._quick_test.resolve_run_store_root", fail)
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ready))
    assert error.value.code.value == f"quick_test.{code}"
    assert "PRIVATE" not in str(error.value.to_record())
    assert not (ready / "quick-test").exists()


def test_symlinked_dedicated_root_is_rejected_without_touching_destination(ready, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (ready / "quick-test").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ready))
    assert error.value.code.value == "quick_test.persistence_failed"
    assert not list(outside.iterdir())


@pytest.mark.parametrize("platform", ["windows", "macos"])
def test_desktop_prepare_freezes_new_targets_without_updating_saved_defaults(ready, monkeypatch, platform):
    from fsq_agent.models import MacOSTarget, WindowsTarget

    monkeypatch.setattr("fsq_agent.execution.allocate_run", lambda *args, **kwargs: pytest.fail("Preparation must not allocate a Run"))
    monkeypatch.setattr("fsq_agent.core.HarnessFactory.create_harness", lambda *args, **kwargs: pytest.fail("Preparation must not create a Driver"))
    paths = []
    for index in range(2):
        path = ready / (f"Application{index}.exe" if platform == "windows" else f"Application{index}.app")
        if platform == "windows":
            path.write_bytes(b"not a real executable; filesystem fixture")
        else:
            metadata = path / "Contents/Info.plist"
            metadata.parent.mkdir(parents=True)
            metadata.write_bytes(plistlib.dumps({"CFBundleIdentifier": f"com.fixture.app{index}", "CFBundleName": "Calculator"}))
        paths.append(path)
    candidates = tuple(
        ApplicationCandidate(
            candidate_id=f"c00{index + 1}",
            identity=str(paths[index]),
            label="Calculator",
            app_path=paths[index],
            bundle_id=f"com.fixture.app{index}" if platform == "macos" else None,
            source="windows_app_paths" if platform == "windows" else "macos_bundle",
        )
        for index in range(2)
    )
    selected = [0]
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=candidates, fingerprint="fp-desk"),
    )
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(analyze=lambda **kwargs: QuickTestIntent(True, "sufficient", target_name="Calculator", candidate_id=f"c00{selected[0] + 1}")),
    )

    req = QuickTestPrepareRequest(platform=platform, goal="Calculator: verify 1+1=2", user_config_root=ready)
    first = prepare_quick_test(req)
    assert isinstance(first.target, WindowsTarget if platform == "windows" else MacOSTarget)
    selected[0] = 1
    second = prepare_quick_test(req)
    assert getattr(first.settings.harness, platform).app_path == paths[0]
    assert getattr(second.settings.harness, platform).app_path == paths[1]
    assert first.settings.runtime_secrets.private_values() == {}
    assert second.settings.runtime_secrets.private_values() == {}
    if platform == "macos":
        assert first.settings.harness.macos.bundle_id == "com.fixture.app0"
        assert second.settings.harness.macos.bundle_id == "com.fixture.app1"
    selected[0] = 0
    monkeypatch.setattr(PlatformRuntimeService, "check_target_availability", lambda *args: (False, "Unavailable fixture target.", "Repair target."))
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(req)
    assert error.value.code.value == "quick_test.prerequisites"
    assert not (ready / "quick-test").exists()


def test_control_plane_failure_propagates_structured_diagnostic_details(ready, monkeypatch):
    import time

    from fsq_agent.adapters.control_plane import ControlPlaneServer, ControlPlaneServerOptions

    first = ApplicationCandidate(candidate_id="c001", identity="com.tencent.mm", label="WeChat", app_id="com.tencent.mm", source="android_package")
    second = ApplicationCandidate(candidate_id="c002", identity="com.tencent.wework", label="WeCom", app_id="com.tencent.wework", source="android_package")
    monkeypatch.setattr(
        PlatformRuntimeService,
        "list_applications",
        lambda self, **kwargs: ApplicationInventoryResult(status="complete", candidates=(first, second), from_cache=False, fingerprint="fp-cp"),
    )
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(
            analyze=lambda **kwargs: QuickTestIntent(
                False,
                "ambiguous_application",
                target_name="微信",
                candidate_ids=("c001", "c002"),
                explanation="Multiple matching apps found.",
            )
        ),
    )
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=ready))
    status, accepted = server.handle_post("/api/control-plane/quick-test/runs", {"platform": "android", "targetId": "serial-1", "goal": "打开微信发消息"})
    assert status == 202
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = server.state.snapshot(accepted["requestId"])
        if snapshot["terminal"]:
            break
        time.sleep(0.01)
    assert snapshot["terminal"]
    assert snapshot["error"]["code"] == "quick_test.application_ambiguous"
    assert snapshot["error"]["details"]["target_name"] == "微信"
    assert snapshot["error"]["details"]["reason"] == "Multiple matching apps found."
    assert [item["candidate_id"] for item in snapshot["error"]["details"]["candidates"]] == ["c001", "c002"]


def test_cli_human_and_json_output_include_structured_quick_test_diagnostics(ready, monkeypatch):
    from click.testing import CliRunner

    from fsq_agent.adapters.cli import main

    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: SimpleNamespace(
            analyze=lambda **kwargs: QuickTestIntent(
                False,
                "application_not_found",
                target_name="WeChat",
                explanation="WeChat is not installed on this device.",
            )
        ),
    )
    runner = CliRunner()
    human = runner.invoke(
        main,
        ["quick-test", "run", "--platform", "android", "--target-id", "serial-1", "--goal", "打开微信发消息"],
        env={"FSQ_USER_CONFIG_ROOT": str(ready)},
    )
    assert human.exit_code != 0
    assert "WeChat" in human.output
    assert "WeChat is not installed on this device." in human.output

    as_json = runner.invoke(
        main,
        ["--output", "json", "quick-test", "run", "--platform", "android", "--target-id", "serial-1", "--goal", "打开微信发消息"],
        env={"FSQ_USER_CONFIG_ROOT": str(ready)},
    )
    assert as_json.exit_code != 0
    record = json.loads(as_json.output)
    assert record["error"]["code"] == "quick_test.application_not_found"
    assert record["error"]["details"]["target_name"] == "WeChat"
    assert record["error"]["details"]["reason"] == "WeChat is not installed on this device."


def test_real_analyzer_invalid_extracted_web_url_raises_invalid_web_address(ready, monkeypatch):
    from fsq_agent.ai_services import QuickTestIntentAnalyzer

    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_bytes(b"fixture")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])

    class FakeSession:
        def complete_sync(self, req):
            raw = '{"sufficient": true, "reason": "sufficient", "target_name": "site", "candidate_id": null, "explicit_reference": null, "base_url": "javascript:alert(1)", "candidate_ids": [], "explanation": null}'
            return SimpleNamespace(parsed_output=req.output.parse(raw))

        def close_sync(self):
            pass

    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: QuickTestIntentAnalyzer(FakeSession()),
    )
    with pytest.raises(ApplicationError) as error:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", goal="Open javascript:alert(1) and check"))
    assert error.value.code.value == "quick_test.invalid_web_address"
    assert error.value.details["reason"] == "invalid_extracted_web_url"


def test_web_bare_domain_goal_persists_completed_https_url(ready, monkeypatch):
    from fsq_agent.ai_services import QuickTestIntentAnalyzer

    browser = ready / "Google Chrome" / "chrome"
    browser.parent.mkdir()
    browser.write_bytes(b"fixture")
    browser.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [browser] if channel == "chrome" else [])

    class FakeSession:
        def complete_sync(self, req):
            raw = '{"sufficient": true, "reason": "sufficient", "target_name": "x.com", "candidate_id": null, "explicit_reference": null, "base_url": "https://x.com", "candidate_ids": [], "explanation": null}'
            return SimpleNamespace(parsed_output=req.output.parse(raw))

        def close_sync(self):
            pass

    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer",
        lambda settings: QuickTestIntentAnalyzer(FakeSession()),
    )
    prepared = prepare_quick_test(request(ready, platform="web", target_id="chrome", goal="please open x.com and check trending posts"))
    assert prepared.application == "https://x.com"
    assert prepared.settings.harness.web.base_url == "https://x.com"
    assert not prepared.requires_web_search_evidence


def test_android_auto_selects_sole_ready_device_and_rejects_zero_or_multiple(ready, monkeypatch):
    from fsq_agent.environments import AndroidDeviceDiscovery
    from fsq_agent.models import AndroidDevice, AndroidDeviceDiscoveryResult

    # Sole ready device (with offline/unauthorized siblings ignored) auto-selects when target_id omitted
    monkeypatch.setattr(
        AndroidDeviceDiscovery,
        "discover",
        lambda self: AndroidDeviceDiscoveryResult(
            devices=(
                AndroidDevice(serial="serial-1", state="device", metadata={"model": "Pixel 9"}),
                AndroidDevice(serial="serial-off", state="offline", metadata={"model": "Offline"}),
            )
        ),
    )
    ctx = get_quick_test_context(QuickTestContextRequest(platform="android", target_id=None, user_config_root=ready))
    assert ctx.target_id is None
    assert [c.id for c in ctx.choices if c.selectable and c.status == "ready"] == ["serial-1"]
    prepared = prepare_quick_test(request(ready, platform="android", target_id=None))
    assert prepared.target_id == "serial-1"
    assert prepared.settings.harness.android.serial == "serial-1"

    # Explicit missing/offline target_id is NEVER substituted even when sole ready device exists
    with pytest.raises(ApplicationError) as explicit_missing:
        prepare_quick_test(request(ready, platform="android", target_id="serial-missing"))
    assert explicit_missing.value.code.value == "quick_test.prerequisites"

    # Multiple ready devices fail with target_ambiguous and structured candidates
    monkeypatch.setattr(
        AndroidDeviceDiscovery,
        "discover",
        lambda self: AndroidDeviceDiscoveryResult(
            devices=(
                AndroidDevice(serial="serial-1", state="device", metadata={"model": "Pixel 9"}),
                AndroidDevice(serial="serial-2", state="device", metadata={"model": "Galaxy S25"}),
            )
        ),
    )
    with pytest.raises(ApplicationError) as ambiguous:
        prepare_quick_test(request(ready, platform="android", target_id=None))
    assert ambiguous.value.code.value == "quick_test.prerequisites"
    assert ambiguous.value.details["reason"] == "target_ambiguous"
    assert [item["id"] for item in ambiguous.value.details["candidates"]] == ["serial-1", "serial-2"]

    # Zero ready devices fail with target_unavailable
    monkeypatch.setattr(
        AndroidDeviceDiscovery,
        "discover",
        lambda self: AndroidDeviceDiscoveryResult(devices=(AndroidDevice(serial="serial-off", state="offline"),)),
    )
    with pytest.raises(ApplicationError) as unavailable:
        prepare_quick_test(request(ready, platform="android", target_id=None))
    assert unavailable.value.code.value == "quick_test.prerequisites"
    assert unavailable.value.details["reason"] == "target_unavailable"


def test_ios_auto_selects_sole_booted_simulator_and_enforces_physical_signing_and_ambiguity(ios_ready, monkeypatch):
    from fsq_agent.environments import IOSDeviceDiscovery
    from fsq_agent.models import IOSDevice, IOSDeviceDiscoveryResult

    # Multiple usable devices (sim-1 + phone-1 in ios_ready fixture) fail with target_ambiguous
    with pytest.raises(ApplicationError) as ambiguous:
        prepare_quick_test(request(ios_ready, platform="ios", target_id=None))
    assert ambiguous.value.code.value == "quick_test.prerequisites"
    assert ambiguous.value.details["reason"] == "target_ambiguous"
    assert [item["id"] for item in ambiguous.value.details["candidates"]] == ["sim-1", "phone-1"]
    assert [item["kind"] for item in ambiguous.value.details["candidates"]] == ["simulator", "device"]

    # Sole booted simulator auto-selects when target_id omitted
    app = ApplicationCandidate(identity="com.apple.Preferences", candidate_id="settings", label="Settings", bundle_id="com.apple.Preferences")
    monkeypatch.setattr(PlatformRuntimeService, "list_applications", lambda *a, **k: ApplicationInventoryResult(status="complete", candidates=(app,)))
    monkeypatch.setattr(
        "fsq_agent.application._quick_test.build_quick_test_intent_analyzer", lambda *a: SimpleNamespace(analyze=lambda **k: QuickTestIntent(True, "sufficient", candidate_id="settings"))
    )
    sim_only = IOSDeviceDiscoveryResult(
        devices=(
            IOSDevice(udid="sim-1", name="iPhone 16", kind="simulator", state="booted"),
            IOSDevice(udid="sim-off", name="iPhone 15", kind="simulator", state="shutdown"),
        )
    )
    monkeypatch.setattr(IOSDeviceDiscovery, "discover", lambda self: sim_only)
    ctx = get_quick_test_context(QuickTestContextRequest(platform="ios", target_id=None, user_config_root=ios_ready))
    assert ctx.target_id is None
    assert [c.id for c in ctx.choices if c.selectable and c.status == "ready"] == ["sim-1"]
    prepared = prepare_quick_test(request(ios_ready, platform="ios", target_id=None, goal="Open Settings and check version"))
    assert prepared.target_id == "sim-1"
    assert prepared.settings.harness.ios.udid == "sim-1"

    # Sole connected physical device auto-selects BUT still enforces WDA signing gate
    phone_only = IOSDeviceDiscoveryResult(devices=(IOSDevice(udid="phone-1", name="My iPhone", kind="device", state="connected"),))
    monkeypatch.setattr(IOSDeviceDiscovery, "discover", lambda self: phone_only)
    with pytest.raises(ApplicationError) as signing_err:
        prepare_quick_test(request(ios_ready, platform="ios", target_id=None, goal="Open Settings and check version"))
    assert signing_err.value.code.value == "quick_test.prerequisites"
    assert signing_err.value.details["reason"] == "ios_wda_signing_required"
    assert "ios-signing.yaml" in signing_err.value.action

    # Explicit missing iOS UDID is NEVER substituted even when sole simulator exists
    monkeypatch.setattr(IOSDeviceDiscovery, "discover", lambda self: sim_only)
    with pytest.raises(ApplicationError) as explicit_missing:
        prepare_quick_test(request(ios_ready, platform="ios", target_id="sim-other", goal="Open Settings and check version"))
    assert explicit_missing.value.code.value == "quick_test.prerequisites"


def test_web_auto_selects_sole_ready_browser_and_rejects_zero_or_multiple(ready, monkeypatch):
    chrome = ready / "Google Chrome" / "chrome"
    chrome.parent.mkdir()
    chrome.write_bytes(b"fixture")
    chrome.chmod(0o755)
    edge = ready / "Microsoft Edge" / "msedge"
    edge.parent.mkdir()
    edge.write_bytes(b"fixture")
    edge.chmod(0o755)

    # Sole ready browser auto-selects when target_id omitted
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [chrome] if channel == "chrome" else [])
    monkeypatch.setattr(PlatformRuntimeService, "web_executable_matches_channel", lambda self, channel, path: True)
    ctx = get_quick_test_context(QuickTestContextRequest(platform="web", target_id=None, user_config_root=ready))
    assert ctx.target_id is None
    assert [c.id for c in ctx.choices if c.selectable and c.status == "ready"] == ["chrome"]
    prepared = prepare_quick_test(request(ready, platform="web", target_id=None, url="https://example.test", goal="Verify the page title"))
    assert prepared.target_id == "chrome"
    assert prepared.target.browser_channel == "chrome"

    # Explicit unavailable channel is NEVER substituted by sole available chrome
    with pytest.raises(ApplicationError) as explicit_missing:
        prepare_quick_test(request(ready, platform="web", target_id="msedge", url="https://example.test", goal="Verify the page title"))
    assert explicit_missing.value.code.value == "quick_test.prerequisites"

    # Multiple ready browsers fail with target_ambiguous listing available channel ids
    monkeypatch.setattr(
        PlatformRuntimeService,
        "discover_web_executables",
        lambda self, channel: [chrome] if channel == "chrome" else ([edge] if channel == "msedge" else []),
    )
    with pytest.raises(ApplicationError) as ambiguous:
        prepare_quick_test(request(ready, platform="web", target_id=None, url="https://example.test", goal="Verify the page title"))
    assert ambiguous.value.code.value == "quick_test.prerequisites"
    assert ambiguous.value.details["reason"] == "target_ambiguous"
    assert [item["id"] for item in ambiguous.value.details["candidates"]] == ["chrome", "msedge"]

    # Zero ready browsers fail with target_unavailable
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [])
    with pytest.raises(ApplicationError) as unavailable:
        prepare_quick_test(request(ready, platform="web", target_id=None, url="https://example.test", goal="Verify the page title"))
    assert unavailable.value.code.value == "quick_test.prerequisites"
    assert unavailable.value.details["reason"] == "target_unavailable"


def test_prepare_quick_test_auto_binds_project_knowledge_and_enforces_containment(ready, monkeypatch, tmp_path):
    from fsq_agent.application import ApplicationErrorCode

    chrome = ready / "Google Chrome" / "chrome"
    chrome.parent.mkdir()
    chrome.write_bytes(b"fixture")
    chrome.chmod(0o755)
    monkeypatch.setattr(PlatformRuntimeService, "discover_web_executables", lambda self, channel: [chrome] if channel == "chrome" else [])
    monkeypatch.setattr(PlatformRuntimeService, "web_executable_matches_channel", lambda self, channel, path: True)

    # 1. Absent fsq-tests/knowledge skips silently without creating directories.
    project_absent = tmp_path / "proj_absent"
    project_absent.mkdir()
    prepared_absent = prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_absent))
    default_root = prepared_absent.settings.agent_context.knowledge.root_dir
    default_skills_dir = prepared_absent.settings.agent_context.knowledge.skills.dir
    assert not (project_absent / "fsq-tests").exists()
    assert default_root != project_absent / "fsq-tests" / "knowledge"

    # 2. Present fsq-tests/knowledge auto-binds root_dir and pre_plan.dir while preserving package skills.dir.
    project_ok = tmp_path / "proj_ok"
    knowledge_dir = project_ok / "fsq-tests" / "knowledge"
    (knowledge_dir / "web" / "pages").mkdir(parents=True)
    (knowledge_dir / "project.md").write_text("# Project", encoding="utf-8")
    prepared_ok = prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_ok))
    assert prepared_ok.settings.agent_context.knowledge.root_dir == knowledge_dir.resolve()
    assert prepared_ok.settings.agent_context.knowledge.pre_plan.dir == (knowledge_dir / "web").resolve()
    assert prepared_ok.settings.agent_context.knowledge.skills.dir == default_skills_dir

    # 3. Non-directory fsq-tests/knowledge is rejected with configuration_invalid.
    project_file = tmp_path / "proj_file"
    (project_file / "fsq-tests").mkdir(parents=True)
    (project_file / "fsq-tests" / "knowledge").write_text("not a dir", encoding="utf-8")
    with pytest.raises(ApplicationError) as file_err:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_file))
    assert file_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    # 4. Escaping symlink at fsq-tests/knowledge is rejected with configuration_invalid.
    outside_dir = tmp_path / "outside_knowledge"
    outside_dir.mkdir()
    project_sym = tmp_path / "proj_sym"
    (project_sym / "fsq-tests").mkdir(parents=True)
    try:
        (project_sym / "fsq-tests" / "knowledge").symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        return
    with pytest.raises(ApplicationError) as sym_err:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_sym))
    assert sym_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    # 5. Non-directory fsq-tests, non-directory platform dir, and circular symlink are rejected with configuration_invalid.
    project_bad_root = tmp_path / "proj_bad_root"
    project_bad_root.mkdir()
    (project_bad_root / "fsq-tests").write_text("not a dir", encoding="utf-8")
    with pytest.raises(ApplicationError) as root_file_err:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_bad_root))
    assert root_file_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    project_bad_platform = tmp_path / "proj_bad_platform"
    (project_bad_platform / "fsq-tests" / "knowledge").mkdir(parents=True)
    (project_bad_platform / "fsq-tests" / "knowledge" / "web").write_text("not a dir", encoding="utf-8")
    with pytest.raises(ApplicationError) as plat_file_err:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_bad_platform))
    assert plat_file_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID

    project_loop = tmp_path / "proj_loop"
    project_loop.mkdir()
    loop_path = project_loop / "fsq-tests"
    loop_path.symlink_to(loop_path)
    with pytest.raises(ApplicationError) as loop_err:
        prepare_quick_test(request(ready, platform="web", target_id="chrome", url="https://example.test", goal="Verify title", project_directory=project_loop))
    assert loop_err.value.code == ApplicationErrorCode.CONFIGURATION_INVALID
