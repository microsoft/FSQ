# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Guest-only native setup -> public FSQ CLI -> evaluation-owned scoring."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import site
import subprocess
import sys
import time
import uuid
from pathlib import Path

from calculator_setup import prepare_calculator
from case_control import cancellation_requested, load_bound_request, register_automation, stop_automation
from case_progress import CaseProgress
from cli_evidence import project as project_cli
from fsq_evidence import export_run_evidence
from goal_context import APPLICATIONS, CHROME_GOAL_POLICY, CHROME_OVERRIDES, apply_chrome_evaluator_override, build_goal_context
from guest_readiness import check_guest_readiness
from launch_context import calc_launch_context, chrome_launch_context, filter_setup_steps, generic_launch_handoff, msedge_launch_context
from native_rules import BlockedRule, NativeEnvironment, case_coverage, evaluate, require_guest
from process_rules import require_task_owner, required_task_images
from session_reset import (
    APP_LIFECYCLE,
    DEBUG_MODE,
    HOME,
    RESET_MODE,
    AppBaseline,
    GuestProcesses,
    ResetFailure,
    calc_program_files,
    calculator_program_files,
    check_ancestors,
    checked_tree,
    is_reparse,
    paint_program_files,
    require_case_reset,
    require_execution_support,
    reset_contract,
    reset_os_details,
    retained_program_files,
)
from waa_eval import sha256
from wsb_driver import fsq_command

EXCHANGE = Path(r"C:\waa_exchange")
SCRATCH = Path(r"C:\Users\WDAGUtilityAccount\waa_work")
CASES = Path(r"C:\waa_cases")
PYTHON = r"C:\waa_python\python.exe"
DLL_HANDLES = []
_CASE_PROGRESS = None
CONTROL_EXCHANGE = None


def _record_progress(phase, status, **facts):
    if _CASE_PROGRESS is not None and _CASE_PROGRESS.directory == EXCHANGE:
        _CASE_PROGRESS.record(phase, status, **facts)


def _record_progress_error(stage, error, status):
    phase = {"native_setup": "setup", "fsq_public_cli": "fsq", "fsq_evidence_export": "evidence_export", "native_evaluate": "eval"}.get(stage, "preparing")
    _record_progress(phase, status, failure_stage=stage, error_type=type(error).__name__)


def existing_application_directories(program_files):
    candidates = [program_files / "Google" / "Chrome" / "Application"]
    directories = [str(path) for path in candidates if (path / "chrome.exe").is_file()]
    office = program_files / "LibreOffice" / "program"
    if all((office / name).is_file() for name in ("scalc.exe", "soffice.exe", "soffice.bin")):
        for name in ("scalc.exe", "soffice.exe", "soffice.bin"):
            check_ancestors(office / name)
        directories.append(str(office))
    return directories


def guest_user_document(normalized):
    return {"version": 3, "provider": normalized["provider"], "workspaces": []}


def stage_guest_configuration(snapshot, destination):
    import yaml
    from fsq_agent.config import load_user_provider_config

    destination.mkdir(exist_ok=True)
    shutil.copy2(snapshot / "config.yaml", destination / "config.yaml")
    if (snapshot / "auth").is_dir():
        shutil.copytree(snapshot / "auth", destination / "auth", dirs_exist_ok=True)
    provider = load_user_provider_config(destination)
    document = guest_user_document(provider.model_dump(mode="json"))
    (destination / "config.yaml").write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def preserve_notepad_text(config, environment, exchange):
    if config.get("related_apps") != ["notepad"]:
        return []
    evidence = []
    directory = exchange / "artifacts"
    for role in ("result", "expected"):
        getters = config["evaluator"].get(role, [])
        getters = getters if isinstance(getters, list) else [getters]
        for index, getter in enumerate(getters):
            if not getter or getter["type"] not in {"vm_file", "cloud_file"} or not isinstance(getter.get("dest"), str):
                continue
            source = environment.cache_file(getter["dest"])
            if source.suffix.lower() != ".txt":
                continue
            record = {"role": role, "index": index, "name": source.name}
            if source.is_symlink():
                record["status"] = "unsafe_source"
            elif not source.is_file():
                record["status"] = "not_cached"
            elif source.stat().st_size > 1024 * 1024:
                record["status"] = "evidence_size_limit"
            else:
                directory.mkdir(exist_ok=True)
                target = directory / f"{role}-{index}-{source.name}"
                shutil.copyfile(source, target)
                record.update({"status": "preserved", "path": str(target.relative_to(exchange)), "sha256": sha256(target), "bytes": target.stat().st_size})
            evidence.append(record)
    return evidence


def application_diagnostics(inventory, catalogue):
    files = []
    for entry in catalogue:
        if entry.id != "notepad":
            continue
        for raw in entry.path_candidates:
            path = Path(os.path.expandvars(raw))
            files.append({"path": str(path), "exists": path.exists(), "is_file": path.is_file()})
    candidates = [{"label": item.label, "identity": item.identity, "app_path": str(item.app_path) if item.app_path else None} for item in inventory.candidates]
    return {
        "status": "diagnosed" if inventory.status == "complete" else "blocked_discovery",
        "score": None,
        "inventory_status": inventory.status,
        "inventory_code": inventory.code,
        "notepad_files": files,
        "candidates": candidates,
    }


