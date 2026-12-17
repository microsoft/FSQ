# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import os
import socket
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from fsq_agent.environments import AndroidDeviceDiscovery, PlatformRuntimeService
from fsq_agent.environments.providers import _android
from fsq_agent.models import AndroidDevice, AndroidDeviceDiscoveryResult


def _create_ready_managed_root(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    marker = root / "managed.json"
    marker.write_text(json.dumps({"owner": "appium-connect-agent", "schema": 1}), encoding="utf-8")
    marker.chmod(0o600)
    records = root / "records"
    records.mkdir(exist_ok=True)
    records.chmod(0o700)
    install_json = records / "installation.json"
    install_json.write_text(
        json.dumps(
            {
                "schema": 1,
                "state": "complete",
                "operation_id": "install-op-001",
                "combination_id": "macos-android-uiautomator2",
                "changed": True,
            }
        ),
        encoding="utf-8",
    )
    install_json.chmod(0o600)
    appium_pkg_dir = root / "appium" / "node_modules" / "appium"
    appium_pkg_dir.mkdir(parents=True, exist_ok=True)
    (root / "appium").chmod(0o700)
    (appium_pkg_dir / "index.js").write_text("// appium", encoding="utf-8")
    (appium_pkg_dir / "package.json").write_text(json.dumps({"name": "appium", "version": "3.7.0"}), encoding="utf-8")
    driver_pkg_dir = root / "driver-home" / "node_modules" / "appium-uiautomator2-driver"
    driver_pkg_dir.mkdir(parents=True, exist_ok=True)
    (root / "driver-home").chmod(0o700)
    (driver_pkg_dir / "package.json").write_text(
        json.dumps({"name": "appium-uiautomator2-driver", "version": "8.7.0"}),
        encoding="utf-8",
    )
    driver_manifest = root / "driver-home" / "node_modules" / ".cache" / "appium" / "extensions.yaml"
    driver_manifest.parent.mkdir(parents=True, exist_ok=True)
    driver_manifest.write_text("drivers:\n  installed:\n    uiautomator2:\n      pkgName: appium-uiautomator2-driver\n", encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def no_external_process(monkeypatch, tmp_path_factory):
    def forbidden(*args, **kwargs):
        pytest.fail("Diagnosis must never start a process")

    monkeypatch.setattr("subprocess.run", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)
    for name in ("ADB_SERVER_SOCKET", "ANDROID_ADB_SERVER_HOST", "ANDROID_ADB_SERVER_PORT", "ADB_SERVER_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_android.shutil, "which", lambda _: "/adb")
    monkeypatch.setattr(_android.platform, "system", lambda: "Darwin")
    fixture_root = tmp_path_factory.mktemp("android-host-fixture")
    node_bin = fixture_root / "host" / "bin"
    node_bin.mkdir(parents=True, exist_ok=True)
    node_exe = node_bin / "node"
    node_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    node_exe.chmod(0o700)
    java_home = fixture_root / "host" / "jdk"
    (java_home / "bin").mkdir(parents=True, exist_ok=True)
    (java_home / "bin" / "java").write_text("", encoding="utf-8")
    (java_home / "release").write_text('JAVA_VERSION="21"\n', encoding="utf-8")
    sdk_root = fixture_root / "host" / "sdk"
    (sdk_root / "platform-tools").mkdir(parents=True, exist_ok=True)
    (sdk_root / "platform-tools" / "adb").write_text("", encoding="utf-8")
    (sdk_root / "platform-tools" / "source.properties").write_text("Pkg.Revision=35.0.0\n", encoding="utf-8")
    managed_root = _create_ready_managed_root(fixture_root / "managed-root")
    monkeypatch.setattr(_android, "_resolve_first_host_executable", lambda name: node_exe if name == "node" else None)
    monkeypatch.setattr(_android, "_resolve_java_home", lambda: java_home)
    monkeypatch.setattr(_android, "_resolve_android_sdk_root", lambda: sdk_root)
    monkeypatch.setattr(_android, "_managed_root", lambda: managed_root)


class Wire:
    def __init__(self, reply):
        self.reply = reply
        self.sent = []
        self.closed = False

    def recv(self, length):
        part, self.reply = self.reply[:length], self.reply[length:]
        return part

    def sendall(self, data):
        self.sent.append(data)

    def settimeout(self, timeout):
        assert timeout > 0

    def close(self):
        self.closed = True


def framed(text):
    data = text.encode()
    return b"OKAY" + f"{len(data):04x}".encode() + data


def test_discovery_existing_server_only(monkeypatch):
    wire = Wire(framed("one device model:Pixel\ntwo unauthorized\n"))
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    result = AndroidDeviceDiscovery().discover()
    assert [(d.serial, d.state) for d in result.devices] == [("one", "device"), ("two", "unauthorized")]
    assert result.devices[0].metadata == {"model": "Pixel"}
    assert wire.sent == [b"000ehost:devices-l"]
    assert wire.closed


@pytest.mark.parametrize("error,code", [(ConnectionRefusedError(), "adb_server_unavailable"), (TimeoutError(), "adb_timeout")])
def test_absent_or_timeout_server_never_autostarts(monkeypatch, error, code):
    def connect(*args, **kwargs):
        raise error

    monkeypatch.setattr(socket, "create_connection", connect)
    assert AndroidDeviceDiscovery().discover().error_code == code


def test_malformed_inventory_is_not_empty_success(monkeypatch):
    wire = Wire(framed("garbage"))
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert AndroidDeviceDiscovery().discover().error_code == "adb_failed"
    assert wire.closed


def test_invalid_endpoint_fails_before_connect(monkeypatch):
    monkeypatch.setenv("ADB_SERVER_SOCKET", "tcp:remote:5037")
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: pytest.fail("wrong endpoint"))
    assert AndroidDeviceDiscovery().discover().error_code == "adb_endpoint_invalid"


def test_package_v2_exit_and_exact_match(monkeypatch):
    output = b"package:/data/app/other/base.apk=com.example.app.other\n"
    wire = Wire(b"OKAYOKAY" + b"\x01" + struct.pack("<I", len(output)) + output + b"\x03\x01\x00\x00\x00\x00")
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert _android.package_status("one", "com.example.app") == "absent"
    assert wire.closed


def test_package_query_error_is_not_absent(monkeypatch):
    wire = Wire(b"OKAYOKAY" + b"\x03\x01\x00\x00\x00\x01")
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert _android.package_status("one", "com.example.app") == "query_failed"


def settings(serial=None):
    return SimpleNamespace(harness=SimpleNamespace(platform="android", android=SimpleNamespace(serial=serial, app_id="com.example.app")))


def test_selected_device_overrides_multi_device_ambiguity(monkeypatch):
    monkeypatch.setattr(
        _android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device"), AndroidDevice(serial="two", state="device")])
    )
    monkeypatch.setattr(_android.ANDROID_RUNTIME_PROVIDER.__class__, "check", lambda _: SimpleNamespace(ready=True))
    seen = []
    monkeypatch.setattr(_android, "package_status", lambda serial, app_id, **kwargs: seen.append(serial) or "installed")
    facts = PlatformRuntimeService().check_prerequisites(settings("two"))
    assert all(f.status == "ready" for f in facts)
    assert seen == ["two"]
    assert PlatformRuntimeService().check_target_availability(settings("two"), facts)[0]
    assert seen == ["two"]


def test_unselected_multi_device_blocks_package_query(monkeypatch):
    monkeypatch.setattr(
        _android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device"), AndroidDevice(serial="two", state="device")])
    )
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: pytest.fail("ambiguous device"))
    facts = PlatformRuntimeService().check_prerequisites(settings())
    assert next(f for f in facts if f.identifier == "device_selection").code == "android.selection_required"


@pytest.mark.parametrize("state,code", [("unauthorized", "android.device_unauthorized"), ("offline", "android.device_offline"), ("recovery", "android.device_unavailable")])
def test_exact_unusable_device_is_not_replaced(monkeypatch, state, code):
    monkeypatch.setattr(
        _android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state=state), AndroidDevice(serial="two", state="device")])
    )
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: pytest.fail("Must not inspect another device"))
    facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert next(f for f in facts if f.identifier == "device_connection").code == code
    assert next(f for f in facts if f.identifier == "device_selection").target_id == "one"
    assert not PlatformRuntimeService().check_target_availability(settings("one"), facts)[0]


