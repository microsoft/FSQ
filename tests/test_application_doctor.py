# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from fsq_agent.application import ApplicationError, DoctorRequest, diagnose_host, diagnose_platform_settings
from fsq_agent.models import ConfigurationError, PlatformPrerequisiteCheck, PlatformRuntimeCheck
from fsq_agent.providers import ProviderReadiness


def _settings(platform: str):
    return SimpleNamespace(harness=SimpleNamespace(platform=platform, web=SimpleNamespace(browser_executable_path=Path("fixture-browser"))))


def _base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("fsq_agent.application.doctor.load_platform_settings", lambda platform, **_kwargs: _settings(platform))
    monkeypatch.setattr("fsq_agent.application.doctor._default_host_platforms", lambda: ("android", "web", "macos"))
    monkeypatch.setattr("fsq_agent.application.doctor.validate_strict_core_settings", lambda _settings: None)
    monkeypatch.setattr("fsq_agent.application.doctor.CapabilityDefinitionFactory.platform_definitions", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("fsq_agent.application.doctor.CommonPlatformTools.capability_definitions", list)
    monkeypatch.setattr("fsq_agent.application.doctor.check_dynamic_agent_readiness", lambda _settings: (True, "ready", ""))
    monkeypatch.setattr(
        "fsq_agent.application.doctor.PlatformRuntimeService.check",
        lambda _self, platform: PlatformRuntimeCheck(platform=platform, status="ready", ready=True, message="ready"),
    )
    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_target_configuration", lambda *_args: (True, "ready", ""))
    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_target_availability", lambda *_args: (True, "ready", ""))
    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites", lambda *_args, **_kwargs: ())
    monkeypatch.setattr(
        "fsq_agent.application.doctor.check_provider_readiness",
        lambda _settings: ProviderReadiness(
            ready=True,
            code="provider_configured",
            message="ready",
            action="",
        ),
    )
    monkeypatch.setattr("fsq_agent.application.doctor.check_case_suggestion_readiness", lambda _settings: (True, "ready", ""))


def test_doctor_reports_host_platforms_in_canonical_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    result = diagnose_host(DoctorRequest())
    assert [item.platform for item in result.platforms] == ["android", "web", "macos"]
    assert all(item.checks.runtime.status == "ready" for item in result.platforms)
    assert result.platforms[0].commands.case_test.status == "pending"
    assert result.platforms[2].commands.case_create.status == "pending"


def test_configured_diagnosis_keeps_original_serialized_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    platform = diagnose_platform_settings(_settings("web"))
    assert platform.commands.case_create.status == "ready"
    assert set(platform.model_dump(mode="json")) == {"platform", "target_id", "status", "prerequisites", "checks", "commands"}


def test_provider_failure_keeps_case_test_ready_and_ai_commands_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    monkeypatch.setattr(
        "fsq_agent.application.doctor.check_provider_readiness",
        lambda _settings: ProviderReadiness(
            ready=False,
            code="provider_invalid_configuration",
            message="Provider unavailable.",
            action="Configure Provider.",
        ),
    )

    result = diagnose_host(DoctorRequest(platform="web"))

    platform = result.platforms[0]
    assert result.status == "partial"
    assert platform.commands.case_test.status == "ready"
    assert platform.commands.case_test_suggest.status == "unavailable"
    assert platform.commands.case_create.status == "unavailable"
    assert result.actions == ("Configure Provider.",)


def test_doctor_projects_macos_prerequisites_and_collects_actions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    monkeypatch.setattr(
        "fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites",
        lambda *_args, **_kwargs: (
            PlatformPrerequisiteCheck(identifier="xcode_installation", status="unavailable", message="Full Xcode is unavailable.", action="Install full Xcode from the Mac App Store."),
            PlatformPrerequisiteCheck(
                identifier="appium_connect_runtime",
                status="unavailable",
                message="Managed Appium runtime is uninitialized.",
                action="Initialize the managed Appium runtime.",
            ),
        ),
    )

    result = diagnose_host(DoctorRequest(platform="macos"))

    assert [item.identifier for item in result.platforms[0].prerequisites] == ["xcode_installation", "appium_connect_runtime"]
    assert "Install full Xcode from the Mac App Store." in result.actions
    assert "Initialize the managed Appium runtime." in result.actions


def test_doctor_reuses_one_prerequisite_snapshot_for_target_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    calls = []
    facts = (PlatformPrerequisiteCheck(identifier="appium_connect_runtime", status="ready", message="ready"),)
    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites", lambda *_args: calls.append("prerequisites") or facts)
    monkeypatch.setattr(
        "fsq_agent.application.doctor.PlatformRuntimeService.check_target_availability",
        lambda _self, _settings, supplied: calls.append(supplied) or (True, "ready", ""),
    )

    diagnose_platform_settings(_settings("macos"))

    assert calls == ["prerequisites", facts]


def test_doctor_isolates_prerequisite_diagnostic_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    monkeypatch.setattr("fsq_agent.application.doctor.PlatformRuntimeService.check_prerequisites", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("secret detail")))

    result = diagnose_host(DoctorRequest(platform="macos"))

    prerequisite = result.platforms[0].prerequisites[0]
    assert prerequisite.identifier == "prerequisite_diagnostics"
    assert prerequisite.status == "error"
    assert "secret detail" not in result.model_dump_json()