def configure_runtime(spec):
    for folder in spec["guest_sites"]:
        site.addsitedir(folder)
    sys.path.insert(0, r"C:\fsq_source")
    dlls = [r"C:\waa_python", r"C:\waa_dlls"]
    dlls += [str(Path(p) / name) for p in spec["guest_sites"] for name in ("pywin32_system32", "Pythonwin")]
    for folder in dlls:
        if Path(folder).is_dir():
            DLL_HANDLES.append(os.add_dll_directory(folder))
    # Initialize generic Windows FSQ dependencies in CLI/JSON Python subprocesses.
    source = (
        "# Copyright (c) Microsoft Corporation.\n"
        "# Licensed under the MIT License.\n"
        "import os, site\n"
        f"for path in {spec['guest_sites']!r}:\n"
        "    site.addsitedir(path)\n"
        "DLL_HANDLES = []\n"
        f"for path in {dlls!r}:\n"
        "    if os.path.isdir(path):\n"
        "        DLL_HANDLES.append(os.add_dll_directory(path))\n"
        "try:\n"
        "    import comtypes.client, comtypes.gen\n"
        "except ImportError:\n"
        "    pass\n"
        "else:\n"
        "    import pathlib\n"
        "    cache = pathlib.Path(os.environ['TEMP']) / 'waa_comtypes_cache'\n"
        "    cache.mkdir(parents=True, exist_ok=True)\n"
        "    comtypes.client.gen_dir = str(cache)\n"
        "    comtypes.gen.__path__.append(str(cache))\n"
    )
    (SCRATCH / "sitecustomize.py").write_text(source, encoding="utf-8")
    os.environ["PYTHONPATH"] = os.pathsep.join([str(SCRATCH), r"C:\fsq_source", *spec["guest_sites"]])
    application_dirs = existing_application_directories(Path(os.environ["ProgramFiles"]))
    os.environ["PATH"] = os.pathsep.join([r"C:\waa_python", *dlls, *application_dirs, os.environ["PATH"]])
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUTF8"] = "1"
    try:
        import comtypes.client
        import comtypes.gen
    except ImportError:
        pass
    else:
        cache = SCRATCH / "comtypes_cache"
        cache.mkdir(exist_ok=True)
        comtypes.client.gen_dir = str(cache)
        comtypes.gen.__path__.append(str(cache))