@pytest.mark.parametrize("status,code", [("timeout", "android.application_timeout"), ("query_failed", "android.application_query_failed"), ("absent", "android.application_missing")])
def test_app_failures_remain_distinct(monkeypatch, status, code):
    monkeypatch.setattr(_android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device")]))
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: status)
    result = PlatformRuntimeService().check_prerequisites(settings("one"))[-1]
    assert result.code == code
    assert result.status == ("unavailable" if status == "absent" else "error")


def test_server_disappears_before_package_query_no_restart(monkeypatch):
    first = Wire(framed("one device\n"))
    calls = []

    def connect(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            return first
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", connect)
    facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert facts[-1].code == "android.application_query_failed"
    assert first.closed
    assert len(calls) == 2


@pytest.mark.parametrize("reply", [b"FAIL", b"OKAYzzzz", b"OKAY0004x", framed("one device\none offline\n")])
def test_bad_protocol_does_not_succeed(monkeypatch, reply):
    wire = Wire(reply)
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    result = AndroidDeviceDiscovery().discover()
    assert result.error_code == "adb_failed"
    assert wire.closed


def test_package_query_exact_device_and_app(monkeypatch):
    output = b"package:/data/app/~~random==/app/base.apk=com.example.app\n"
    wire = Wire(b"OKAYOKAY" + b"\x01" + struct.pack("<I", len(output)) + output + b"\x03\x01\x00\x00\x00\x00")
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert _android.package_status("two", "com.example.app") == "installed"
    assert wire.sent[0].endswith(b"host:transport:two")
    assert wire.sent[1].endswith(b"cmd package list packages -f com.example.app")


@pytest.mark.parametrize("app_id", ["com;echo", "com app", "com$app", "com`app", "com|app", "com&app", "com/app", "com\tapp", "com\napp", "com..app", "-com.app", "com.app; reboot"])
def test_package_grammar_rejects_separators_before_transport(monkeypatch, app_id):
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: pytest.fail("Invalid package must never reach transport"))
    assert not _android.valid_package(app_id)
    assert _android.package_status("one", app_id) == "query_failed"