def test_damaged_platform_does_not_abort_other_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)

    def load(platform, **kwargs):
        if platform == "android":
            raise ConfigurationError("private malformed configuration")
        return _settings(platform)

    monkeypatch.setattr("fsq_agent.application.doctor.load_platform_settings", load)
    result = diagnose_host(DoctorRequest())
    assert result.status == "partial"
    assert result.platforms[0].checks.configuration.status == "error"
    assert result.platforms[1].checks.runtime.status == "ready"
    assert "private malformed configuration" not in result.model_dump_json()


def test_component_exception_is_safe_and_other_checks_continue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)

    def fail(_settings):
        raise RuntimeError("secret backend detail")

    monkeypatch.setattr("fsq_agent.application.doctor.check_provider_readiness", fail)
    result = diagnose_host(DoctorRequest(platform="web"))
    payload = result.model_dump_json()

    assert result.platforms[0].checks.provider.status == "error"
    assert result.platforms[0].checks.strict_core.status == "ready"
    assert "secret backend detail" not in payload


def test_target_configuration_failure_is_error_not_external_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    monkeypatch.setattr(
        "fsq_agent.application.doctor.PlatformRuntimeService.check_target_configuration",
        lambda *_args: (False, "Target configuration is invalid.", "Repair Target configuration."),
    )

    result = diagnose_host(DoctorRequest(platform="web"))

    detail = result.platforms[0].checks.target_configuration
    assert detail.status == "error"
    assert detail.code == "doctor.target_configuration_invalid"


def test_doctor_ignores_legacy_project_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".fsq/config/config.android.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("malformed: [", encoding="utf-8")
    result = diagnose_host(DoctorRequest(platform="android"))
    assert "workspace" not in result.model_dump()
    assert result.platforms[0].checks.configuration.status == "ready"
    assert result.platforms[0].checks.target_configuration.status == "pending"
    assert config.read_text(encoding="utf-8") == "malformed: ["


def test_doctor_rejects_sandbox_wsb_with_non_windows_platform() -> None:
    with pytest.raises(ApplicationError) as error:
        diagnose_host(DoctorRequest(platform="web", sandbox="wsb"))

    assert error.value.category.value == "request_validation"


def test_doctor_result_collections_are_immutable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)

    result = diagnose_host(DoctorRequest(platform="web"))

    assert isinstance(result.platforms, tuple)
    assert isinstance(result.actions, tuple)