def run_case(spec, *, retained=False, processes=None):
    require_guest()
    coverage = None
    baseline = {}
    stage = "source_identity"
    environment = None
    try:
        if cancellation_requested(spec, CONTROL_EXCHANGE or EXCHANGE):
            _record_progress("preparing", "blocked", failure_stage="host_cancellation")
            return {"status": "cancelled", "score": None, "errors": [{"stage": "preparing", "reason": "host_cancellation"}]}
        path = CASES / spec["case_relative"]
        if not path.resolve().is_relative_to(CASES.resolve()) or sha256(path) != spec["case_sha256"]:
            raise ValueError("Original case identity mismatch")
        config = json.loads(path.read_bytes())
        if spec.get("domain") == "libreoffice_calc" and not retained:
            raise BlockedRule("calc_requires_retained_case")
        if spec.get("domain") == "microsoft_paint" and not retained:
            raise BlockedRule("paint_requires_retained_case")
        coverage = case_coverage(config, domain=spec.get("domain"))
        if not coverage["fully_supported"] and not spec.get("diagnose_applications"):
            _record_progress("preparing", "blocked", failure_stage="coverage")
            return {"status": "blocked_rule", "score": None, "errors": coverage["gaps"], "coverage": coverage}
        cleanup_targets = coverage["process_cleanup_targets"]
        if cleanup_targets and not spec.get("diagnose_applications"):
            require_task_owner(processes, cleanup_targets)
        stage = "guest_readiness"
        baseline["guest_readiness"] = check_guest_readiness(EXCHANGE / "guest-readiness.png")
        if spec.get("diagnose_applications"):
            from fsq_agent.config import load_windows_application_catalogue
            from fsq_agent.environments import PlatformRuntimeService

            stage = "application_diagnostics"
            catalogue = load_windows_application_catalogue()
            inventory = PlatformRuntimeService().list_applications(platform="windows", windows_catalogue=catalogue, force_refresh=True)
            return {**application_diagnostics(inventory, catalogue), **baseline}
        stage = "goal_context"
        workbook = None
        edge_launch_urls = None
        if spec.get("domain") == "libreoffice_calc":
            baseline["launch_context"] = calc_launch_context(config, case_sha256=spec["case_sha256"])
            workbook = baseline["launch_context"]["document_path"]
        elif spec.get("domain") == "msedge":
            edge_launch = msedge_launch_context(config, case_sha256=spec["case_sha256"])
            if edge_launch is not None:
                baseline["launch_context"] = edge_launch
                edge_launch_urls = edge_launch["launch_urls"] or None
        elif spec.get("domain") != "chrome":
            generic_launch, _ = generic_launch_handoff(config, case_sha256=spec["case_sha256"])
            if generic_launch is not None:
                baseline["launch_context"] = generic_launch
        context = build_goal_context(
            config,
            case_sha256=spec["case_sha256"],
            retained=retained,
            **({"workbook_path": workbook} if workbook else {}),
            **({"launch_urls": edge_launch_urls} if edge_launch_urls else {}),
        )
        baseline["goal_context"] = context
        if context["policy"] == CHROME_GOAL_POLICY:
            if spec.get("case_overrides_sha256") and sha256(CHROME_OVERRIDES) != spec["case_overrides_sha256"]:
                raise ValueError("Chrome case overrides changed after the host request")
            profile = HOME / "waa-chrome-profile"
            original_profile = HOME / "AppData" / "Local" / "Google" / "Chrome" / "User Data"
            if Path(context["profile_directory"]) != profile or not profile.is_dir() or not original_profile.is_dir() or not original_profile.samefile(profile):
                raise BlockedRule("chrome_profile_context_unavailable", "environment")
            baseline["launch_context"] = chrome_launch_context(config, profile_directory=profile, case_sha256=spec["case_sha256"])
        stage = "fsq_config_staging"
        destination = Path.home() / ".fsq"
        stage_guest_configuration(Path(r"C:\fsq_config"), destination)
        if not Path(r"C:\Users\Docker\Documents").samefile(Path.home() / "Documents"):
            raise BlockedRule("guest_Docker_profile_alias_missing")
        reference_assets = Path(r"C:\waa_reference_assets") if spec.get("reference_seed_sha256") else None
        if reference_assets and sha256(reference_assets / "history_empty.sqlite") != spec["reference_seed_sha256"]:
            raise ValueError("Reference history seed identity mismatch")
        environment = NativeEnvironment(
            SCRATCH / "cache",
            assets=Path(r"C:\waa_assets") if spec["has_assets"] else None,
            allow_downloads=spec["allow_case_downloads"],
            reference_assets=reference_assets,
            **({"task_processes": processes} if cleanup_targets else {}),
        )
        if cleanup_targets:
            baseline["execution_adaptations"] = environment.execution_adaptations
        _record_progress("preparing", "completed")
        stage = "native_setup"
        _record_progress("setup", "running")
        if workbook:
            if not Path(workbook).parent.samefile(HOME / "Downloads"):
                raise BlockedRule("calc_Downloads_alias_mismatch")
            check_ancestors(HOME / "Downloads" / Path(workbook).name)
        setup_steps = filter_setup_steps(spec.get("domain"), config.get("config", []), config=config)
        environment.setup(setup_steps)
        if workbook:
            prepared = HOME / "Downloads" / Path(workbook).name
            check_ancestors(prepared)
            if not prepared.is_file() or prepared.stat().st_size == 0:
                raise BlockedRule("calc_prepared_workbook_missing")
        time.sleep(5)  # Reference setup settling interval.
        _record_progress("setup", "completed")
        if cancellation_requested(spec, CONTROL_EXCHANGE or EXCHANGE):
            return {"status": "cancelled", "score": None, "errors": [{"stage": "native_setup", "reason": "host_cancellation"}], **baseline}
        stage = "fsq_public_cli"
        _record_progress("fsq", "running")
        out, err = SCRATCH / "fsq-stdout.json", SCRATCH / "fsq-stderr.log"
        with out.open("w", encoding="utf-8") as stdout, err.open("w", encoding="utf-8") as stderr:
            cli = subprocess.Popen(
                fsq_command(PYTHON, baseline["goal_context"]["submitted_goal"], launch_args=baseline.get("launch_context", {}).get("fsq_launch_args")),
                cwd=SCRATCH,
                stdout=stdout,
                stderr=stderr,
            )
            register_automation(spec, CONTROL_EXCHANGE or EXCHANGE, cli)
            # wait() never kills an unverified PID on timeout. The session controller
            # closes exact revalidated guest processes and stops this app session.
            cli.wait(timeout=spec["fsq_timeout"])
        if cancellation_requested(spec, CONTROL_EXCHANGE or EXCHANGE):
            _record_progress("fsq", "failed", failure_stage="host_cancellation")
            return {"status": "cancelled", "score": None, "fsq_exit_code": cli.returncode, "errors": [{"stage": "fsq_public_cli", "reason": "host_cancellation"}], **baseline}
        cli_record = (
            project_cli(out.read_text(encoding="utf-8-sig"))
            if out.stat().st_size <= 1024 * 1024
            else {"parse_status": "oversize", "action": "CLI output exceeded bounded parsing; raw text remains guest-only."}
        )
        _record_progress("fsq", "completed" if cli.returncode == 0 else "failed", fsq_exit_code=cli.returncode)
        stage = "fsq_evidence_export"
        _record_progress("evidence_export", "running")
        exported = export_run_evidence(PYTHON, cli_record.get("run_id"), Path.home() / ".fsq" / "quick-test", EXCHANGE)
        _record_progress("evidence_export", "completed" if exported.get("status") == "exported" else "blocked", evidence_status=exported.get("status"))
        if cancellation_requested(spec, CONTROL_EXCHANGE or EXCHANGE):
            _record_progress("eval", "blocked", failure_stage="host_cancellation")
            return {
                "status": "cancelled",
                "score": None,
                "fsq_exit_code": cli.returncode,
                "fsq_evidence": exported,
                "errors": [{"stage": "native_evaluate", "reason": "host_cancellation"}],
                **baseline,
            }
        stage = "native_evaluate"
        _record_progress("eval", "running")
        evaluator = apply_chrome_evaluator_override(config, case_sha256=spec["case_sha256"])
        result = evaluate(evaluator, environment)
        _record_progress(
            "eval",
            "completed" if result["status"] == "scored" else "blocked",
            eval_status=result["status"],
            score=result["score"],
            **({"failure_stage": result["errors"][0]["stage"]} if result.get("errors") else {}),
        )
        result["evidence_files"] = preserve_notepad_text(config, environment, EXCHANGE)
        result["fsq_evidence"] = exported
        result.update(baseline)
        result.update(
            {"coverage": coverage, "fsq_exit_code": cli.returncode, "fsq_terminal": cli_record, "fsq_stdout_sha256": sha256(out), "fsq_stderr_sha256": sha256(err), "metric_score": result["score"]}
        )
        if cli.returncode not in {0, 1}:
            result["metric_score"] = result["score"]
            result["status"], result["score"] = "blocked_fsq", None
        if any(error.get("code") == "TimeoutExpired" for error in exported.get("errors", [])):
            result.update({"status": "blocked_fsq", "score": None, "errors": [{"stage": "fsq_evidence_export", "reason": "CLI_timeout_app_session_stopped"}]})
        return result
    except BlockedRule as exc:
        _record_progress_error(stage, exc, "blocked")
        return {
            "status": "blocked_guest",
            "score": None,
            "errors": [
                {
                    "stage": stage,
                    "reason": exc.reason,
                    "category": exc.category,
                    **({"details": exc.details} if exc.details is not None else {}),
                    "action": "Provide the listed guest app/asset/library or explicit protocol facts; no automatic installation or inferred success.",
                }
            ],
            "coverage": coverage,
            **baseline,
        }
    except Exception as exc:
        _record_progress_error(stage, exc, "failed")
        error = {"stage": stage, "exception": type(exc).__name__}
        error["action"] = (
            "Check screenshot capture and UI Automation in the owned guest interactive session; host desktop state is not a readiness condition."
            if stage == "guest_readiness"
            else "Check guest runtime mappings, app associations and the recorded stage; do not replace failure with a score."
        )
        if isinstance(exc, OSError):
            error["winerror"] = getattr(exc, "winerror", None)
            error["errno"] = exc.errno
        if isinstance(exc, ModuleNotFoundError):
            error["module"] = exc.name
        return {"status": "blocked_guest", "score": None, "errors": [error], "coverage": coverage, **baseline}
    finally:
        if environment is not None:
            environment.close()