@pytest.mark.parametrize(
    "output,expected",
    [
        (b"package:com.example.app\n", "query_failed"),
        (b"package:=com.example.app\n", "query_failed"),
        (b"package:relative.apk=com.example.app\n", "query_failed"),
        (b"package:/data/app/base.apk=com.example.app\n", "installed"),
        (b"", "absent"),
    ],
)
def test_package_requires_valid_path_evidence(monkeypatch, output, expected):
    wire = Wire(b"OKAYOKAY" + b"\x01" + struct.pack("<I", len(output)) + output + b"\x03\x01\x00\x00\x00\x00")
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert _android.package_status("one", "com.example.app") == expected
    assert wire.closed


@pytest.mark.parametrize(
    "name,value",
    [
        ("ANDROID_ADB_SERVER_HOST", ""),
        ("ANDROID_ADB_SERVER_PORT", ""),
        ("ANDROID_ADB_SERVER_HOST", "::1"),
        ("ANDROID_ADB_SERVER_HOST", "192.0.2.1"),
        ("ANDROID_ADB_SERVER_PORT", "0"),
        ("ANDROID_ADB_SERVER_PORT", "65536"),
        ("ANDROID_ADB_SERVER_PORT", " 5037"),
    ],
)
def test_invalid_endpoint_never_connects(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: pytest.fail("Invalid endpoint must not connect"))
    assert AndroidDeviceDiscovery().discover().error_code == "adb_endpoint_invalid"