def test_doctor_warns_when_multiple_distinct_fsq_executables_exist_on_windows_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application.doctor import _detect_fsq_path_shadowing_warnings

    uv_bin = tmp_path / "uv-bin"
    pip_scripts = tmp_path / "python-scripts"
    uv_bin.mkdir()
    pip_scripts.mkdir()
    uv_fsq = uv_bin / "fsq.exe"
    pip_fsq = pip_scripts / "fsq.EXE"
    uv_fsq.write_text("uv", encoding="utf-8")
    pip_fsq.write_text("pip", encoding="utf-8")

    path_env = f'"{uv_bin}";{pip_scripts};{uv_bin}'
    warnings = _detect_fsq_path_shadowing_warnings(path_env=path_env, pathext_env=".COM;.EXE;.BAT;.CMD", is_windows=True)

    assert len(warnings) == 1
    assert f"active={uv_fsq}" in warnings[0]
    assert f"shadowed={pip_fsq}" in warnings[0]
    assert "uv tool install fsq-agent" in warnings[0]
    assert warnings[0].count(str(uv_fsq)) == 1


def test_doctor_deduplicates_repeated_path_entries_and_samefile_aliases(tmp_path: Path) -> None:
    from fsq_agent.application.doctor import _detect_fsq_path_shadowing_warnings

    uv_bin = tmp_path / "uv-bin"
    uv_bin.mkdir()
    uv_fsq = uv_bin / "fsq.exe"
    uv_fsq.write_text("uv", encoding="utf-8")

    # Repeated entries, case variations, quoted segments, and dot segments resolve to one file.
    path_env = f'{uv_bin};"{uv_bin}";{uv_bin / "."};{str(uv_bin).upper()}'
    assert _detect_fsq_path_shadowing_warnings(path_env=path_env, pathext_env=".EXE;.CMD", is_windows=True) == ()

    # Non-PATHEXT sibling file is ignored on Windows.
    (uv_bin / "fsq.txt").write_text("not executable", encoding="utf-8")
    assert _detect_fsq_path_shadowing_warnings(path_env=str(uv_bin), pathext_env=".EXE;.CMD", is_windows=True) == ()

    # Hardlink alias in another PATH directory resolves to the same file and must not warn.
    alias_dir = tmp_path / "alias-bin"
    alias_dir.mkdir()
    alias_fsq = alias_dir / "fsq.exe"
    os.link(uv_fsq, alias_fsq)
    assert _detect_fsq_path_shadowing_warnings(path_env=f"{uv_bin};{alias_dir}", pathext_env=".EXE;.CMD", is_windows=True) == ()


def test_doctor_preserves_posix_empty_path_component_as_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fsq_agent.application.doctor import _detect_fsq_path_shadowing_warnings

    cwd_dir = tmp_path / "cwd"
    other_dir = tmp_path / "usr-local-bin"
    cwd_dir.mkdir()
    other_dir.mkdir()
    cwd_fsq = cwd_dir / "fsq"
    other_fsq = other_dir / "fsq"
    cwd_fsq.write_text("#!/bin/sh\n", encoding="utf-8")
    other_fsq.write_text("#!/bin/sh\n", encoding="utf-8")

    monkeypatch.chdir(cwd_dir)
    monkeypatch.setattr("fsq_agent.application.doctor.os.access", lambda _path, _mode: True)
    other_rel = Path("..") / "usr-local-bin"

    warnings = _detect_fsq_path_shadowing_warnings(path_env=f":{other_rel}", is_windows=False)

    assert len(warnings) == 1
    assert "active=fsq;" in warnings[0]
    assert f"shadowed={other_rel / 'fsq'}" in warnings[0]


def test_diagnose_host_surfaces_path_shadowing_warning_without_altering_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch)
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first_exe = first_dir / "fsq.exe"
    second_exe = second_dir / "fsq.cmd"
    first_exe.write_text("first", encoding="utf-8")
    second_exe.write_text("second", encoding="utf-8")

    monkeypatch.setenv("PATH", f"{first_dir};{second_dir}")
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    monkeypatch.setattr("fsq_agent.application.doctor._is_windows_host", lambda: True)

    result = diagnose_host(DoctorRequest(platform="web"))

    assert result.status == "ready"
    assert len(result.warnings) == 1
    assert str(first_exe) in result.warnings[0]
    assert str(second_exe) in result.warnings[0]