def validate_case_entry(entry, domain, *, require_related_apps=True, retained=False):
    task_id = entry["case_id"]
    if domain == "microsoft_paint" and not retained:
        raise ResetFailure("paint_requires_retained_case")
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", task_id):
        raise ValueError("Unsafe case ID")
    relative = Path(entry["case_relative"])
    if relative.is_absolute() or ".." in relative.parts or relative.parts != ("examples", domain, task_id + ".json") and relative.parts != ("examples_noctxt", domain, task_id + ".json"):
        raise ValueError("Case path/ID/domain mismatch")
    if sha256(CASES / relative) != entry["case_sha256"]:
        raise ValueError("Original case identity mismatch")
    config = json.loads((CASES / relative).read_bytes())
    if config["id"] != task_id:
        raise ValueError("Original JSON ID mismatch")
    allowed_apps = ([domain], ["edge"]) if domain == "msedge" else ([domain],)
    if retained and domain == "libreoffice_calc":
        allowed_apps = ([domain], ["libreoffice-calc"], ["libreoffice calc"])
    if retained:

        def application_name(value):
            key = re.sub(r"[\s-]+", "_", value.strip().lower())
            return APPLICATIONS.get(key, key)

        related = config.get("related_apps")
        if isinstance(related, list) and len(related) == 1 and isinstance(related[0], str) and application_name(related[0]) == application_name(domain):
            allowed_apps = (related,)
    if require_related_apps and config.get("related_apps") not in allowed_apps:
        raise ResetFailure("related_apps_outside_reset_contract")
    return config


def atomic_result(path, result):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def close_case_processes(result, processes):
    result["application_lifecycle"] = APP_LIFECYCLE
    result["application_cleanup"] = "pending"
    result["process_cleanup_after"] = processes.close()
    result["application_cleanup"] = "closed_verified_app_and_helpers"
    preserved = getattr(processes, "preserved_applications", {})
    if preserved:
        result["preserved_preexisting_apps"] = list(preserved.values())
        result["application_cleanup_scope"] = "new_owned_apps_and_helpers"
    result["debug_state_preserved"] = bool(preserved)