def test_nondefault_ipv4_endpoint_matches_adb_environment_configuration(monkeypatch):
    from fsq_agent.environments.providers._adb_transport import endpoint

    monkeypatch.setenv("ANDROID_ADB_SERVER_HOST", "127.0.0.2")
    monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", "5038")
    assert endpoint() == ("127.0.0.2", 5038)
    wire = Wire(framed(""))
    calls = []
    monkeypatch.setattr(socket, "create_connection", lambda address, **kwargs: calls.append(address) or wire)
    assert AndroidDeviceDiscovery().discover().error_code is None
    assert calls == [("127.0.0.2", 5038)]


def test_fragmented_inventory_and_shared_deadline(monkeypatch):
    from fsq_agent.environments.providers import _adb_transport

    class Fragmented(Wire):
        def recv(self, length):
            return super().recv(min(length, 1))

    wire = Fragmented(framed("one device\n"))
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert AndroidDeviceDiscovery().discover().devices[0].serial == "one"
    wire = Fragmented(framed("one device\n"))
    clock = iter(range(100))
    monkeypatch.setattr(_adb_transport.time, "monotonic", lambda: next(clock))
    assert AndroidDeviceDiscovery().discover(timeout_seconds=5).error_code == "adb_timeout"
    assert wire.closed


def test_aggregate_shell_output_is_bounded(monkeypatch):
    from fsq_agent.environments.providers._adb_transport import MAX_BYTES

    data = b"x" * (MAX_BYTES // 2)
    frame = b"\x01" + struct.pack("<I", len(data)) + data
    wire = Wire(b"OKAYOKAY" + frame + frame)
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: wire)
    assert _android.package_status("one", "com.example.app") == "query_failed"
    assert wire.closed
    assert wire.reply  # second oversized body is not consumed


def test_missing_runtime_does_not_erase_independent_facts(monkeypatch):
    monkeypatch.setattr(_android.ANDROID_RUNTIME_PROVIDER.__class__, "check", lambda _: SimpleNamespace(ready=False))
    monkeypatch.setattr(_android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device")]))
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: "installed")
    facts = PlatformRuntimeService().check_prerequisites(settings())
    assert facts[1].code == "android.runtime_missing"
    assert facts[-1].status == "ready"
    assert not PlatformRuntimeService().check_target_availability(settings(), facts)[0]


@pytest.mark.parametrize("devices,expected", [([], None), ([AndroidDevice(serial="one", state="device"), AndroidDevice(serial="two", state="offline")], "one")])
def test_no_device_or_sole_online_selection(monkeypatch, devices, expected):
    monkeypatch.setattr(_android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=devices))
    seen = []
    monkeypatch.setattr(_android, "package_status", lambda serial, *args, **kwargs: seen.append(serial) or "installed")
    facts = PlatformRuntimeService().check_prerequisites(settings())
    assert facts[4].target_id == expected
    assert seen == ([expected] if expected else [])
    if not devices:
        assert facts[3].code == "android.no_device"


def test_malicious_package_rejected_before_transport(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: pytest.fail("Must not connect"))
    assert _android.package_status("one", "com.app; reboot") == "query_failed"


def diagnosis(ready=True, provider=True, target="two"):
    from fsq_agent.application import DoctorPlatformResult

    ok = {"status": "ready", "message": "Ready"}
    no = {"status": "unavailable", "message": "Application missing", "action": "Install manually"}
    checks = dict.fromkeys(("configuration", "runtime", "target_configuration", "target_availability", "strict_core", "provider", "suggestion_analyzer", "dynamic_agent"), ok)
    checks["target_availability"] = ok if ready else no
    checks["provider"] = ok if provider else no
    return DoctorPlatformResult(
        platform="android",
        target_id=target,
        status="ready" if ready else "unavailable",
        checks=checks,
        commands={"case_test": ok if ready else no, "case_test_suggest": ok if ready and provider else no, "case_create": ok if ready and provider else no},
    )