def retained_application(domain):
    require_guest()
    import win32api

    if domain in {"libreoffice_calc", "windows_calc", "microsoft_paint"}:
        files = []
        paths = {"libreoffice_calc": calc_program_files, "windows_calc": calculator_program_files, "microsoft_paint": paint_program_files}[domain]()
        for path in paths:
            info = win32api.GetFileVersionInfo(str(path), "\\")
            ms, ls = info["FileVersionMS"], info["FileVersionLS"]
            files.append({"executable": str(path), "version": f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}", "exe_sha256": sha256(path)})
        primary = files[0]
        if domain == "windows_calc":
            actual = [item for item in files if Path(item["executable"]).name.casefold() in {"calculator.exe", "calculatorapp.exe"}]
            if len(actual) != 1:
                raise ResetFailure("calculator_registered_application_file_ambiguous")
            primary = actual[0]
        return {"application": domain, **primary, "program_files": files, "source": "retained_guest_live_version_probe"}
    files = []
    for executable in retained_program_files(domain):
        version = win32api.GetFileVersionInfo(str(executable), "\\")
        ms, ls = version["FileVersionMS"], version["FileVersionLS"]
        files.append({"executable": str(executable), "version": f"{ms >> 16}.{ms & 65535}.{ls >> 16}.{ls & 65535}", "exe_sha256": sha256(executable)})
    return {
        "application": domain,
        **files[0],
        "program_files": files,
        "source": "retained_guest_live_version_probe",
    }


def run_retained_case(spec, exchange, *, case_runner=run_case, processes_factory=GuestProcesses, application_probe=retained_application):
    """Run one prepared-guest case with the same mandatory app cleanup as a batch."""
    global EXCHANGE, SCRATCH, _CASE_PROGRESS
    require_guest()
    require_execution_support(spec["domain"], retained=True)
    if spec.get("reset_between_cases") or spec.get("verify_session_reuse"):
        raise ValueError("A retained single case does not capture or restore an application baseline")
    EXCHANGE = exchange
    SCRATCH = HOME / ("waa_retained_case_" + uuid.uuid4().hex)
    SCRATCH.mkdir(exist_ok=False)
    (SCRATCH / "temp").mkdir()
    os.environ["TEMP"] = os.environ["TMP"] = str(SCRATCH / "temp")
    original_cwd = Path.cwd()
    os.chdir(SCRATCH)
    processes = None
    result = {"status": "blocked_guest", "score": None, "application_lifecycle": APP_LIFECYCLE, "application_cleanup": "not_attempted"}
    applications = []
    previous_progress = _CASE_PROGRESS
    progress = _CASE_PROGRESS = CaseProgress(exchange, spec)
    progress.record("preparing", "running")
    try:
        configure_runtime(spec)
        config = validate_case_entry(spec, spec["domain"], retained=True)
        for relative, expected in spec["fsq_sources"].items():
            if sha256(Path(r"C:\fsq_source") / relative) != expected:
                raise ValueError("FSQ source changed")
        catalogue = Path(r"C:\fsq_source\fsq_agent\config\applications.windows.yaml")
        if spec.get("application_catalogue_sha256") and sha256(catalogue) != spec["application_catalogue_sha256"]:
            raise ValueError("Application catalogue changed")
        if spec["domain"] == "windows_calc":
            result["calculator_preparation"] = prepare_calculator(spec, exchange)
        processes = processes_factory(spec["domain"])
        applications = [application_probe(spec["domain"])]
        if getattr(processes, "generic", False) and {row["executable"].casefold() for row in applications[0]["program_files"]} != processes.app_images:
            raise ResetFailure("retained_application_identity_changed")
        fsq_home = HOME / ".fsq"
        if os.path.lexists(fsq_home):
            checked_tree(fsq_home)
            fsq_home.rename(SCRATCH / "previous-fsq-user-state")
        options = {"retained": True}
        if required_task_images(config):
            options["processes"] = processes
        result.update(case_runner(spec, **options))
    except Exception as error:
        progress.record(progress.data.get("phase", "preparing"), "failed", failure_stage="retained_case", error_type=type(error).__name__)
        result.update(
            status="blocked_guest",
            score=None,
            errors=[{"stage": "retained_case", "exception": type(error).__name__, "reason": "case_preparation_or_execution_failed"}],
        )
        if isinstance(error, ResetFailure):
            result["errors"][0].update(reason=str(error), details=error.details)
        if spec["domain"] == "windows_calc" and (exchange / "calculator-preparation.json").is_file():
            result["calculator_preparation"] = json.loads((exchange / "calculator-preparation.json").read_bytes())
            if result["calculator_preparation"].get("cleanup") == "failed":
                result["application_cleanup"] = "failed"
    finally:
        progress.record("cleanup", "running")
        try:
            if processes is not None:
                close_case_processes(result, processes)
            progress.record("cleanup", "completed" if processes is not None else "blocked", cleanup_status=result["application_cleanup"])
        except Exception as error:
            progress.record("cleanup", "failed", error_type=type(error).__name__)
            result.update(status="blocked_guest", score=None, cleanup_error=str(error) if isinstance(error, ResetFailure) else type(error).__name__)
            if isinstance(error, ResetFailure):
                result["cleanup_details"] = error.details
            elif isinstance(error, OSError):
                result["cleanup_details"] = reset_os_details(error)
            result["application_cleanup"] = "failed"
        result.update(
            domain=spec["domain"],
            id=spec["case_id"],
            case_sha256=spec["case_sha256"],
            sandbox_id=spec["sandbox_id"],
            request_id=spec.get("request_id"),
            session_mode=DEBUG_MODE,
            profile_data_preserved=True,
            scratch=str(SCRATCH),
            applications=result.get("applications", []) + applications,
        )
        os.chdir(original_cwd)
        progress.record(
            "finished",
            "completed" if result["status"] in {"scored", "diagnosed", "verified_reset"} else "blocked",
            outcome=result["status"],
            score=result.get("score"),
            fsq_exit_code=result.get("fsq_exit_code"),
        )
        result["execution_progress"] = progress.snapshot()
        try:
            atomic_result(exchange / "result.json", result)
        finally:
            _CASE_PROGRESS = previous_progress
    return result


def run_app_session(spec, exchange, *, baseline_factory=AppBaseline, processes_factory=GuestProcesses, case_runner=run_case):
    """One long-lived controller; no subprocess per case can become the controller."""
    global EXCHANGE, SCRATCH, _CASE_PROGRESS
    require_guest()
    reset_enabled = spec.get("reset_between_cases", False) or spec.get("verify_session_reuse", False)
    session_mode = spec.get("session_mode", RESET_MODE if reset_enabled else DEBUG_MODE)
    failure_status = "blocked_reset" if reset_enabled else "blocked_guest"
    failure_stage = "app_reset" if reset_enabled else "app_execution"
    if not spec.get("diagnose_applications"):
        require_execution_support(spec["domain"])
        if reset_enabled:
            reset_contract(spec["domain"])
    session_root = HOME / "waa_session"
    session_root.mkdir(exist_ok=False)
    runtime = session_root / "runtime"
    runtime.mkdir()
    SCRATCH = runtime
    configure_runtime(spec)
    import fsq_agent

    if Path(fsq_agent.__file__).resolve() != Path(r"C:\fsq_source\fsq_agent\__init__.py").resolve():
        raise ValueError("FSQ checkout identity mismatch")
    for relative, expected in spec["fsq_sources"].items():
        if sha256(Path(r"C:\fsq_source") / relative) != expected:
            raise ValueError("FSQ checkout changed")
    if len({c["case_id"] for c in spec["cases"]}) != len(spec["cases"]):
        raise ValueError("Duplicate case IDs")
    processes = None
    applications = []
    baseline = None
    active_entry = None
    original_cwd = Path.cwd()
    terminal = {"sandbox_id": spec["sandbox_id"], "request_id": spec.get("request_id"), "status": "completed", "session_mode": session_mode, "controller_pid": os.getpid()}
    case_configs = {}
    try:
        # Validate every immutable request before executing ANY task or bootstrap.
        for entry in spec["cases"]:
            case_configs[entry["case_id"]] = validate_case_entry(entry, spec["domain"], require_related_apps=not spec.get("diagnose_applications"))
            if entry["sandbox_id"] != spec["sandbox_id"]:
                raise ValueError("Case Sandbox ID mismatch")
            child = exchange / entry["case_id"]
            if is_reparse(child) or json.loads((child / "request.json").read_bytes()) != entry:
                raise ValueError("Case exchange/request identity mismatch")
        if spec["domain"] == "windows_calc" and not spec.get("diagnose_applications"):
            prepare_calculator(spec, exchange)
        processes = processes_factory(spec["domain"])
        if not spec.get("diagnose_applications"):
            if os.path.lexists(HOME / ".fsq"):
                raise ResetFailure("preexisting_fsq_home")
            check_guest_readiness(exchange / "session-readiness.png")
            if spec["domain"] == "windows_calc":
                applications.append(retained_application(spec["domain"]))
            if spec.get("bootstrap"):
                bootstrap = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", spec["bootstrap"]], cwd=runtime)
                if bootstrap.wait(timeout=600) != 0:
                    raise ResetFailure("guest_bootstrap_failed")
            if (exchange / "application-baseline.json").is_file():
                applications = [json.loads((exchange / "application-baseline.json").read_text(encoding="utf-8-sig"))]
            if spec["domain"] == "notepad" and (exchange / "notepad-deployment.json").is_file():
                applications.append(dict(json.loads((exchange / "notepad-deployment.json").read_text(encoding="utf-8-sig")), application="notepad"))
            if reset_enabled:
                processes.close()
                baseline = baseline_factory(spec["domain"], session_root / "baseline")
                terminal["baseline_id"] = baseline.identity
                atomic_result(
                    exchange / "baseline.json",
                    {
                        "baseline_id": baseline.identity,
                        "mode": RESET_MODE,
                        "domain": spec["domain"],
                        "captured_after_bootstrap": True,
                        "scope": getattr(baseline, "scope", {}),
                        "controller_pid": os.getpid(),
                    },
                )
        for index, entry in enumerate(spec["cases"]):
            active_entry = entry
            EXCHANGE = exchange / entry["case_id"]
            SCRATCH = session_root / entry["case_id"]
            SCRATCH.mkdir(exist_ok=False)
            temp = SCRATCH / "temp"
            temp.mkdir()
            os.environ["TEMP"] = os.environ["TMP"] = str(temp)
            os.chdir(SCRATCH)
            result = {
                "score": None,
                "status": failure_status,
                "reset": {"status": "failed" if reset_enabled else "not_requested", "baseline_id": baseline.identity if baseline else None, "mode": session_mode},
            }
            if spec["domain"] == "windows_calc" and (exchange / "calculator-preparation.json").is_file():
                result["calculator_preparation"] = json.loads((exchange / "calculator-preparation.json").read_bytes())
            stopped = False
            previous_progress = _CASE_PROGRESS
            progress = _CASE_PROGRESS = CaseProgress(EXCHANGE, dict(spec, **entry))
            progress.record("preparing", "running")
            try:
                if is_reparse(EXCHANGE) or json.loads((EXCHANGE / "request.json").read_bytes()) != entry:
                    raise ResetFailure("case_exchange_identity_changed")
                if reset_enabled and not spec.get("verify_session_reuse") and not spec.get("diagnose_applications"):
                    require_case_reset(validate_case_entry(entry, spec["domain"]))
                # This ordering is deliberate: close -> restore -> original case setup.
                stopped_pids = processes.close() if reset_enabled else []
                for app in applications:
                    for executable in app.get("program_files", [app]):
                        if sha256(Path(executable["executable"])) != executable["exe_sha256"]:
                            raise ResetFailure("application_executable_drift")
                if baseline:
                    result["reset"] = baseline.restore()
                if spec.get("verify_session_reuse"):
                    result.update(verify_reset_probe(spec, entry, baseline, SCRATCH))
                else:
                    result.update(case_runner(dict(spec, **entry), **({"processes": processes} if required_task_images(case_configs[entry["case_id"]]) else {})))
                result["process_cleanup_before"] = stopped_pids
                stopped = result["status"] in {"blocked_guest", "blocked_fsq", "blocked_reset", "cancelled"}
                if session_mode == DEBUG_MODE and not spec.get("diagnose_applications") and (result["status"] != "scored" or result.get("score") != 1 or result.get("fsq_exit_code", 0) != 0):
                    stopped = True
                    result["session_stop_reason"] = "debug_failure_preserved"
                if result["status"] == "cancelled":
                    result["session_stop_reason"] = "host_cancellation"
                if any(error.get("exception") in {"TimeoutExpired", "TimeoutError"} or "timeout" in error.get("reason", "").casefold() for error in result.get("errors", [])):
                    stopped = True
                    result["session_stop_reason"] = "guest_operation_timeout"
            except Exception as error:
                progress.record(progress.data.get("phase", "preparing"), "failed", failure_stage=failure_stage, error_type=type(error).__name__)
                result.update(
                    {
                        "status": failure_status,
                        "score": None,
                        "errors": [{"stage": failure_stage, "exception": type(error).__name__, "reason": str(error) if isinstance(error, ResetFailure) else "preparation_or_cleanup_failed"}],
                    }
                )
                if isinstance(error, ResetFailure):
                    result["errors"][0]["details"] = error.details
                elif isinstance(error, OSError):
                    result["errors"][0]["details"] = reset_os_details(error)
                stopped = True
            finally:
                progress.record("cleanup", "running")
                try:
                    close_case_processes(result, processes)
                    result["profile_data_preserved"] = not reset_enabled
                    if result["status"] == "verified_reset":
                        cleaned = result["process_cleanup_after"]
                        helper = result["probe_helper"]
                        if not any(record["pid"] == helper["pid"] and record["created"] == helper["created"] for record in cleaned):
                            raise ResetFailure("probe_helper_cleanup_unconfirmed")
                        if not any(record["image"].casefold() == result["probe_app_image"].casefold() for record in cleaned):
                            raise ResetFailure("probe_target_app_cleanup_unconfirmed")
                    fsq_home = HOME / ".fsq"
                    if os.path.lexists(fsq_home) and (reset_enabled or not stopped and index < len(spec["cases"]) - 1):
                        # No copy or recursive delete; retain private state only in this
                        # case's guest scratch. Next case starts a brand new .fsq.
                        checked_tree(fsq_home)
                        fsq_home.rename(SCRATCH / "fsq-user-state")
                    progress.record("cleanup", "completed", cleanup_status=result["application_cleanup"])
                except Exception as error:
                    progress.record("cleanup", "failed", error_type=type(error).__name__)
                    result.update({"status": failure_status, "score": None, "cleanup_error": str(error) if isinstance(error, ResetFailure) else type(error).__name__})
                    result["application_cleanup"] = "failed"
                    if isinstance(error, ResetFailure):
                        result["cleanup_details"] = error.details
                    elif isinstance(error, OSError):
                        result["cleanup_details"] = reset_os_details(error)
                    stopped = True
            result.update(
                {
                    "case_sha256": entry["case_sha256"],
                    "sandbox_id": spec["sandbox_id"],
                    "request_id": spec.get("request_id"),
                    "case_id": entry["case_id"],
                    "session_mode": session_mode,
                    "scratch": str(SCRATCH),
                    "applications": result.get("applications", []) + applications,
                    "controller_pid": os.getpid(),
                }
            )
            progress.record(
                "finished",
                "completed" if result["status"] in {"scored", "verified_reset", "diagnosed"} else "blocked",
                outcome=result["status"],
                score=result.get("score"),
                fsq_exit_code=result.get("fsq_exit_code"),
            )
            result["execution_progress"] = progress.snapshot()
            try:
                atomic_result(EXCHANGE / "result.json", result)
            finally:
                _CASE_PROGRESS = previous_progress
            if stopped:
                terminal.update({"status": "stopped", "reason": result.get("session_stop_reason", result["status"]), "stopped_case": entry["case_id"]})
                break
    except Exception as error:
        # No retry or restart: fail the app before any task if capture/bootstrap fails.
        terminal.update({"status": "stopped", "reason": failure_status, "exception": type(error).__name__})
        failed = active_entry or spec["cases"][0]
        failure_details = error.details if isinstance(error, ResetFailure) else reset_os_details(error) if isinstance(error, OSError) else {}
        if spec["domain"] == "windows_calc" and (exchange / "calculator-preparation.json").is_file():
            if json.loads((exchange / "calculator-preparation.json").read_bytes()).get("cleanup") == "failed":
                terminal["reason"] = "process_cleanup_failed"
        atomic_result(
            exchange / failed["case_id"] / "result.json",
            {
                "status": failure_status,
                "score": None,
                "reset": {"status": ("session_failed" if baseline else "baseline_capture_failed") if reset_enabled else "not_requested", "baseline_id": baseline.identity if baseline else None},
                "case_sha256": failed["case_sha256"],
                "sandbox_id": spec["sandbox_id"],
                "request_id": spec.get("request_id"),
                "session_mode": session_mode,
                "errors": [
                    {
                        "stage": "app_baseline" if reset_enabled else "app_preparation",
                        "exception": type(error).__name__,
                        "reason": str(error) if isinstance(error, ResetFailure) else "session_preparation_failed",
                        "details": failure_details,
                    }
                ],
                **(
                    {"calculator_preparation": json.loads((exchange / "calculator-preparation.json").read_bytes())}
                    if spec["domain"] == "windows_calc" and (exchange / "calculator-preparation.json").is_file()
                    else {}
                ),
            },
        )
    finally:
        # Failure here is explicit; the host will stop the VM, never run another case.
        try:
            if processes is not None:
                processes.close()
                terminal["application_cleanup"] = "closed_verified_app_and_helpers"
            else:
                terminal["application_cleanup"] = "not_attempted"
        except Exception as error:
            terminal.update({"status": "stopped", "reason": "process_cleanup_failed", "exception": type(error).__name__})
            terminal["application_cleanup"] = "failed"
        os.chdir(original_cwd)
        atomic_result(exchange / "session-result.json", terminal)
    return terminal


def verify_reset_probe(spec, entry, baseline, scratch):
    """Provider-free mutation in real reset roots. Never invokes the original task."""
    if baseline is None:
        raise ResetFailure("missing_probe_baseline")
    before = baseline.files.manifest()
    if before != baseline.files.records:
        raise ResetFailure("probe_previous_case_leaked")
    marker = HOME / "Documents" / "waa-session-reset-probe.txt"
    marker.write_text(entry["case_id"], encoding="utf-8")
    profile = reset_contract(spec["domain"])["profile"]
    if profile:
        preferences = HOME / profile / "Default" / "Preferences"
        preferences.parent.mkdir(parents=True, exist_ok=True)
        preferences.write_text(json.dumps({"waa_reset_probe": entry["case_id"]}), encoding="utf-8")
    mutated = before != baseline.files.manifest()
    domain = spec["domain"]
    if domain == "notepad":
        executable = Path(os.environ["SystemRoot"]) / "System32/notepad.exe"
        command = [str(executable), str(marker)]
    else:
        executable = (
            Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe" if domain == "chrome" else Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
        )
        command = [str(executable), "--user-data-dir=" + str(HOME / profile), "--no-first-run", "--no-default-browser-check", "about:blank"]
    if not executable.is_file():
        raise ResetFailure("probe_app_executable_missing")
    application = subprocess.Popen(command, cwd=scratch)
    time.sleep(3)
    # A known guest runtime helper must be closed without killing this controller.
    helper = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(300)"], cwd=scratch)
    import psutil

    helper_identity = {"pid": helper.pid, "created": psutil.Process(helper.pid).create_time(), "image": psutil.Process(helper.pid).exe()}
    return {
        "status": "verified_reset",
        "score": None,
        "probe_helper": helper_identity,
        "task_executed": False,
        "baseline_id": baseline.identity,
        "probe_clean_before": True,
        "probe_mutated": mutated,
        "probe_app_launcher_pid": application.pid,
        "probe_app_image": str(executable),
        "guest_readiness": check_guest_readiness(EXCHANGE / "guest-readiness.png"),
    }


def main():
    global CONTROL_EXCHANGE, SCRATCH
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--sandbox-id", required=True, help="Current session ID supplied independently by the host controller")
    parser.add_argument("--retained-case", action="store_true", help="One prepared-guest case; closes the app after scoring, not the Sandbox")
    parser.add_argument("--stop-automation", action="store_true", help="Stop only nonce-bound, identity-verified task automation")
    parser.add_argument("--stop-attempt-id", help="Fresh host nonce for this individual automation stop acknowledgement")
    args = parser.parse_args()
    require_guest()
    if args.stop_automation and not args.stop_attempt_id:
        raise ValueError("An explicit stop attempt ID is required")
    if args.retained_case:
        if args.request.name != "request.json" or not re.fullmatch(r"C:\\waa_(?:chrome_single|eval_case)_[a-f0-9]{8}", str(args.request.parent), re.IGNORECASE):
            raise ValueError("Only an explicitly mapped retained-case exchange is accepted")
    else:
        if args.request != EXCHANGE / "request.json":
            raise ValueError("Only owned guest exchange request accepted")
    spec = load_bound_request(args.request, args.sandbox_id)
    CONTROL_EXCHANGE = args.request.parent
    if spec.get("runtime_python_sha256") and sha256(Path(sys.executable)) != spec["runtime_python_sha256"]:
        raise ValueError("Prepared guest Python identity differs from the current host request")
    if not args.stop_automation and spec.get("config_snapshot_sha256") and sha256(Path(r"C:\fsq_config\config.yaml")) != spec["config_snapshot_sha256"]:
        raise ValueError("Prepared guest Provider snapshot differs from the current host request")
    if args.stop_automation:
        SCRATCH = HOME / ("waa_automation_stop_" + uuid.uuid4().hex)
        SCRATCH.mkdir()
        configure_runtime(spec)
        stop_automation(spec, CONTROL_EXCHANGE, attempt_id=args.stop_attempt_id)
    elif args.retained_case:
        run_retained_case(spec, args.request.parent)
    else:
        run_app_session(spec, EXCHANGE)


if __name__ == "__main__":
    main()