def test_selected_android_context_projects_shared_diagnosis_without_workspace(monkeypatch, tmp_path):
    from fsq_agent.application import QuickTestContextResult
    from fsq_agent.control_plane import ControlPlaneServer, ControlPlaneServerOptions

    def context(request):
        assert request.platform == "android"
        assert request.user_config_root == tmp_path
        assert request.target_id == "two"
        return QuickTestContextResult(
            platform="android",
            target_id=request.target_id,
            can_start=False,
            choices=(),
            checks=(),
            diagnosis=diagnosis(provider=False),
        )

    monkeypatch.setattr("fsq_agent.adapters.control_plane._quick_test.get_quick_test_context", context)
    server = ControlPlaneServer(ControlPlaneServerOptions(user_config_root=tmp_path))
    path = "/api/control-plane/quick-test/context"
    query = {"platform": ["android"], "targetId": ["two"]}
    status, payload, _ = server.handle_get(path, query)
    assert status == 200
    projected = payload["diagnostics"]
    assert projected["targetId"] == "two"
    assert projected["commands"]["caseTest"]["status"] == "ready"
    assert projected["commands"]["caseCreate"]["status"] == "unavailable"
    assert {"workspaceName", "workspace"}.isdisjoint(projected)
    assert server.handle_get(path, query, peer_host="192.0.2.1")[0] == 403


def test_prerequisite_device_binding_rejects_invalid_or_wrong_scope():
    from pydantic import ValidationError

    from fsq_agent.models import PlatformPrerequisiteCheck

    for fields in ({"identifier": "device_selection", "target_id": "one;two"}, {"identifier": "adb_server", "target_id": "one"}):
        with pytest.raises(ValidationError):
            PlatformPrerequisiteCheck(status="ready", message="Ready", **fields)


def test_appium_connect_runtime_prerequisite_distinguishes_readonly_managed_states(monkeypatch, tmp_path):
    monkeypatch.setattr(_android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device")]))
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: "installed")

    ready_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert ready_facts[1].identifier == "appium_connect_runtime"
    assert ready_facts[1].status == "ready"

    absent_root = tmp_path / "absent-managed-root"
    monkeypatch.setattr(_android, "_managed_root", lambda: absent_root)
    uninitialized_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert uninitialized_facts[1].identifier == "appium_connect_runtime"
    assert uninitialized_facts[1].status == "unavailable"
    assert uninitialized_facts[1].code == "android.managed_runtime_uninitialized"
    assert any("InstallRequest" in cmd for cmd in uninitialized_facts[1].commands)

    unowned_root = tmp_path / "unowned-root"
    unowned_root.mkdir()
    unowned_root.chmod(0o700)
    (unowned_root / "foreign.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(_android, "_managed_root", lambda: unowned_root)
    unowned_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert unowned_facts[1].status == "error"
    assert unowned_facts[1].code == "android.managed_runtime_conflict"

    settled_root = _create_ready_managed_root(tmp_path / "settled-managed-root")
    settled_service = settled_root / "records" / "service.json"
    settled_service.write_text(
        json.dumps(
            {
                "schema": 1,
                "state": "stopped",
                "operation_id": "svc-op-01",
                "host": "127.0.0.1",
                "port": 4723,
                "base_path": "/wd/hub",
            }
        ),
        encoding="utf-8",
    )
    settled_service.chmod(0o600)
    settled_maint = settled_root / "records" / "maintenance.json"
    settled_maint.write_text(
        json.dumps(
            {
                "schema": 1,
                "state": "complete",
                "operation_id": "maint-op-01",
                "operation": "driver_doctor",
                "driver": "uiautomator2",
                "may_have_changed": False,
            }
        ),
        encoding="utf-8",
    )
    settled_maint.chmod(0o600)
    monkeypatch.setattr(_android, "_managed_root", lambda: settled_root)
    assert PlatformRuntimeService().check_prerequisites(settings("one"))[1].status == "ready"

    active_root = _create_ready_managed_root(tmp_path / "active-managed-root")
    service_json = active_root / "records" / "service.json"
    service_json.write_text(
        json.dumps(
            {
                "schema": 1,
                "state": "running",
                "operation_id": "svc-op-02",
                "host": "127.0.0.1",
                "port": 4723,
                "base_path": "",
            }
        ),
        encoding="utf-8",
    )
    service_json.chmod(0o600)
    monkeypatch.setattr(_android, "_managed_root", lambda: active_root)
    recovery_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert recovery_facts[1].status == "unavailable"
    assert recovery_facts[1].code == "android.managed_runtime_recovery_required"
    assert any("cleanup_installation" in cmd for cmd in recovery_facts[1].commands)

    for case_name, record_filename, payload, mode in (
        ("partial-service", "service.json", {"state": "stopped"}, 0o600),
        (
            "trailing-slash-service",
            "service.json",
            {"schema": 1, "state": "stopped", "operation_id": "svc-1", "host": "127.0.0.1", "port": 4723, "base_path": "/wd/hub/"},
            0o600,
        ),
        (
            "malformed-install",
            "installation.json",
            {"schema": 1, "state": "complete", "combination_id": "macos-android-uiautomator2"},
            0o600,
        ),
        (
            "bool-schema-install",
            "installation.json",
            {"schema": True, "state": "complete", "operation_id": "op-1", "combination_id": "macos-android-uiautomator2", "changed": False},
            0o600,
        ),
        (
            "malformed-maint",
            "maintenance.json",
            {"schema": 1, "state": "complete", "operation_id": "maint-1", "operation": "unknown_op", "driver": "uiautomator2", "may_have_changed": False},
            0o600,
        ),
    ):
        bad_record_root = _create_ready_managed_root(tmp_path / f"bad-{case_name}")
        bad_record_path = bad_record_root / "records" / record_filename
        bad_record_path.write_text(json.dumps(payload), encoding="utf-8")
        bad_record_path.chmod(mode)
        monkeypatch.setattr(_android, "_managed_root", lambda root=bad_record_root: root)
        bad_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
        assert bad_facts[1].status == "unavailable", case_name
        assert bad_facts[1].code == "android.managed_runtime_recovery_required", case_name
    damaged_root = _create_ready_managed_root(tmp_path / "damaged-managed-root")
    (damaged_root / "appium" / "node_modules" / "appium" / "package.json").write_text(
        json.dumps({"name": "appium", "version": "2.0.0"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(_android, "_managed_root", lambda: damaged_root)
    damaged_facts = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert damaged_facts[1].status == "error"
    assert damaged_facts[1].code == "android.managed_runtime_damaged"

    monkeypatch.setattr(_android, "_resolve_java_home", lambda: None)
    java_missing = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert java_missing[1].code == "android.java_missing"

    monkeypatch.setattr(_android, "_resolve_first_host_executable", lambda _name: None)
    node_missing = PlatformRuntimeService().check_prerequisites(settings("one"))
    assert node_missing[1].code == "android.node_missing"


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX owner/group permission bits are unavailable on this host.")
def test_managed_runtime_prerequisites_reject_loose_record_permissions(monkeypatch, tmp_path):
    monkeypatch.setattr(_android, "discover_android_devices", lambda **kwargs: AndroidDeviceDiscoveryResult(devices=[AndroidDevice(serial="one", state="device")]))
    monkeypatch.setattr(_android, "package_status", lambda *args, **kwargs: "installed")
    root = _create_ready_managed_root(tmp_path / "nonprivate-service-record")
    record = root / "records" / "service.json"
    record.write_text(
        json.dumps({"schema": 1, "state": "stopped", "operation_id": "svc-1", "host": "127.0.0.1", "port": 4723, "base_path": ""}),
        encoding="utf-8",
    )
    record.chmod(0o644)
    monkeypatch.setattr(_android, "_managed_root", lambda: root)

    fact = PlatformRuntimeService().check_prerequisites(settings("one"))[1]

    assert fact.status == "unavailable"
    assert fact.code == "android.managed_runtime_recovery_required"
