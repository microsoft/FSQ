# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import json
import sys
import webbrowser
from datetime import UTC, datetime
from enum import IntEnum
from importlib import metadata as importlib_metadata
from math import isfinite
from pathlib import Path
from typing import Any, Literal

import click
from pydantic import ValidationError

from fsq_agent.adapters.control_plane import ControlPlaneServerOptions, run_control_plane
from fsq_agent.application import (
    ApplicationError,
    ApplicationErrorCategory,
    ApplicationErrorCode,
    CaseFormatBatchRequest,
    CaseFormatRequest,
    CodingAgentInstallRequest,
    DoctorRequest,
    ExportRunReportRequest,
    GenerateRunHtmlRequest,
    KnowledgeCheckRequest,
    ListRunsRequest,
    QuickTestContextRequest,
    QuickTestPrepareRequest,
    QuickTestSuiteReplayRequest,
    QuickTestVerifyOnSaveResult,
    ReadRunLogsRequest,
    ShowRunRequest,
    attempt_guarded_single_round_repair,
    build_quick_test_error_diagnosis,
    build_quick_test_run_diagnosis,
    check_knowledge,
    complete_github_configuration,
    configure_azure_openai,
    configure_deepseek,
    configure_github_copilot_from_gh,
    configure_google_gemini,
    configure_kimi,
    configure_openai,
    delete_runtime_secret,
    diagnose_host,
    discover_quick_test_suite_cases,
    event_record,
    export_run_report,
    format_case,
    format_cases,
    generate_run_html,
    get_quick_test_context,
    install_coding_agent,
    list_deepseek_models,
    list_google_gemini_models,
    list_kimi_models,
    list_openai_models,
    list_runs,
    list_runtime_secrets,
    normalize_application_error,
    promote_recorded_quick_test_candidate,
    provider_status,
    read_run_logs,
    replay_quick_test_suite,
    request_github_device_code,
    resolve_explicit_save_destination,
    result_record,
    run_quick_test,
    run_recorded_case_static_check,
    set_runtime_secret,
    show_run,
)
from fsq_agent.case_dsl import format_inherited_lifecycle_comment, is_fsq_case_file
from fsq_agent.config import load_project_config, resolve_run_store_root
from fsq_agent.execution import resolve_effective_isolation
from fsq_agent.models import ConfigurationError, ExternalPopupSettings

from ._composition import create_case_agent
from ._osc import emit_osc_7501
from ._quick_test_spec import load_quick_test_spec, merge_quick_test_replay_inputs, merge_quick_test_run_inputs
from ._sandbox_cli import make_sandbox_group
from ._timeline import RichTimelineProgress
from ._windows_sandbox import (
    SandboxCommandSpec,
    SandboxExecutionOutcome,
    describe_windows_exit_code,
    ensure_sandbox_platform_supported,
    execute_in_windows_sandbox,
    extract_safe_stderr_exception_type,
    reconcile_managed_windows_sandbox,
    resolve_wsb_effective_app,
)

PLATFORMS = click.Choice(["android", "web", "windows", "macos", "ios"])
SANDBOX_BACKENDS = click.Choice(["wsb"], case_sensitive=False)
OUTPUTS = click.Choice(["human", "json", "jsonl"])
RUN_STATUSES = click.Choice(["preparing", "running", "finalizing", "success", "failed", "inconclusive", "cancelled", "error", "interrupted"])


class ExitCode(IntEnum):
    SUCCESS = 0
    CASE_FAILED = 1
    USAGE = 2
    CONFIGURATION = 3
    UNAVAILABLE = 4
    INTERNAL = 5
    INTERRUPTED = 130


_VALID_CLI_EXIT_CODES: frozenset[int] = frozenset(int(code) for code in ExitCode)
_EXIT_CODE_LABELS: dict[int, str] = {
    int(ExitCode.SUCCESS): "success",
    int(ExitCode.CASE_FAILED): "case_failed",
    int(ExitCode.USAGE): "usage",
    int(ExitCode.CONFIGURATION): "configuration",
    int(ExitCode.UNAVAILABLE): "unavailable",
    int(ExitCode.INTERNAL): "internal",
    int(ExitCode.INTERRUPTED): "interrupted",
}


def _normalize_cli_exit_code(exit_code: int, fallback: ExitCode) -> int:
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code in _VALID_CLI_EXIT_CODES:
        return exit_code
    return int(fallback)


def _exit_code_label(exit_code: int) -> str:
    return _EXIT_CODE_LABELS.get(exit_code, "error")


def _configure_standard_streams_utf8() -> None:
    from contextlib import suppress

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with suppress(Exception):
                reconfigure(encoding="utf-8", errors="replace")


def _safe_echo(message: object, *, err: bool = False) -> None:
    try:
        click.echo(message, err=err)
    except UnicodeEncodeError:
        stream = sys.stderr if err else sys.stdout
        encoding = getattr(stream, "encoding", None) or "ascii"
        safe_text = str(message).encode(encoding, errors="replace").decode(encoding, errors="replace")
        click.echo(safe_text, err=err)


def _echo_json(payload: object, *, indent: int | None = None, default: Any = None, err: bool = False) -> None:
    text = json.dumps(payload, indent=indent, ensure_ascii=False, default=default)
    try:
        click.echo(text, err=err)
    except UnicodeEncodeError:
        click.echo(json.dumps(payload, indent=indent, ensure_ascii=True, default=default), err=err)


class ProtocolGroup(click.Group):
    def main(self, args=None, prog_name=None, complete_var=None, standalone_mode=True, **extra):
        _configure_standard_streams_utf8()
        invocation_args = list(args) if args is not None else sys.argv[1:]
        extra_obj = extra.get("obj")
        if isinstance(extra_obj, dict):
            extra_obj.setdefault("_invocation_args", invocation_args)
        else:
            extra["obj"] = {"_invocation_args": invocation_args}
        try:
            result = super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                **extra,
            )
        except (KeyboardInterrupt, click.Abort) as exc:
            if standalone_mode:
                raise SystemExit(ExitCode.INTERRUPTED) from exc
            raise click.exceptions.Exit(ExitCode.INTERRUPTED) from exc
        except click.ClickException as exc:
            output = _requested_output(invocation_args)
            if output == "human":
                if standalone_mode:
                    exc.show()
                    raise SystemExit(exc.exit_code) from exc
                raise
            error = ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=exc.format_message(),
                action="Run the command with --help and correct its arguments.",
            )
            op = _requested_operation(invocation_args)
            _echo_json(_error_record_with_diagnosis(error, operation=op))
            if standalone_mode:
                raise SystemExit(ExitCode.USAGE) from exc
            raise click.exceptions.Exit(ExitCode.USAGE) from exc
        except ValidationError as exc:
            error = ApplicationError(
                code=ApplicationErrorCode.CASE_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message="Command arguments are invalid.",
                action="Check the documented argument limits and required fields.",
                details={"fields": [".".join(str(part) for part in item["loc"]) for item in exc.errors(include_input=False)]},
            )
            return _top_level_error(error, _requested_output(invocation_args), _requested_operation(invocation_args), standalone_mode)
        except ApplicationError as exc:
            return _top_level_error(
                exc,
                _requested_output(invocation_args),
                _requested_operation(invocation_args),
                standalone_mode,
            )
        except Exception as exc:  # noqa: BLE001 - outermost transport boundary.
            return _top_level_error(
                normalize_application_error(exc),
                _requested_output(invocation_args),
                _requested_operation(invocation_args),
                standalone_mode,
            )
        else:
            return _finish_invocation(result, standalone_mode)


def _case_exit_code(status: str) -> ExitCode:
    if status == "cancelled":
        return ExitCode.INTERRUPTED
    if status == "error":
        return ExitCode.INTERNAL
    return ExitCode.CASE_FAILED


def _requested_output(args: list[str] | None) -> str:
    values = args or []
    if "--json" in values and "format" in values:
        return "json"
    if "--json" in values and _requested_operation(values) in {"knowledge.check", "sandbox.status", "sandbox.stop"}:
        return "json"
    for index, value in enumerate(values):
        if value == "--output" and index + 1 < len(values):
            return values[index + 1] if values[index + 1] in {"human", "json", "jsonl"} else "human"
        if value.startswith("--output="):
            output = value.partition("=")[2]
            return output if output in {"human", "json", "jsonl"} else "human"
        if not value.startswith("-"):
            break
    return "human"


def _requested_operation(args: list[str] | None) -> str:
    values = args or []
    positional: list[str] = []
    skip_next = False
    for value in values:
        if skip_next:
            skip_next = False
            continue
        if value == "--output":
            skip_next = True
            continue
        if value.startswith("-"):
            continue
        positional.append(value)
    if not positional:
        return "fsq"
    if positional[0] in {"case", "knowledge", "providers", "runs", "quick-test", "sandbox", "secrets"} and len(positional) > 1:
        return ".".join(positional[:2])
    return positional[0]


def _finish_invocation(result: object, standalone_mode: bool) -> object:
    if standalone_mode and isinstance(result, int) and result != 0:
        raise SystemExit(result)
    return result


def _error_record_with_diagnosis(error: ApplicationError, *, operation: str) -> dict[str, object]:
    record = error.to_record(operation=operation)
    if operation in {"quick-test.run", "quick-test.replay", "case.create", "case.test"}:
        record["diagnosis"] = build_quick_test_error_diagnosis(error).model_dump(mode="json")
    return record


def _top_level_error(error: ApplicationError, output: str, operation: str, standalone_mode: bool) -> None:
    exit_code = int(_error_exit_code(error))
    if output == "human":
        _emit_human_error(error, exit_code)
    else:
        _echo_json(_error_record_with_diagnosis(error, operation=operation), default=str)
    if standalone_mode:
        raise SystemExit(exit_code) from error
    raise click.exceptions.Exit(exit_code) from error


def _distribution_version() -> str:
    try:
        return importlib_metadata.version("fsq-agent")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def _emit_version(context: click.Context, _param: click.Parameter, value: bool) -> None:
    if not value or context.resilient_parsing:
        return
    resolved_version = _distribution_version()
    invocation_args = context.obj.get("_invocation_args") if isinstance(context.obj, dict) else None
    output = _requested_output(invocation_args if isinstance(invocation_args, list) else sys.argv[1:])
    if output == "human":
        prog_name = context.info_name or "fsq"
        _safe_echo(f"{prog_name} {resolved_version}")
    else:
        _echo_json(
            result_record({"version": resolved_version}, operation="version", status="success"),
            default=str,
        )
    context.exit(ExitCode.SUCCESS)


@click.group(cls=ProtocolGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--version",
    "-V",
    is_flag=True,
    is_eager=True,
    expose_value=False,
    callback=_emit_version,
    help="Show the installed FSQ version and exit.",
)
@click.option("--output", "output_format", type=OUTPUTS, default="human", show_default=True, help="Select human, JSON, or JSONL output format.")
@click.option("--non-interactive", is_flag=True, default=False, help="Reject flows that require terminal prompts or interactive sign-in.")
@click.pass_context
def main(context: click.Context, output_format: str, non_interactive: bool) -> None:
    """FSQ automated UI testing CLI."""
    context.ensure_object(dict)
    context.obj.update(output=output_format, non_interactive=non_interactive)


@main.command()
@click.option("--agent", type=click.Choice(["skill"]), required=True, help="Install the project-local host-neutral FSQ Agent Skill.")
@click.option("--no-overwrite", is_flag=True, default=False, help="Skip existing managed files.")
@click.pass_context
def init(context: click.Context, agent: str, no_overwrite: bool) -> None:
    """Install the FSQ Coding Agent Skill in the current directory."""
    result = install_coding_agent(CodingAgentInstallRequest(project_directory=Path.cwd(), agent=agent, no_overwrite=no_overwrite))
    if context.obj["output"] == "human":
        click.echo(f"Coding Agent {result.agent}: {result.project_directory}")
        for item in result.files:
            click.echo(f"{item.status}: {item.path}")
            if item.backup_path is not None:
                click.echo(f"backup: {item.backup_path}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@main.command()
@click.option("--platform", type=PLATFORMS, default=None, help="Diagnose a single platform.")
@click.option("--sandbox", type=SANDBOX_BACKENDS, default=None, help="Include read-only sandbox backend readiness checks (for example: wsb).")
@click.pass_context
def doctor(context: click.Context, platform: str | None, sandbox: str | None) -> None:
    """Diagnose readiness; with --sandbox wsb, also reconcile expired FSQ-managed state."""
    normalized_sandbox = sandbox.lower() if sandbox is not None else None
    maintenance_warning = reconcile_managed_windows_sandbox() if normalized_sandbox == "wsb" and platform in {None, "windows"} else None
    result = diagnose_host(DoctorRequest(platform=platform, sandbox=normalized_sandbox))  # type: ignore[arg-type]
    if maintenance_warning is not None:
        result = result.model_copy(update={"warnings": (*result.warnings, maintenance_warning)})
    if context.obj["output"] == "human":
        _render_doctor(result)
    else:
        _emit_terminal(context, result.model_dump(mode="json"))
    if result.status == "unavailable":
        raise click.exceptions.Exit(ExitCode.UNAVAILABLE)


@main.group(name="case")
def case_group() -> None:
    """Create, run, and format FSQ Cases."""


@main.group(name="quick-test")
def quick_test_group() -> None:
    """Run standalone Explore and Strict verification without an HTTP service."""


@quick_test_group.command(name="context")
@click.option("--platform", type=PLATFORMS, required=True, help="Target platform to inspect.")
@click.option("--target-id", default=None, help="Exact Android serial, iOS UDID, or Web browser channel.")
@click.option("--sandbox", type=SANDBOX_BACKENDS, default=None, help="Include read-only sandbox backend readiness checks (wsb: --platform windows only).")
@click.pass_context
def quick_test_context(context: click.Context, platform: str, target_id: str | None, sandbox: str | None) -> None:
    """Discover Quick Test readiness and available targets without executing a test."""
    normalized_sandbox = sandbox.lower() if sandbox is not None else None
    ensure_sandbox_platform_supported(sandbox=normalized_sandbox, platform=platform)  # type: ignore[arg-type]
    result = get_quick_test_context(QuickTestContextRequest(platform=platform, target_id=target_id, sandbox=normalized_sandbox))  # type: ignore[arg-type]
    _emit_terminal(context, result.model_dump(mode="json"))
    if not result.can_start:
        raise click.exceptions.Exit(ExitCode.UNAVAILABLE)


@quick_test_group.command(name="run")
@click.option("--platform", type=PLATFORMS, default=None, help="Target platform for execution (required unless provided in --spec).")
@click.option("--goal", default=None, help="Natural-language goal and expected outcome to verify (required unless provided in --spec).")
@click.option("--app", default=None, help="Explicit application target: Windows preset ID, package/bundle ID, or executable path (not valid on Web).")
@click.option("--target-id", default=None, help="Exact Android serial, iOS UDID, or Web browser channel.")
@click.option("--url", default=None, help="Exact HTTP(S) starting address (Web only).")
@click.option("--sandbox", type=SANDBOX_BACKENDS, default=None, help="Run inside an isolated sandbox backend (wsb: --platform windows only).")
@click.option(
    "--secret-env",
    "secret_envs",
    multiple=True,
    metavar="NAME",
    help="Allowlisted runtime secret environment variable name (repeatable; pass only NAME, never KEY=VALUE).",
)
@click.option(
    "--save",
    "save_case",
    is_flag=False,
    flag_value="__AUTO__",
    default=None,
    metavar="[MODULE/SLUG|PATH]",
    help="Save passing recorded Case to fsq-tests/<platform>/<module>/<slug>.fsq.yaml (bare --save derives module/slug via AI).",
)
@click.option("--allow-shell-hooks", is_flag=True, default=False, help="Authorize runShell lifecycle hooks on host direct execution (enabled by default in WSB guest).")
@click.option("--static-check/--no-static-check", "static_check", default=True, help="Run Stage A static hygiene warnings before saving (hard errors are always enforced).")
@click.option("--verify-on-save", is_flag=True, default=False, help="Run cold strict replay verification on the recorded candidate before saving to your repo.")
@click.option("--auto-repair", is_flag=True, default=False, help="On cold replay failure, run one guarded action-path repair and re-verify before saving (implies --verify-on-save).")
@click.option("--spec", "spec_source", default=None, metavar="-|FILE", help="Structured QuickTestSpec JSON or YAML file path, or '-' to read from stdin.")
@click.pass_context
def quick_test_run(
    context: click.Context,
    platform: str | None,
    goal: str | None,
    app: str | None,
    target_id: str | None,
    url: str | None,
    sandbox: str | None,
    secret_envs: tuple[str, ...],
    save_case: str | None,
    spec_source: str | None,
    allow_shell_hooks: bool = False,
    static_check: bool = True,
    verify_on_save: bool = False,
    auto_repair: bool = False,
) -> None:
    """Execute one Explore goal and optionally save its passing recording."""
    creating = _context_operation(context) == "case.create"

    progress = _execution_progress(context)

    cwd = Path.cwd()
    parsed_spec = None
    if spec_source is not None:
        try:
            parsed_spec = load_quick_test_spec(spec_source, current_directory=cwd)
        except ApplicationError as error:
            _application_error(context, error)

    try:
        project_cfg = load_project_config(cwd)
    except Exception as error:  # noqa: BLE001 -- invalid fsq.yaml fails fast with configuration exit code.
        _application_error(context, normalize_application_error(error))

    cli_save_case: str | bool | None = True if save_case == "__AUTO__" else False if creating and save_case == "false" else save_case
    try:
        merged = merge_quick_test_run_inputs(
            spec=parsed_spec,
            platform=platform,
            goal=goal,
            app=app,
            target_id=target_id,
            url=url,
            sandbox=sandbox,
            save_case=cli_save_case,
            project_config=project_cfg,
            secret_envs=secret_envs,
        )
    except ApplicationError as error:
        _application_error(context, error)

    resolved_platform = str(merged["platform"])
    resolved_goal = str(merged["goal"])
    resolved_app = merged["app"] if isinstance(merged["app"], str) else None
    resolved_target_id = merged["target_id"] if isinstance(merged["target_id"], str) else None
    resolved_url = merged["url"] if isinstance(merged["url"], str) else None
    resolved_launch_args: list[str] = list(merged.get("launch_args") or [])  # type: ignore[arg-type]
    resolved_window_title_re = merged["window_title_re"] if isinstance(merged.get("window_title_re"), str) else None
    resolved_external_popups = merged["external_popups"] if isinstance(merged.get("external_popups"), ExternalPopupSettings) else None
    resolved_secret_env: list[str] = list(merged.get("secret_env") or [])  # type: ignore[arg-type]
    resolved_save_case: str | bool | None = merged["save_case"]  # type: ignore[assignment]
    if creating and resolved_save_case is None:
        resolved_save_case = True
    normalized_sandbox = merged["sandbox_backend"] if isinstance(merged["sandbox_backend"], str) else None
    sandbox_spec = merged["sandbox_spec"]

    effective_verify_on_save = verify_on_save or auto_repair
    request = QuickTestPrepareRequest(
        platform=resolved_platform,
        goal=resolved_goal,
        app=resolved_app,
        target_id=resolved_target_id,
        url=resolved_url,
        launch_args=resolved_launch_args,
        window_title_re=resolved_window_title_re,
        external_popups=resolved_external_popups,
        secret_env=resolved_secret_env,
        project_directory=cwd,
        save_case=resolved_save_case,
        allow_shell_hooks=True if allow_shell_hooks else None,
        static_check=static_check,
        verify_on_save=effective_verify_on_save,
        auto_repair=auto_repair,
    )
    project_root = project_cfg.root_dir if project_cfg is not None else cwd
    _emit_human_lifecycle_notice(context, platform=resolved_platform, project_cfg=project_cfg)

    if normalized_sandbox == "wsb":
        try:
            ensure_sandbox_platform_supported(sandbox=normalized_sandbox, platform=resolved_platform)  # type: ignore[arg-type]
            if isinstance(request.save_case, str):
                try:
                    resolve_explicit_save_destination(save_spec=request.save_case, project_root=project_root, platform=request.platform)
                except (ConfigurationError, ValueError) as error:
                    raise ApplicationError(
                        code=ApplicationErrorCode.CASE_INVALID,
                        category=ApplicationErrorCategory.REQUEST_VALIDATION,
                        message=str(error),
                        action="Provide --save as <module>/<slug> or a project-relative *.fsq.yaml path.",
                    ) from None
            effective_app, app_source = resolve_wsb_effective_app(resolved_app=resolved_app, project_cfg=project_cfg)
            progress.start()
            outcome = execute_in_windows_sandbox(
                SandboxCommandSpec(
                    kind="case_create" if creating else "quick_test_run",
                    current_directory=cwd,
                    project_root=project_root,
                    output_format=context.obj["output"],
                    non_interactive=context.obj["non_interactive"],
                    goal=resolved_goal,
                    app=effective_app,
                    app_source=app_source,
                    target_id=resolved_target_id,
                    url=resolved_url,
                    launch_args=tuple(resolved_launch_args),
                    window_title_re=resolved_window_title_re,
                    external_popups=resolved_external_popups,
                    secret_env=tuple(resolved_secret_env),
                    save_case=request.save_case,
                    static_check=request.static_check,
                    verify_on_save=request.verify_on_save,
                    auto_repair=request.auto_repair,
                    sandbox_spec=sandbox_spec,  # type: ignore[arg-type]
                    cli_wsb=True,
                ),
                event_callback=progress,
            )
            outcome = _apply_host_sandbox_post_recording(
                outcome=outcome,
                platform=resolved_platform,
                goal=resolved_goal,
                save_case=request.save_case,
                static_check=request.static_check,
                verify_on_save=request.verify_on_save,
                auto_repair=request.auto_repair,
                current_directory=cwd,
                project_root=project_root,
                output_format=context.obj["output"],
                non_interactive=context.obj["non_interactive"],
                effective_app=effective_app,
                app_source=app_source,
                target_id=resolved_target_id,
                url=resolved_url,
                launch_args=tuple(resolved_launch_args),
                window_title_re=resolved_window_title_re,
                external_popups=resolved_external_popups,
                secret_env=tuple(resolved_secret_env),
                sandbox_spec=sandbox_spec,
                event_callback=progress,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            progress.finish(ok=False)
            _application_error(
                context, ApplicationError(code=ApplicationErrorCode.RUN_CANCELLED, category=ApplicationErrorCategory.INTERNAL, message="Quick Test interrupted before a terminal result was available.")
            )
        except click.exceptions.Exit:
            progress.finish(ok=False)
            raise
        except ApplicationError as error:
            progress.finish(ok=False)
            _application_error(context, error)
        except Exception as error:  # noqa: BLE001 -- normalize transport failures without leaking details.
            progress.finish(ok=False)
            _application_error(context, normalize_application_error(error))
        progress.finish(ok=outcome.exit_code == 0)
        wsb_payload = outcome.terminal_record.get("result") if isinstance(outcome.terminal_record, dict) else None
        try:
            _emit_sandbox_outcome(context, outcome)
        finally:
            if isinstance(wsb_payload, dict):
                _emit_human_case_create_post_notes(context, wsb_payload, verify_on_save_requested=effective_verify_on_save)
        return

    def check_cancelled():
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError

    try:
        progress.start()
        result = asyncio.run(run_quick_test(request, agent_factory=create_case_agent, event_sink=progress, check_cancelled=check_cancelled))
        verify_res = getattr(result, "verify_on_save", None)
        verify_ok = verify_res is None or getattr(verify_res, "status", None) in {"success", "skipped"}
        run_ok = result.status == "success" and getattr(result, "save_case_outcome", None) not in {"conflict", "naming_failed", "failed"} and verify_ok
        progress.finish(ok=run_ok)
        result_payload = result.model_dump(mode="json")
        _emit_terminal(context, result_payload)
        _emit_human_case_create_post_notes(context, result_payload, verify_on_save_requested=effective_verify_on_save)
    except (KeyboardInterrupt, asyncio.CancelledError):
        progress.finish(ok=False)
        _application_error(
            context, ApplicationError(code=ApplicationErrorCode.RUN_CANCELLED, category=ApplicationErrorCategory.INTERNAL, message="Quick Test interrupted before a terminal result was available.")
        )
    except ApplicationError as error:
        progress.finish(ok=False)
        _application_error(context, error)
    except Exception as error:  # noqa: BLE001 -- normalize transport failures without leaking details.
        progress.finish(ok=False)
        _application_error(context, normalize_application_error(error))
    if result.status != "success":
        raise click.exceptions.Exit(_case_exit_code(result.status))
    if getattr(result, "save_case_outcome", None) in {"conflict", "naming_failed", "failed"}:
        raise click.exceptions.Exit(ExitCode.CASE_FAILED)
    verify_res = getattr(result, "verify_on_save", None)
    if verify_res is not None and getattr(verify_res, "status", None) not in {"success", "skipped"}:
        raise click.exceptions.Exit(_case_exit_code(str(verify_res.status)))


def _apply_host_sandbox_save_promotion(
    *,
    outcome: SandboxExecutionOutcome,
    platform: str,
    goal: str,
    save_case: str | bool,
    project_root: Path,
) -> SandboxExecutionOutcome:
    record = outcome.terminal_record
    if not isinstance(record, dict) or record.get("type") != "result":
        return outcome
    payload = record.get("result")
    if not isinstance(payload, dict):
        return outcome
    status = str(payload.get("status") or "error")
    recording_draft = payload.get("recording_draft") if isinstance(payload.get("recording_draft"), bool) else None
    candidate = outcome.recovered_candidate
    saved_path, save_outcome, save_warnings = promote_recorded_quick_test_candidate(
        platform=platform,
        goal=goal,
        status=status,
        candidate_path=candidate.path if candidate is not None else None,
        recording_draft=recording_draft,
        save_case=save_case,
        project_root=project_root,
        publication_bytes=candidate.publication_bytes if candidate is not None else None,
        expected_candidate_sha256=candidate.sha256 if candidate is not None else None,
    )

    updated_payload = dict(payload)
    updated_payload["saved_case_path"] = str(saved_path) if saved_path is not None else None
    updated_payload["save_case_outcome"] = save_outcome
    existing_warnings = list(updated_payload.get("warnings") or []) if isinstance(updated_payload.get("warnings"), list) else []
    updated_payload["warnings"] = [*existing_warnings, *save_warnings]
    if save_outcome in {"conflict", "naming_failed", "failed"} and updated_payload.get("diagnosis") is None:
        diag = build_quick_test_run_diagnosis(
            status=status,
            summary=str(updated_payload.get("summary") or "Quick Test Case save failed."),
            save_case_outcome=save_outcome,
            repro_case_path=Path(updated_payload["candidate_case_path"]) if isinstance(updated_payload.get("candidate_case_path"), str) else None,
            report_path=Path(updated_payload["report_path"]) if isinstance(updated_payload.get("report_path"), str) else None,
            warnings=updated_payload["warnings"],
        )
        updated_payload["diagnosis"] = diag.model_dump(mode="json") if diag is not None else None
    updated_record = dict(record)
    updated_record["result"] = updated_payload
    updated_record["warnings"] = updated_payload["warnings"]
    effective_exit = outcome.exit_code
    if save_outcome in {"conflict", "naming_failed", "failed"}:
        updated_record["status"] = "failed"
        if effective_exit == 0:
            effective_exit = int(ExitCode.CASE_FAILED)
    return SandboxExecutionOutcome(
        exit_code=effective_exit,
        terminal_record=updated_record,
        stderr_text=outcome.stderr_text,
        recovered_candidate=candidate,
    )


_VALID_VERIFY_ON_SAVE_STATUSES = {"success", "failed", "inconclusive", "cancelled", "error", "skipped"}


def _build_sandbox_verify_on_save_result(
    replay_outcome: SandboxExecutionOutcome,
    *,
    saved_path: Path,
) -> QuickTestVerifyOnSaveResult:
    record = replay_outcome.terminal_record
    if not isinstance(record, dict) or record.get("type") not in {"result", "error"}:
        return QuickTestVerifyOnSaveResult(
            status="error",
            summary="Windows Sandbox verify-on-save replay ended without a structured FSQ terminal record.",
            case_path=saved_path,
            warnings=[ApplicationErrorCode.INTERNAL_ERROR.value],
        )
    if record.get("type") == "error":
        err = record.get("error") if isinstance(record.get("error"), dict) else {}
        code = str(err.get("code") or ApplicationErrorCode.INTERNAL_ERROR.value)
        message = str(err.get("message") or "Windows Sandbox verify-on-save replay failed.")
        return QuickTestVerifyOnSaveResult(
            status="error",
            summary=message,
            case_path=saved_path,
            warnings=[code],
        )
    payload = record.get("result")
    if not isinstance(payload, dict):
        return QuickTestVerifyOnSaveResult(
            status="error",
            summary="Windows Sandbox verify-on-save replay returned an invalid result payload.",
            case_path=saved_path,
            warnings=[ApplicationErrorCode.INTERNAL_ERROR.value],
        )
    cases = payload.get("cases")
    case_item = cases[0] if isinstance(cases, list) and cases and isinstance(cases[0], dict) else payload
    raw_status = str(case_item.get("status") or payload.get("status") or "error")
    verify_status = raw_status if raw_status in _VALID_VERIFY_ON_SAVE_STATUSES else "error"
    summary_raw = case_item.get("summary") or payload.get("summary")
    summary = str(summary_raw) if isinstance(summary_raw, str) and summary_raw.strip() else f"Cold strict replay finished with status {verify_status}."
    warnings: list[str] = []
    for source in (case_item.get("warnings"), payload.get("warnings")):
        if isinstance(source, list):
            for item in source:
                if isinstance(item, str) and item and item not in warnings:
                    warnings.append(item)
    duration_raw = case_item.get("duration_ms")
    duration_ms = duration_raw if isinstance(duration_raw, int) and not isinstance(duration_raw, bool) else None
    raw_diagnosis = case_item.get("diagnosis") if isinstance(case_item.get("diagnosis"), dict) else None
    return QuickTestVerifyOnSaveResult.model_validate(
        {
            "status": verify_status,
            "summary": summary,
            "run_id": case_item.get("run_id") if isinstance(case_item.get("run_id"), str) else None,
            "case_path": saved_path,
            "duration_ms": duration_ms,
            "report_path": Path(case_item["report_path"]) if isinstance(case_item.get("report_path"), str) else None,
            "execution_result_path": Path(case_item["execution_result_path"]) if isinstance(case_item.get("execution_result_path"), str) else None,
            "evidence_manifest_path": Path(case_item["evidence_manifest_path"]) if isinstance(case_item.get("evidence_manifest_path"), str) else None,
            "diagnosis": raw_diagnosis,
            "warnings": warnings,
        }
    )


def _emit_human_case_create_post_notes(
    context: click.Context,
    payload: dict[str, Any],
    *,
    verify_on_save_requested: bool,
) -> None:
    output_mode = str(context.obj.get("output") or "human").lower()
    if output_mode != "human":
        return
    operation = _context_operation(context)
    if operation not in {"case.create", "quick-test.run"}:
        return
    # Emit human-only post-notes on stderr so stdout remains pure JSON even in default human mode.
    static_obj = payload.get("static_check")
    if isinstance(static_obj, dict):
        static_warnings = static_obj.get("warnings")
        if isinstance(static_warnings, list) and static_warnings:
            _safe_echo(f"Static check warnings ({len(static_warnings)}):", err=True)
            for warning in static_warnings:
                _safe_echo(f"  - {warning}", err=True)
    verify_obj = payload.get("verify_on_save")
    if isinstance(verify_obj, dict) and verify_obj.get("repaired") is True:
        _safe_echo("Auto-repair succeeded (1 round):", err=True)
        for item in verify_obj.get("repair_summary") or ():
            _safe_echo(f"  - {item}", err=True)
    if operation == "case.create" and payload.get("save_case_outcome") in {"created", "unchanged"} and not verify_on_save_requested:
        _safe_echo("Tip: pass --verify-on-save --auto-repair to cold-replay and guard-repair before saving to your repo.", err=True)


def _run_wsb_cold_replay_for_candidate(
    *,
    candidate_path: Path,
    current_directory: Path,
    project_root: Path,
    output_format: str,
    non_interactive: bool,
    effective_app: str | None,
    app_source: Literal["cli", "project_config"] | None,
    target_id: str | None,
    url: str | None,
    launch_args: tuple[str, ...],
    window_title_re: str | None,
    external_popups: ExternalPopupSettings | None,
    secret_env: tuple[str, ...],
    sandbox_spec: Any,
    event_callback: Any,
) -> QuickTestVerifyOnSaveResult:
    if event_callback is not None:
        event_callback(
            {
                "phase": "verifying",
                "message": f"Running cold strict replay verification for {candidate_path.name}...",
                "case_path": str(candidate_path),
            }
        )
    try:
        replay_outcome = execute_in_windows_sandbox(
            SandboxCommandSpec(
                kind="case_test",
                current_directory=current_directory,
                project_root=project_root,
                output_format=output_format,
                non_interactive=non_interactive,
                case_path=candidate_path,
                case_paths=(candidate_path,),
                app=effective_app,
                app_source=app_source,
                target_id=target_id,
                url=url,
                launch_args=launch_args,
                window_title_re=window_title_re,
                external_popups=external_popups,
                secret_env=secret_env,
                sandbox_spec=sandbox_spec,
                cli_wsb=True,
            ),
            event_callback=event_callback,
        )
        return _build_sandbox_verify_on_save_result(replay_outcome, saved_path=candidate_path)
    except ApplicationError as exc:
        return QuickTestVerifyOnSaveResult(
            status="error",
            summary=exc.message,
            case_path=candidate_path,
            warnings=[exc.code.value],
        )


def _apply_host_sandbox_post_recording(
    *,
    outcome: SandboxExecutionOutcome,
    platform: str,
    goal: str,
    save_case: str | bool | None,
    static_check: bool,
    verify_on_save: bool,
    auto_repair: bool,
    current_directory: Path,
    project_root: Path,
    output_format: str,
    non_interactive: bool,
    effective_app: str | None,
    app_source: Literal["cli", "project_config"] | None,
    target_id: str | None,
    url: str | None,
    launch_args: tuple[str, ...],
    window_title_re: str | None,
    external_popups: ExternalPopupSettings | None,
    secret_env: tuple[str, ...],
    sandbox_spec: Any,
    event_callback: Any,
) -> SandboxExecutionOutcome:
    record = outcome.terminal_record
    if not isinstance(record, dict) or record.get("type") != "result":
        return outcome
    payload = record.get("result")
    if not isinstance(payload, dict):
        return outcome

    save_requested = save_case is not None and save_case is not False
    effective_verify = verify_on_save or auto_repair
    status = str(payload.get("status") or "error")
    recording_draft = payload.get("recording_draft") if isinstance(payload.get("recording_draft"), bool) else None
    candidate = outcome.recovered_candidate
    candidate_eligible = status == "success" and recording_draft is not True and candidate is not None and candidate.path.is_file()

    if not save_requested:
        if not effective_verify:
            return outcome
        updated_payload = dict(payload)
        updated_payload["verify_on_save"] = QuickTestVerifyOnSaveResult(
            status="skipped",
            summary="Verify-on-save skipped because no Case was saved.",
            case_path=None,
        ).model_dump(mode="json")
        updated_record = dict(record)
        updated_record["result"] = updated_payload
        return SandboxExecutionOutcome(
            exit_code=outcome.exit_code,
            terminal_record=updated_record,
            stderr_text=outcome.stderr_text,
            recovered_candidate=candidate,
        )

    if not candidate_eligible or candidate is None:
        outcome = _apply_host_sandbox_save_promotion(
            outcome=outcome,
            platform=platform,
            goal=goal,
            save_case=save_case,
            project_root=project_root,
        )
        if effective_verify and isinstance(outcome.terminal_record, dict) and isinstance(outcome.terminal_record.get("result"), dict):
            updated_payload = dict(outcome.terminal_record["result"])
            updated_payload["verify_on_save"] = QuickTestVerifyOnSaveResult(
                status="skipped",
                summary="Verify-on-save skipped because no Case was saved.",
                case_path=None,
            ).model_dump(mode="json")
            updated_record = dict(outcome.terminal_record)
            updated_record["result"] = updated_payload
            return SandboxExecutionOutcome(
                exit_code=outcome.exit_code,
                terminal_record=updated_record,
                stderr_text=outcome.stderr_text,
                recovered_candidate=candidate,
            )
        return outcome

    # Stage A: unified static check on recovered Run-local candidate before verification or publication.
    try:
        candidate_text = candidate.publication_bytes.decode("utf-8")
    except UnicodeError:
        candidate_text = None
    static_res = run_recorded_case_static_check(
        candidate.path,
        include_warnings=static_check,
        project_root=project_root,
        text_override=candidate_text,
    )
    updated_payload = dict(payload)
    updated_payload["static_check"] = static_res.model_dump(mode="json")
    existing_warnings = list(updated_payload.get("warnings") or []) if isinstance(updated_payload.get("warnings"), list) else []
    for warning in static_res.warnings:
        if warning not in existing_warnings:
            existing_warnings.append(warning)

    if not static_res.passed:
        for err in static_res.errors:
            if err not in existing_warnings:
                existing_warnings.append(err)
        updated_payload["warnings"] = existing_warnings
        updated_payload["saved_case_path"] = None
        updated_payload["save_case_outcome"] = "failed"
        if effective_verify:
            updated_payload["verify_on_save"] = QuickTestVerifyOnSaveResult(
                status="skipped",
                summary="Verify-on-save skipped because Stage A static check failed.",
                case_path=candidate.path,
            ).model_dump(mode="json")
        updated_record = dict(record)
        updated_record["result"] = updated_payload
        updated_record["warnings"] = existing_warnings
        updated_record["status"] = "failed"
        return SandboxExecutionOutcome(
            exit_code=int(ExitCode.CASE_FAILED) if outcome.exit_code == 0 else outcome.exit_code,
            terminal_record=updated_record,
            stderr_text=outcome.stderr_text,
            recovered_candidate=candidate,
        )

    updated_payload["warnings"] = existing_warnings
    updated_record = dict(record)
    updated_record["result"] = updated_payload
    updated_record["warnings"] = existing_warnings
    outcome = SandboxExecutionOutcome(
        exit_code=outcome.exit_code,
        terminal_record=updated_record,
        stderr_text=outcome.stderr_text,
        recovered_candidate=candidate,
    )

    if not effective_verify:
        return _apply_host_sandbox_save_promotion(
            outcome=outcome,
            platform=platform,
            goal=goal,
            save_case=save_case,
            project_root=project_root,
        )

    # Stage B: Verify-Before-Publish — replay Run-local candidate BEFORE writing to target repo.
    first_verify = _run_wsb_cold_replay_for_candidate(
        candidate_path=candidate.path,
        current_directory=current_directory,
        project_root=project_root,
        output_format=output_format,
        non_interactive=non_interactive,
        effective_app=effective_app,
        app_source=app_source,
        target_id=target_id,
        url=url,
        launch_args=launch_args,
        window_title_re=window_title_re,
        external_popups=external_popups,
        secret_env=secret_env,
        sandbox_spec=sandbox_spec,
        event_callback=event_callback,
    )

    verify_result: QuickTestVerifyOnSaveResult = first_verify
    if first_verify.status == "success":
        outcome = _apply_host_sandbox_save_promotion(
            outcome=outcome,
            platform=platform,
            goal=goal,
            save_case=save_case,
            project_root=project_root,
        )
        promoted_payload = outcome.terminal_record["result"] if isinstance(outcome.terminal_record, dict) and isinstance(outcome.terminal_record.get("result"), dict) else updated_payload
        raw_saved = promoted_payload.get("saved_case_path")
        if isinstance(raw_saved, str) and raw_saved:
            verify_result = first_verify.model_copy(update={"case_path": Path(raw_saved)})
    elif auto_repair and first_verify.status not in {"cancelled", "skipped"}:
        from fsq_agent.config import load_platform_settings

        if event_callback is not None:
            event_callback(
                {
                    "phase": "repairing",
                    "message": "Cold strict replay failed; running single-round guarded auto-repair...",
                    "case_path": str(candidate.path),
                }
            )
        host_settings = load_platform_settings(platform)
        repaired_path, repair_summary, repair_error_code, repair_message = attempt_guarded_single_round_repair(
            settings=host_settings,
            goal=goal,
            candidate_path=candidate.path,
            replay_result=first_verify,
            project_root=project_root,
            candidate_text_override=candidate_text,
        )
        if repaired_path is None:
            merged_warnings = list(first_verify.warnings)
            if repair_error_code and repair_error_code not in merged_warnings:
                merged_warnings.append(repair_error_code)
            verify_result = first_verify.model_copy(
                update={
                    "status": "failed",
                    "summary": repair_message,
                    "repaired": False,
                    "repair_summary": [],
                    "repair_error_code": repair_error_code,
                    "warnings": merged_warnings,
                }
            )
            outcome = _set_wsb_unpromoted(outcome)
        else:
            second_verify = _run_wsb_cold_replay_for_candidate(
                candidate_path=repaired_path,
                current_directory=current_directory,
                project_root=project_root,
                output_format=output_format,
                non_interactive=non_interactive,
                effective_app=effective_app,
                app_source=app_source,
                target_id=target_id,
                url=url,
                launch_args=launch_args,
                window_title_re=window_title_re,
                external_popups=external_popups,
                secret_env=secret_env,
                sandbox_spec=sandbox_spec,
                event_callback=event_callback,
            )
            if second_verify.status == "success":
                saved_path, save_outcome, save_warnings = promote_recorded_quick_test_candidate(
                    platform=platform,
                    goal=goal,
                    status=status,
                    candidate_path=repaired_path,
                    recording_draft=recording_draft,
                    save_case=save_case,
                    project_root=project_root,
                    repaired=True,
                )
                outcome = _apply_wsb_promotion_fields(outcome, saved_path=saved_path, save_outcome=save_outcome, save_warnings=save_warnings, status=status)
                verify_result = second_verify.model_copy(
                    update={
                        "case_path": saved_path or repaired_path,
                        "repaired": True,
                        "repair_summary": repair_summary,
                    }
                )
            else:
                outcome = _set_wsb_unpromoted(outcome)
                verify_result = second_verify.model_copy(update={"repaired": False, "repair_summary": repair_summary})
    else:
        outcome = _set_wsb_unpromoted(outcome)

    final_record = dict(outcome.terminal_record) if isinstance(outcome.terminal_record, dict) else {}
    final_payload = dict(final_record.get("result")) if isinstance(final_record.get("result"), dict) else {}
    final_payload["verify_on_save"] = verify_result.model_dump(mode="json")
    final_record["result"] = final_payload
    effective_exit = outcome.exit_code
    if verify_result.status not in {"success", "skipped"}:
        if str(final_payload.get("status") or "") == "success":
            final_record["status"] = verify_result.status
        if effective_exit == 0:
            effective_exit = int(_case_exit_code(verify_result.status))
    return SandboxExecutionOutcome(
        exit_code=effective_exit,
        terminal_record=final_record,
        stderr_text=outcome.stderr_text,
        recovered_candidate=outcome.recovered_candidate,
    )


def _set_wsb_unpromoted(outcome: SandboxExecutionOutcome) -> SandboxExecutionOutcome:
    if not isinstance(outcome.terminal_record, dict) or not isinstance(outcome.terminal_record.get("result"), dict):
        return outcome
    updated_payload = dict(outcome.terminal_record["result"])
    updated_payload["saved_case_path"] = None
    updated_payload["save_case_outcome"] = "skipped"
    updated_record = dict(outcome.terminal_record)
    updated_record["result"] = updated_payload
    return SandboxExecutionOutcome(
        exit_code=outcome.exit_code,
        terminal_record=updated_record,
        stderr_text=outcome.stderr_text,
        recovered_candidate=outcome.recovered_candidate,
    )


def _apply_wsb_promotion_fields(
    outcome: SandboxExecutionOutcome,
    *,
    saved_path: Path | None,
    save_outcome: str,
    save_warnings: list[str],
    status: str,
) -> SandboxExecutionOutcome:
    if not isinstance(outcome.terminal_record, dict) or not isinstance(outcome.terminal_record.get("result"), dict):
        return outcome
    updated_payload = dict(outcome.terminal_record["result"])
    updated_payload["saved_case_path"] = str(saved_path) if saved_path is not None else None
    updated_payload["save_case_outcome"] = save_outcome
    existing_warnings = list(updated_payload.get("warnings") or []) if isinstance(updated_payload.get("warnings"), list) else []
    updated_payload["warnings"] = [*existing_warnings, *save_warnings]
    updated_record = dict(outcome.terminal_record)
    updated_record["result"] = updated_payload
    updated_record["warnings"] = updated_payload["warnings"]
    effective_exit = outcome.exit_code
    if save_outcome in {"conflict", "naming_failed", "failed"}:
        updated_record["status"] = "failed"
        if effective_exit == 0:
            effective_exit = int(ExitCode.CASE_FAILED)
    return SandboxExecutionOutcome(
        exit_code=effective_exit,
        terminal_record=updated_record,
        stderr_text=outcome.stderr_text,
        recovered_candidate=outcome.recovered_candidate,
    )


@quick_test_group.command(name="replay")
@click.argument("case_paths", nargs=-1, required=True, type=click.Path(path_type=Path))
@click.option("--platform", type=PLATFORMS, default=None, help="Filter discovered Cases to one platform (required when paths contain multiple platforms).")
@click.option("--tag", "tags", multiple=True, help="Select Cases matching any supplied tag (OR semantics, repeatable).")
@click.option("--filter", "filter_pattern", default=None, help="Case-insensitive substring or glob pattern matched against relative path, Case ID, or name.")
@click.option("--fail-fast", is_flag=True, default=False, help="Stop after the first non-passing Case and mark remaining Cases as skipped.")
@click.option("--junit-xml", "junit_xml_path", type=click.Path(path_type=Path, dir_okay=False), default=None, help="Write JUnit XML suite report to this path.")
@click.option("--markdown-summary", "markdown_summary_path", type=click.Path(path_type=Path, dir_okay=False), default=None, help="Write Markdown suite summary table to this path.")
@click.option("--app", default=None, help="Override target application: Windows preset ID, package/bundle ID, or executable path (not valid on Web).")
@click.option("--device", default=None, help="Target device serial (Android), UDID (iOS), or browser channel (Web).")
@click.option("--url", default=None, help="Override starting HTTP(S) URL (Web only).")
@click.option("--sandbox", type=SANDBOX_BACKENDS, default=None, help="Run inside an isolated sandbox backend (wsb: Windows only).")
@click.option(
    "--secret-env",
    "secret_envs",
    multiple=True,
    metavar="NAME",
    help="Allowlisted runtime secret environment variable name (repeatable; pass only NAME, never KEY=VALUE).",
)
@click.option("--allow-shell-hooks", is_flag=True, default=False, help="Authorize runShell lifecycle hooks on host direct execution (enabled by default in WSB guest).")
@click.option("--spec", "spec_source", default=None, metavar="-|FILE", help="Structured QuickTestSpec JSON or YAML file path, or '-' to read from stdin.")
@click.pass_context
def quick_test_replay(
    context: click.Context,
    case_paths: tuple[Path, ...],
    platform: str | None,
    tags: tuple[str, ...],
    filter_pattern: str | None,
    fail_fast: bool,
    junit_xml_path: Path | None,
    markdown_summary_path: Path | None,
    app: str | None,
    device: str | None,
    url: str | None,
    sandbox: str | None,
    secret_envs: tuple[str, ...],
    spec_source: str | None,
    suggest: bool = False,
    allow_shell_hooks: bool = False,
) -> None:
    """Strictly replay Case files and directories without modifying them."""
    testing = _context_operation(context) == "case.test"
    cwd = Path.cwd()
    if suggest and (len(case_paths) != 1 or not (cwd / case_paths[0]).is_file()):
        raise click.UsageError("--suggest requires exactly one explicit Case file.")
    parsed_spec = None
    if spec_source is not None:
        try:
            parsed_spec = load_quick_test_spec(spec_source, current_directory=cwd)
        except ApplicationError as error:
            _application_error(context, error)
    if parsed_spec is not None and parsed_spec.platform is not None:
        if platform is not None and platform != parsed_spec.platform:
            raise click.UsageError("--platform conflicts with spec.platform.")
        platform = parsed_spec.platform
    if platform is not None and sandbox is not None:
        ensure_sandbox_platform_supported(sandbox=sandbox.lower(), platform=platform)  # type: ignore[arg-type]

    try:
        project_cfg = load_project_config(cwd)
    except ConfigurationError as error:
        normalized = normalize_application_error(error)
        _application_error(
            context,
            ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.CONFIGURATION,
                message=normalized.message,
                action="Fix or remove the invalid fsq.yaml configuration.",
                details=normalized.details,
            ),
        )
    except Exception as error:  # noqa: BLE001 -- normalize unexpected errors safely.
        _application_error(context, normalize_application_error(error))

    try:
        effective_platform, matched_cases = discover_quick_test_suite_cases(
            case_paths=list(case_paths),
            current_directory=cwd,
            platform=platform,  # type: ignore[arg-type]
            tags=list(tags),
            filter_pattern=filter_pattern,
        )
    except ApplicationError as error:
        _application_error(context, error)
    except Exception as error:  # noqa: BLE001 -- normalize unexpected errors safely.
        _application_error(context, normalize_application_error(error))

    try:
        merged = merge_quick_test_replay_inputs(
            spec=parsed_spec,
            case_platform=effective_platform,
            app=app,
            device=device,
            url=url,
            sandbox=sandbox,
            project_config=project_cfg,
            secret_envs=secret_envs,
        )
    except ApplicationError as error:
        _application_error(context, error)

    resolved_app = merged["app"] if isinstance(merged["app"], str) else None
    resolved_device = merged["device"] if isinstance(merged["device"], str) else None
    resolved_url = merged["url"] if isinstance(merged["url"], str) else None
    resolved_launch_args: list[str] = list(merged.get("launch_args") or [])  # type: ignore[arg-type]
    resolved_window_title_re = merged["window_title_re"] if isinstance(merged.get("window_title_re"), str) else None
    resolved_external_popups = merged["external_popups"] if isinstance(merged.get("external_popups"), ExternalPopupSettings) else None
    resolved_secret_env: list[str] = list(merged.get("secret_env") or [])  # type: ignore[arg-type]
    normalized_sandbox = merged["sandbox_backend"] if isinstance(merged["sandbox_backend"], str) else None
    sandbox_spec = merged["sandbox_spec"]

    progress = _execution_progress(context)
    _emit_human_lifecycle_notice(context, platform=effective_platform, project_cfg=project_cfg)

    suite_request = QuickTestSuiteReplayRequest(
        case_paths=[item.case_path for item in matched_cases],
        current_directory=cwd,
        platform=effective_platform,
        fail_fast=fail_fast,
        suggest=suggest,
        app=resolved_app,
        device=resolved_device,
        url=resolved_url,
        launch_args=resolved_launch_args,
        window_title_re=resolved_window_title_re,
        external_popups=resolved_external_popups,
        secret_env=resolved_secret_env,
        junit_xml_path=junit_xml_path,
        markdown_summary_path=markdown_summary_path,
        allow_shell_hooks=True if allow_shell_hooks else None,
    )

    if normalized_sandbox == "wsb":
        try:
            ensure_sandbox_platform_supported(sandbox=normalized_sandbox, platform=effective_platform)  # type: ignore[arg-type]
            _validate_sandbox_suite_inputs(suite_request)
            effective_app, app_source = resolve_wsb_effective_app(resolved_app=resolved_app, project_cfg=project_cfg)
            resolved_case_paths = tuple(suite_request.case_paths)
            progress.start()
            outcome = execute_in_windows_sandbox(
                SandboxCommandSpec(
                    kind="case_test" if testing else "quick_test_replay",
                    current_directory=cwd,
                    output_format=context.obj["output"],
                    non_interactive=context.obj["non_interactive"],
                    case_path=resolved_case_paths[0] if len(resolved_case_paths) == 1 else None,
                    case_paths=resolved_case_paths,
                    fail_fast=fail_fast,
                    suggest=suggest,
                    junit_xml_path=junit_xml_path,
                    markdown_summary_path=markdown_summary_path,
                    app=effective_app,
                    app_source=app_source,
                    target_id=resolved_device,
                    url=resolved_url,
                    launch_args=tuple(resolved_launch_args),
                    window_title_re=resolved_window_title_re,
                    external_popups=resolved_external_popups,
                    secret_env=tuple(resolved_secret_env),
                    sandbox_spec=sandbox_spec,  # type: ignore[arg-type]
                    cli_wsb=True,
                ),
                event_callback=progress,
            )
        except (KeyboardInterrupt, asyncio.CancelledError):
            progress.finish(ok=False)
            _application_error(
                context,
                ApplicationError(
                    code=ApplicationErrorCode.RUN_CANCELLED,
                    category=ApplicationErrorCategory.INTERNAL,
                    message="Quick Test replay interrupted before a terminal result was available.",
                ),
            )
        except (click.exceptions.Exit, click.ClickException):
            progress.finish(ok=False)
            raise
        except ApplicationError as error:
            progress.finish(ok=False)
            _application_error(context, error)
        except Exception as error:  # noqa: BLE001 -- normalize unexpected errors safely.
            progress.finish(ok=False)
            _application_error(context, normalize_application_error(error))
        progress.finish(ok=outcome.exit_code == 0)
        _emit_sandbox_outcome(context, outcome)
        return

    try:
        progress.start()
        result = replay_quick_test_suite(suite_request, event_sink=progress)
        progress.finish(ok=result.status == "success")
        _emit_terminal(context, result.model_dump(mode="json"))
    except (KeyboardInterrupt, asyncio.CancelledError):
        progress.finish(ok=False)
        _application_error(
            context,
            ApplicationError(
                code=ApplicationErrorCode.RUN_CANCELLED,
                category=ApplicationErrorCategory.INTERNAL,
                message="Quick Test replay interrupted before a terminal result was available.",
            ),
        )
    except ApplicationError as error:
        progress.finish(ok=False)
        _application_error(context, error)
    except Exception as error:  # noqa: BLE001 -- normalize unexpected errors safely.
        progress.finish(ok=False)
        _application_error(context, normalize_application_error(error))
    if result.status != "success":
        raise click.exceptions.Exit(_case_exit_code(result.status))


case_group.add_command(
    click.Command(
        "create",
        callback=quick_test_run.callback,
        params=list(quick_test_run.params),
        help="Execute an Explore goal and save its passing recording by default. Use --save=false to skip saving.",
    )
)
case_group.add_command(
    click.Command(
        "test",
        callback=quick_test_replay.callback,
        params=[*quick_test_replay.params, click.Option(["--suggest"], is_flag=True, help="Analyze the outcome of one explicit Case file without modifying it.")],
        help="Strictly replay one or more Case files or directories and optionally export suite reports.",
    )
)


@case_group.command(name="format")
@click.argument("case_path", type=click.Path(path_type=Path))
@click.option("--check", is_flag=True, help="Validate and check canonical formatting (default).")
@click.option("--diff", "show_diff", is_flag=True, help="Preview the canonical formatting diff.")
@click.option("--write", is_flag=True, help="Validate and atomically write canonical formatting.")
@click.option("--json", "json_output", is_flag=True, help="Return structured static diagnostics and results.")
@click.pass_context
def case_format(context: click.Context, case_path: Path, check: bool, show_diff: bool, write: bool, json_output: bool) -> None:
    """Statically validate and format an FSQ Case file or directory."""
    if json_output:
        context.obj["output"] = "json"
    if sum((check, show_diff, write)) > 1:
        raise click.UsageError("Choose only one of --check, --diff, or --write.")
    mode: Literal["check", "diff", "write"] = "write" if write else "diff" if show_diff else "check"
    cwd = Path.cwd()
    resolved_input = case_path if case_path.is_absolute() else (cwd / case_path)
    if resolved_input.is_dir():
        batch = format_cases(CaseFormatBatchRequest(current_directory=cwd, target_path=case_path, mode=mode))
        if context.obj["output"] == "human":
            click.echo(
                f"Directory: {batch.root_path} ({batch.total} case{'s' if batch.total != 1 else ''}: "
                f"{batch.valid_count} valid, {batch.formatted_count} canonical, {batch.changed_count} formatted, {batch.invalid_count} invalid)"
            )
            for item in batch.files:
                label = "Invalid Case" if not item.valid else "Formatted" if item.changed else "Already canonical" if item.formatted else "Formatting required"
                click.echo(f"  {label}: {item.path}")
                for warning in item.warnings:
                    click.echo(f"    Warning: {warning}")
                for diagnostic in item.diagnostics:
                    click.echo(f"    {diagnostic.code}: {diagnostic.field_path} {diagnostic.message}")
                if item.diff:
                    click.echo(item.diff, nl=False)
        else:
            _emit_terminal(context, batch.model_dump(mode="json"))
        if not batch.valid:
            raise click.exceptions.Exit(ExitCode.USAGE)
        if not batch.formatted:
            raise click.exceptions.Exit(ExitCode.CASE_FAILED)
        return
    result = format_case(CaseFormatRequest(current_directory=cwd, case_path=case_path, mode=mode))
    if context.obj["output"] == "human":
        label = "Invalid Case" if not result.valid else "Formatted" if result.changed else "Already canonical" if result.formatted else "Formatting required"
        click.echo(f"{label}: {result.path}")
        click.echo(f"Scope: {result.validation_scope}")
        for warning in result.warnings:
            click.echo(f"Warning: {warning}")
        for diagnostic in result.diagnostics:
            click.echo(f"{diagnostic.code}: {diagnostic.field_path} {diagnostic.message}")
        if result.diff:
            click.echo(result.diff, nl=False)
    else:
        _emit_terminal(context, result.model_dump(mode="json"))
    if not result.valid:
        raise click.exceptions.Exit(ExitCode.USAGE)
    if not result.formatted:
        raise click.exceptions.Exit(ExitCode.CASE_FAILED)


@main.group(name="knowledge")
def knowledge_group() -> None:
    """Inspect and validate project knowledge under fsq-tests/knowledge/."""


@knowledge_group.command(name="check")
@click.argument("knowledge_path", required=False, type=click.Path(path_type=Path))
@click.option("--json", "json_output", is_flag=True, help="Return structured static knowledge check diagnostics.")
@click.pass_context
def knowledge_check(context: click.Context, knowledge_path: Path | None, json_output: bool) -> None:
    """Statically validate project knowledge without LLM calls or runtime startup."""
    if json_output:
        context.obj["output"] = "json"
    try:
        result = check_knowledge(KnowledgeCheckRequest(current_directory=Path.cwd(), knowledge_path=knowledge_path))
    except ApplicationError as error:
        _application_error(context, error)
    if context.obj["output"] == "human":
        status_label = "Valid" if result.valid else "Invalid"
        platforms_label = ", ".join(result.platforms) if result.platforms else "none"
        click.echo(
            f"{status_label} knowledge: {result.root_path} "
            f"(platforms: {platforms_label}; checked {result.checked_files} file{'s' if result.checked_files != 1 else ''}; "
            f"{result.error_count} error{'s' if result.error_count != 1 else ''}, "
            f"{result.warning_count} warning{'s' if result.warning_count != 1 else ''})"
        )
        for diagnostic in result.diagnostics:
            click.echo(f"  [{diagnostic.severity}] {diagnostic.code}: {diagnostic.path} - {diagnostic.message}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))
    if not result.valid:
        raise click.exceptions.Exit(ExitCode.CASE_FAILED)


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Host interface to bind the Control Plane server.")
@click.option("--port", type=click.IntRange(1, 65535), default=8879, show_default=True, help="TCP port for the Control Plane server.")
@click.option("--open-browser/--no-open-browser", default=True, show_default=True, help="Open the Control Plane UI in the default browser on startup.")
def ui(host: str, port: int, open_browser: bool) -> None:
    """Start the local Control Plane browser UI."""
    run_control_plane(ControlPlaneServerOptions(host=host, port=port, open_browser=open_browser))


@main.group()
def providers() -> None:
    """Configure and inspect the user-level AI Provider."""


@providers.command(name="configure")
@click.argument("name", type=click.Choice(["github_copilot", "azure_openai", "openai", "deepseek", "google_gemini", "kimi"]))
@click.option("--base-url", default=None, help="Azure OpenAI endpoint base URL (azure_openai only).")
@click.option("--model", default=None, help="Model or deployment name to activate.")
@click.option("--api-key", default=None, help="API key for the selected Provider.")
@click.option("--region", type=click.Choice(["cn", "global"]), default=None, help="Kimi API region (kimi only).")
@click.option("--gh", "use_gh", is_flag=True, default=False, help="Reuse local GitHub CLI (gh auth login) credentials (github_copilot only).")
@click.option("--credential", "use_credential", is_flag=True, default=False, help="Use Microsoft Entra ID DefaultAzureCredential (azure_openai only).")
@click.pass_context
def providers_configure(
    context: click.Context,
    name: str,
    base_url: str | None,
    model: str | None,
    api_key: str | None,
    region: str | None,
    use_gh: bool,
    use_credential: bool,
) -> None:
    """Configure and activate a user-level AI Provider."""
    machine = context.obj["output"] != "human"
    if use_gh and name != "github_copilot":
        raise click.UsageError("--gh applies only to github_copilot")
    if use_credential and name != "azure_openai":
        raise click.UsageError("--credential applies only to azure_openai")
    if use_credential and api_key is not None:
        raise click.UsageError("--credential cannot be combined with --api-key")
    with _InteractiveAuthOscGuard(enabled=not machine) as auth_osc:
        if name == "github_copilot":
            if base_url is not None or api_key is not None or region is not None:
                raise click.UsageError("--base-url, --api-key, and --region do not apply to github_copilot")
            if use_gh:
                if model is not None and not model.strip():
                    raise click.UsageError("--model must not be empty")
                result = configure_github_copilot_from_gh(model=model)
            else:
                if machine or context.obj["non_interactive"]:
                    raise click.UsageError("GitHub Copilot Device Flow configuration requires Human interactive mode (or pass --gh to reuse GitHub CLI credentials)")
                device = request_github_device_code()
                click.echo(f"Open: {device.verification_uri}")
                click.echo(f"Code: {device.user_code}")
                if _valid_native_timing(device.native_expires_at):
                    try:
                        expires_at = datetime.fromtimestamp(device.native_expires_at, UTC)
                    except (OverflowError, OSError, ValueError):
                        pass
                    else:
                        click.echo(f"Expires at: {expires_at.isoformat()} UTC")
                if _valid_native_timing(device.native_poll_interval_seconds):
                    click.echo(f"Polling interval: {device.native_poll_interval_seconds} seconds")

                def select_model(models):
                    if not models:
                        raise click.UsageError("GitHub Copilot returned no eligible models")
                    if len(models) == 1:
                        return models[0].id
                    choices = {str(index): item.id for index, item in enumerate(models, start=1)}
                    for index, item in enumerate(models, start=1):
                        click.echo(f"{index}. {item.name} ({item.id})")
                    return choices[click.prompt("Select model", type=click.Choice(list(choices)))]

                auth_osc.blocked_auth()
                result = complete_github_configuration(device, model=model, select_model=select_model, cancel_requested=lambda: False)
        elif name == "kimi":
            if base_url is not None:
                raise click.UsageError("--base-url applies only to azure_openai; Kimi uses fixed official regional endpoints")
            if (machine or context.obj["non_interactive"]) and (not region or not model or not api_key):
                raise click.UsageError("--region, --model, and --api-key are required")
            if not region:
                region = click.prompt("Kimi region", type=click.Choice(["cn", "global"]))
            if not api_key:
                auth_osc.blocked_auth()
                api_key = click.prompt("Kimi API key", hide_input=True)
                auth_osc.working()
            if not model:
                models = list_kimi_models(region=region, api_key=api_key)
                if not models:
                    raise ApplicationError(
                        code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
                        category=ApplicationErrorCategory.UNAVAILABLE,
                        message="No eligible Kimi models are available.",
                        action="Check model access for the selected region or use another Provider.",
                    )
                choices = {str(index): item.id for index, item in enumerate(models, start=1)}
                for index, item in enumerate(models, start=1):
                    click.echo(f"{index}. {item.name}")
                model = choices[click.prompt("Select model", type=click.Choice(list(choices)))]
            result = configure_kimi(region=region, model=model, api_key=api_key)
        elif name in {"openai", "deepseek", "google_gemini"}:
            if region is not None:
                raise click.UsageError("--region applies only to kimi")
            provider_name = {"openai": "OpenAI", "deepseek": "DeepSeek", "google_gemini": "Google Gemini"}[name]
            discover = {"openai": list_openai_models, "deepseek": list_deepseek_models, "google_gemini": list_google_gemini_models}[name]
            configure = {"openai": configure_openai, "deepseek": configure_deepseek, "google_gemini": configure_google_gemini}[name]
            if base_url is not None:
                raise click.UsageError(f"--base-url applies only to azure_openai; {provider_name} uses the official endpoint")
            if (machine or context.obj["non_interactive"]) and (not model or not api_key):
                raise click.UsageError("--model and --api-key are required")
            if not api_key:
                auth_osc.blocked_auth()
                api_key = click.prompt(f"{provider_name} API key", hide_input=True)
                auth_osc.working()
            if not model:
                models = discover(api_key=api_key)
                if not models:
                    raise ApplicationError(
                        code=ApplicationErrorCode.PROVIDER_UNAVAILABLE,
                        category=ApplicationErrorCategory.UNAVAILABLE,
                        message=f"No eligible {provider_name} models are available.",
                        action="Check model access or use another Provider.",
                    )
                choices = {str(index): item.id for index, item in enumerate(models, start=1)}
                for index, item in enumerate(models, start=1):
                    click.echo(f"{index}. {item.name}")
                model = choices[click.prompt("Select model", type=click.Choice(list(choices)))]
            result = configure(model=model, api_key=api_key)
        else:
            if region is not None:
                raise click.UsageError("--region applies only to kimi")
            if use_credential:
                if not base_url:
                    if machine or context.obj["non_interactive"]:
                        raise click.UsageError("--base-url and --model are required when --credential is set")
                    base_url = click.prompt("Azure OpenAI base URL")
                if not model:
                    if machine or context.obj["non_interactive"]:
                        raise click.UsageError("--base-url and --model are required when --credential is set")
                    model = click.prompt("Azure OpenAI model")
                result = configure_azure_openai(base_url=base_url, model=model, auth_mode="credential")
            else:
                if not base_url:
                    if machine or context.obj["non_interactive"]:
                        raise click.UsageError("--base-url, --model, and --api-key are required")
                    base_url = click.prompt("Azure OpenAI base URL")
                if not model:
                    if machine or context.obj["non_interactive"]:
                        raise click.UsageError("--base-url, --model, and --api-key are required")
                    model = click.prompt("Azure OpenAI model")
                if not api_key:
                    if machine or context.obj["non_interactive"]:
                        raise click.UsageError("--base-url, --model, and --api-key are required")
                    auth_osc.blocked_auth()
                    api_key = click.prompt("Azure OpenAI API key", hide_input=True)
                    auth_osc.working()
                result = configure_azure_openai(base_url=base_url, model=model, api_key=api_key, auth_mode="api_key")
    _emit_terminal(context, result.model_dump(mode="json"))


@providers.command(name="status")
@click.pass_context
def providers_status(context: click.Context) -> None:
    """Show the active user-level AI Provider configuration and readiness."""
    result = provider_status()
    value = result.model_dump(mode="json")
    if context.obj["output"] == "human":
        click.echo(f"Provider: {result.provider or 'not configured'}")
        if result.region:
            click.echo(f"Region: {result.region}")
        if result.auth_mode:
            click.echo(f"Auth mode: {result.auth_mode}")
        click.echo(f"Model: {result.model or 'not configured'}")
        click.echo(f"Status: {result.status}")
        click.echo(result.message)
        if result.action:
            click.echo(f"Action: {result.action}")
    else:
        _emit_terminal(context, value)
    if result.status != "ready":
        raise click.exceptions.Exit(ExitCode.UNAVAILABLE)


@main.group()
def secrets() -> None:
    """Manage user-level named runtime test secrets (~/.fsq/secrets.json)."""


@secrets.command(name="set")
@click.argument("name")
@click.option("--value-stdin", is_flag=True, default=False, help="Read the secret value from standard input instead of prompting interactively.")
@click.pass_context
def secrets_set(context: click.Context, name: str, value_stdin: bool) -> None:
    """Store or update one named runtime secret without echoing its value."""
    from fsq_agent.models import validate_runtime_secret_name

    try:
        validated_name = validate_runtime_secret_name(name)
    except ValueError as exc:
        _application_error(
            context,
            ApplicationError(
                code=ApplicationErrorCode.CONFIGURATION_INVALID,
                category=ApplicationErrorCategory.REQUEST_VALIDATION,
                message=str(exc),
                action="Provide a valid environment variable name (never KEY=VALUE).",
                details={"reason": "invalid_secret_name"},
            ),
        )
    if value_stdin:
        # Read at most 8192 + 16 chars so oversized pipes fail fast via value validation without buffering unbounded stdin.
        raw_value = sys.stdin.read(8208).rstrip("\r\n")
    else:
        if context.obj["non_interactive"] or context.obj["output"] != "human":
            raise click.UsageError("Use --value-stdin when setting a secret in --non-interactive or machine output mode.")
        raw_value = click.prompt(f"Value for {validated_name}", hide_input=True)
    try:
        result = set_runtime_secret(name=validated_name, value=raw_value)
    except ApplicationError as error:
        _application_error(context, error)
    if context.obj["output"] == "human":
        click.echo(f"Saved runtime secret: {result.name}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@secrets.command(name="list")
@click.pass_context
def secrets_list(context: click.Context) -> None:
    """List stored runtime secret names (never prints secret values)."""
    try:
        result = list_runtime_secrets()
    except ApplicationError as error:
        _application_error(context, error)
    if context.obj["output"] == "human":
        if not result.names:
            click.echo("No runtime secrets stored.")
        else:
            for item in result.names:
                click.echo(item)
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@secrets.command(name="delete")
@click.argument("name")
@click.pass_context
def secrets_delete(context: click.Context, name: str) -> None:
    """Delete one named runtime secret from ~/.fsq/secrets.json."""
    try:
        result = delete_runtime_secret(name=name)
    except ApplicationError as error:
        _application_error(context, error)
    if context.obj["output"] == "human":
        click.echo(f"Deleted runtime secret: {result.name}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@main.group()
def runs() -> None:
    """Inspect and export unified Run history."""


@runs.command(name="list")
@click.option("--platform", type=PLATFORMS, help="Filter Runs by platform.")
@click.option("--status", "statuses", type=RUN_STATUSES, multiple=True, help="Filter Runs by status (repeatable).")
@click.option("--mode", type=click.Choice(["strict", "explore"]), help="Filter Runs by execution mode.")
@click.option("--since", help="Only include Runs within the given duration (for example 30m, 2h, 7d).")
@click.option("--case", "case_id", help="Filter Runs by exact Case ID.")
@click.option("--limit", type=click.IntRange(1, 200), default=20, show_default=True, help="Maximum number of Runs to return.")
@click.pass_context
def runs_list(context: click.Context, platform: str | None, statuses: tuple[str, ...], mode: str | None, since: str | None, case_id: str | None, limit: int) -> None:
    """List recorded Runs from the unified history store."""
    result = list_runs(ListRunsRequest(platform=platform, statuses=statuses, mode=mode, since=since, case_id=case_id, limit=limit))
    if context.obj["output"] == "human":
        click.echo("RUN ID  PLATFORM  MODE  STATUS  STARTED  DURATION  CASE/GOAL")
        for item in result.runs:
            source = item.source.case_id or item.source.goal_summary if item.source else "—"
            click.echo(
                f"{item.run_id}  {item.platform}  {item.mode or '—'}  {item.status}  {item.started_at.astimezone() if item.started_at else '—'}  {item.duration_ms if item.duration_ms is not None else '—'}  {source}"
            )
            if item.liveness is not None:
                click.echo(f"  Persisted: {item.persisted_status or 'unknown'}; owner: {item.liveness}")
            if item.result and item.result.failed_step:
                click.echo(f"  Failed step: {item.result.failed_step}")
            if item.evidence:
                click.echo(f"  Evidence: {item.evidence.get('status', 'unknown')}")
            for warning in item.warnings:
                click.echo(f"  Warning: {warning}")
        click.echo(f"Returned {result.returned_count} of {result.matched_count}" + (" (truncated)" if result.truncated else ""))
        for warning in result.warnings:
            click.echo(f"Warning: {warning}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@runs.command(name="show")
@click.argument("run_id")
@click.option("--platform", type=PLATFORMS, help="Disambiguate the Run by platform.")
@click.option("--open", "open_report", is_flag=True, help="Rebuild and open the static HTML report in the default browser.")
@click.pass_context
def runs_show(context: click.Context, run_id: str, platform: str | None, open_report: bool) -> None:
    """Show bounded summary details for one Run."""
    if open_report and (context.obj["output"] != "human" or context.obj["non_interactive"]):
        raise click.UsageError("--open requires Human interactive mode")
    request = ShowRunRequest(run_id=run_id, platform=platform)
    shown = show_run(request)
    if open_report:
        generated = generate_run_html(GenerateRunHtmlRequest(**request.model_dump()))
        html_base = generated.root_path if generated.root_path is not None else resolve_run_store_root()
        if not webbrowser.open((html_base / generated.html_path).as_uri()):
            raise ApplicationError(
                code=ApplicationErrorCode.RUN_REPORT_OPEN_FAILED,
                category=ApplicationErrorCategory.INTERNAL,
                message="The static Run report could not be opened.",
                action=f"Open {generated.html_path} manually.",
            )
        shown = shown.model_copy(update={"html_path": generated.html_path})
    if context.obj["output"] == "human":
        run = shown.run
        source = (run.source.case_id or run.source.goal_summary or "—") if run.source else "Unknown"
        click.echo(f"Run ID: {run.run_id}")
        click.echo(f"Platform: {run.platform}")
        click.echo(f"Mode: {run.mode or 'unknown'}")
        click.echo(f"Status: {run.status or 'unknown'}")
        click.echo(f"Persisted status: {run.persisted_status or 'unknown'}")
        click.echo(f"Owner liveness: {run.liveness or 'unknown'}")
        click.echo(f"Started: {run.started_at.astimezone() if run.started_at else '—'}")
        click.echo(f"Completed: {run.completed_at.astimezone() if run.completed_at else '—'}")
        click.echo(f"Duration: {run.duration_ms if run.duration_ms is not None else '—'} ms")
        click.echo(f"Source: {source}")
        if run.result.summary:
            click.echo(f"Summary: {run.result.summary}")
        if run.runtime.provider or run.runtime.model:
            click.echo(f"Runtime: {run.runtime.provider or '—'} / {run.runtime.model or '—'}")
        root = resolve_run_store_root()
        run_dir = root / ".fsq" / "runs" / run.platform / run.run_id
        for label, path in (
            ("Report", run.artifacts.report),
            ("Report Markdown", run.artifacts.report_markdown),
            ("Logs", run.artifacts.events),
            ("Evidence", run.artifacts.evidence_manifest),
            ("Suggestions", run.artifacts.suggestions),
            ("Candidate Case", run.artifacts.candidate_case),
        ):
            if path:
                click.echo(f"{label}: {run_dir / path}")
        if shown.html_path:
            click.echo(f"HTML: {root / shown.html_path}")
        for warning in shown.warnings:
            click.echo(f"Warning: {warning}")
    else:
        _emit_terminal(context, shown.model_dump(mode="json"))


@runs.command(name="export")
@click.argument("run_id")
@click.option("--platform", type=PLATFORMS, help="Disambiguate the Run by platform.")
@click.option("--format", "report_format", type=click.Choice(["json", "junit", "html", "bundle"]), required=True, help="Export format to generate.")
@click.option("--output", "output_path", type=click.Path(path_type=Path), help="Destination path for the exported file or bundle.")
@click.option("--baseline", "baseline_run_id", help="Comparable baseline Run ID for diffing.")
@click.option("--related-run", "related_run_ids", multiple=True, help="Related Run ID to link in the export (repeatable).")
@click.option("--share-profile", type=click.Path(path_type=Path, exists=True, dir_okay=False), help="Path to a local share-profile file for bounded redaction.")
@click.pass_context
def runs_export(
    context: click.Context, run_id: str, platform: str | None, report_format: str, output_path: Path | None, baseline_run_id: str | None, related_run_ids: tuple[str, ...], share_profile: Path | None
) -> None:
    """Export a Run as JSON, JUnit, portable HTML, or an evidence bundle."""
    result = export_run_report(
        ExportRunReportRequest(
            current_directory=Path.cwd(),
            run_id=run_id,
            platform=platform,
            format=report_format,
            output_path=output_path,
            baseline_run_id=baseline_run_id,
            related_run_ids=related_run_ids,
            share_profile=share_profile,
        )
    )
    if context.obj["output"] == "human":
        click.echo(f"Run: {result.run_id}")
        click.echo(f"Execution: {result.execution_status or 'unknown'}")
        click.echo(f"Report gate: {result.report_gate}")
        click.echo(f"Export: {result.format}")
        click.echo(f"Output: {result.output_path}")
        for warning in result.warnings:
            click.echo(f"Warning: {warning}")
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


@runs.command(name="logs")
@click.argument("run_id")
@click.option("--platform", type=PLATFORMS, help="Disambiguate the Run by platform.")
@click.option("--level", "levels", multiple=True, help="Filter log events by level (repeatable).")
@click.option("--phase", "phases", multiple=True, help="Filter log events by execution phase (repeatable).")
@click.option("--limit", type=click.IntRange(1, 5000), default=200, show_default=True, help="Maximum number of log events to return.")
@click.pass_context
def runs_logs(context: click.Context, run_id: str, platform: str | None, levels: tuple[str, ...], phases: tuple[str, ...], limit: int) -> None:
    """Read sanitized structured log events for one Run."""
    result = read_run_logs(ReadRunLogsRequest(run_id=run_id, platform=platform, levels=levels, phases=phases, limit=limit))
    if context.obj["output"] == "human":
        for event in result.events:
            suffix_parts: list[str] = []
            if event.exit_code is not None:
                suffix_parts.append(f"exit={event.exit_code}" + (f"({event.exit_reason})" if event.exit_reason else ""))
            if isinstance(event.primary_failure, dict):
                pf_step = event.primary_failure.get("step_id")
                pf_cat = event.primary_failure.get("category")
                pf_tag = "/".join(part for part in (pf_step, pf_cat) if isinstance(part, str) and part)
                if pf_tag:
                    suffix_parts.append(f"failure={pf_tag}")
            suffix = f"  [{' '.join(suffix_parts)}]" if suffix_parts else ""
            _safe_echo(f"{event.time or '—'}  {event.level or 'info'}  {event.phase or '—'}  {event.tool or event.label or '—'}  {event.status or '—'}  {(event.message or '')[:160]}{suffix}")
    elif context.obj["output"] == "jsonl":
        terminal = {key: value for key, value in result.model_dump(mode="json").items() if key != "events"}
        _emit_terminal(context, terminal, events=[event.model_dump(mode="json") for event in result.events])
    else:
        _emit_terminal(context, result.model_dump(mode="json"))


def _render_doctor(result: object) -> None:
    click.echo(f"Status: {result.status}")
    check_labels = {
        "configuration": "Configuration",
        "runtime": "Runtime",
        "target_configuration": "Target configuration",
        "target_availability": "Target availability",
        "strict_core": "Strict core",
        "provider": "Provider",
        "suggestion_analyzer": "Suggestion analyzer",
        "dynamic_agent": "Dynamic agent",
    }
    command_labels = {
        "case_test": "fsq case test",
        "case_test_suggest": "fsq case test --suggest",
        "case_create": "fsq case create",
    }
    for platform in result.platforms:
        platform_heading = {"macos": "macOS", "ios": "iOS"}.get(platform.platform, platform.platform.capitalize())
        click.echo(f"\n{platform_heading}")
        if platform.prerequisites:
            labels = {
                "adb_cli": "ADB CLI",
                "appium_connect_runtime": "Managed Appium runtime",
                "adb_server": "Existing ADB server",
                "device_connection": "Device connection/authorization",
                "device_selection": "Device selection",
                "application_identifier": "Application ID",
                "application_installation": "Application installation",
                "xcode_installation": "Full Xcode",
                "xcode_developer_directory": "Xcode developer directory",
                "application_path": "Application path",
                "bundle_identifier": "Bundle identifier",
                "windows_sandbox_cli": "Windows Sandbox CLI",
                "windows_sandbox_service": "Windows Sandbox service",
                "windows_sandbox_slot": "Windows Sandbox slot",
                "windows_sandbox_runtime": "Sandbox guest runtime",
            }
            click.echo("  Prerequisites")
            for detail in platform.prerequisites:
                click.echo(f"    {labels.get(detail.identifier, detail.identifier):28} {detail.status}")
                if detail.status != "ready":
                    click.echo(f"      {detail.message}")
                if detail.status != "ready" and detail.action:
                    click.echo(f"      Action: {detail.action}")
                if detail.code:
                    click.echo(f"      Code: {detail.code}")
                for command in detail.commands:
                    click.echo(f"      Run manually: {command}")
        click.echo("  Checks")
        for name in check_labels:
            detail = getattr(platform.checks, name)
            click.echo(f"    {check_labels[name]:22} {detail.status}")
            if detail.status != "ready" and detail.message:
                click.echo(f"      {detail.message}")
            if detail.status != "ready" and detail.action:
                click.echo(f"      Action: {detail.action}")
        click.echo("  Commands")
        for name in command_labels:
            detail = getattr(platform.commands, name)
            click.echo(f"    {command_labels[name]:26} {detail.status}")
            if detail.status != "ready" and detail.message:
                click.echo(f"      {detail.message}")
            if detail.status != "ready" and detail.action:
                click.echo(f"      Action: {detail.action}")
    if getattr(result, "warnings", ()):
        click.echo("\nWarnings")
        for warning in result.warnings:
            click.echo(f"  {warning}")
    if result.actions:
        click.echo("\nActions")
        for action in result.actions:
            click.echo(f"  {action}")


def _inject_result_diagnosis(operation: str, value: object) -> object:
    if operation not in {"quick-test.run", "quick-test.replay", "case.create", "case.test"} or not isinstance(value, dict):
        return value
    if "suite_id" in value and isinstance(value.get("cases"), list):
        return value
    if value.get("diagnosis") is not None:
        return value
    status = str(value.get("status") or "success")
    save_outcome = value.get("save_case_outcome") if isinstance(value.get("save_case_outcome"), str) else None
    if status == "success" and save_outcome not in {"conflict", "naming_failed", "failed"}:
        return value
    diag = build_quick_test_run_diagnosis(
        status=status,
        summary=str(value.get("summary") or f"Quick Test finished with status '{status}'."),
        save_case_outcome=save_outcome,
        repro_case_path=Path(value["candidate_case_path"]) if isinstance(value.get("candidate_case_path"), str) else (Path(value["case_path"]) if isinstance(value.get("case_path"), str) else None),
        report_path=Path(value["report_path"]) if isinstance(value.get("report_path"), str) else None,
        warnings=value.get("warnings") if isinstance(value.get("warnings"), list) else (),
    )
    if diag is None:
        return value
    updated = dict(value)
    updated["diagnosis"] = diag.model_dump(mode="json")
    return updated


def _format_human_lifecycle_notice(*, platform: str, project_cfg: object | None) -> str:
    platform_cfg = project_cfg.platform_config(platform) if project_cfg is not None else None  # type: ignore[union-attr]
    effective_isolation = resolve_effective_isolation(None, getattr(platform_cfg, "isolation", None) if platform_cfg is not None else None)
    inherited = format_inherited_lifecycle_comment(platform, getattr(platform_cfg, "case_lifecycle", None) if platform_cfg is not None else None)
    if inherited is not None:
        return f"Lifecycle: isolation={effective_isolation} | {inherited.removeprefix('# ')}"
    return f"Lifecycle: isolation={effective_isolation} | inherited from fsq.yaml ({platform}): none"


def _emit_human_lifecycle_notice(context: click.Context, *, platform: str, project_cfg: object | None) -> None:
    if context.obj.get("output") != "human":
        return
    _safe_echo(_format_human_lifecycle_notice(platform=platform, project_cfg=project_cfg))


def _machine_result_record(operation: str, payload: object) -> dict[str, object]:
    fields = payload if isinstance(payload, dict) else {}
    status = str(fields.get("status", "success"))
    save_failure = operation in {"quick-test.run", "case.create"} and status == "success" and fields.get("save_case_outcome") in {"conflict", "naming_failed", "failed"}
    verify_obj = fields.get("verify_on_save") if isinstance(fields.get("verify_on_save"), dict) else None
    verify_status = str(verify_obj.get("status")) if verify_obj and isinstance(verify_obj.get("status"), str) else None
    verify_failure = operation in {"quick-test.run", "case.create"} and status == "success" and verify_status not in {None, "success", "skipped"}
    effective_status = "failed" if save_failure else (verify_status if verify_failure and verify_status is not None else status)
    record = result_record(payload, operation=operation, status=effective_status, warnings=fields.get("warnings", []))
    if save_failure and fields.get("save_case_outcome") == "conflict":
        record["error"] = {"code": "case.publication_conflict" if operation == "case.create" else "quick_test.save_case_conflict"}
    return record


def _render_case_suite(value: dict[str, Any]) -> None:
    click.echo(f"Case suite: {value['status']} ({value['passed']}/{value['total']} passed)")
    for label, key in (("Suite result", "suite_result_path"), ("JUnit", "junit_xml_path"), ("Markdown summary", "markdown_summary_path")):
        if value.get(key):
            click.echo(f"{label}: {value[key]}")
    for case in value.get("cases", ()):
        click.echo(f"{case['status']}: {case['case_path']}")
        if case["status"] != "success" and case.get("summary"):
            click.echo(f"  {case['summary']}")
        for label, key in (("Report", "report_path"), ("Suggestions", "suggestion_path"), ("Candidate Case", "candidate_case_path")):
            if case.get(key):
                click.echo(f"  {label}: {case[key]}")
        for warning in case.get("warnings", ()):
            click.echo(f"  Warning: {warning}")
    for warning in value.get("warnings", ()):
        click.echo(f"Warning: {warning}")


def _emit(context: click.Context, value: object) -> None:
    output = context.obj["output"]
    operation = _context_operation(context)
    enriched = _inject_result_diagnosis(operation, value) if output != "human" else value
    if output == "human":
        if operation == "case.test" and isinstance(enriched, dict) and "suite_id" in enriched:
            _render_case_suite(enriched)
        elif isinstance(enriched, list):
            for item in enriched:
                _echo_json(item) if isinstance(item, dict) else _safe_echo(item)
        else:
            _echo_json(enriched, indent=2, default=str)
    else:
        _echo_json(_machine_result_record(operation, enriched), default=str)


def _emit_terminal(context: click.Context, value: object, *, events: list[dict[str, object]] | None = None) -> None:
    if context.obj["output"] == "jsonl":
        operation = _context_operation(context)
        for event in events or []:
            _echo_json(event_record(event, operation=operation), default=str)
    _emit(context, value)


def _attach_guest_exit_code_details(details: dict[str, object], exit_code: int) -> None:
    details["guest_exit_code"] = exit_code
    described = describe_windows_exit_code(exit_code)
    if "hex" in described:
        details["guest_exit_code_hex"] = described["hex"]
    if "name" in described:
        details["guest_exit_code_name"] = described["name"]


def _emit_sandbox_outcome(context: click.Context, outcome: object) -> None:
    record = getattr(outcome, "terminal_record", None)
    exit_code = int(getattr(outcome, "exit_code", ExitCode.INTERNAL))
    stderr_text = str(getattr(outcome, "stderr_text", "") or "").strip()
    if not isinstance(record, dict) or record.get("type") not in {"result", "error"}:
        if exit_code == ExitCode.INTERRUPTED:
            _application_error(
                context,
                ApplicationError(
                    code=ApplicationErrorCode.RUN_CANCELLED,
                    category=ApplicationErrorCategory.INTERNAL,
                    message="Windows Sandbox execution was interrupted before a terminal result was available.",
                ),
            )
        details: dict[str, object] = {
            "stage": "guest_result",
            "exception_type": "SandboxMissingTerminalRecordError",
            "has_guest_stderr": bool(stderr_text),
        }
        _attach_guest_exit_code_details(details, exit_code)
        guest_exc_type = extract_safe_stderr_exception_type(stderr_text) if stderr_text else None
        if guest_exc_type:
            details["guest_exception_type"] = guest_exc_type
        _application_error(
            context,
            ApplicationError(
                code=ApplicationErrorCode.INTERNAL_ERROR,
                category=ApplicationErrorCategory.INTERNAL,
                message="Windows Sandbox execution ended without a structured FSQ terminal record.",
                action="Inspect Run artifacts and retry.",
                details=details,
            ),
        )
    rec_type = record.get("type")
    if rec_type == "error":
        err = record.get("error") if isinstance(record.get("error"), dict) else {}
        code_raw = err.get("code", ApplicationErrorCode.INTERNAL_ERROR.value)
        cat_raw = err.get("category", ApplicationErrorCategory.INTERNAL.value)
        try:
            code = ApplicationErrorCode(str(code_raw))
        except ValueError:
            code = ApplicationErrorCode.INTERNAL_ERROR
        try:
            category = ApplicationErrorCategory(str(cat_raw))
        except ValueError:
            category = ApplicationErrorCategory.INTERNAL
        details = dict(err["details"]) if isinstance(err.get("details"), dict) else {}
        app_error = ApplicationError(
            code=code,
            category=category,
            message=str(err.get("message") or "Windows Sandbox execution failed."),
            action=str(err["action"]) if err.get("action") else None,
            details=details,
        )
        fallback_exit = _error_exit_code(app_error)
        if exit_code != 0 and exit_code not in _VALID_CLI_EXIT_CODES:
            _attach_guest_exit_code_details(app_error.details, exit_code)
        effective_exit = _normalize_cli_exit_code(exit_code, fallback_exit) if exit_code != 0 else int(fallback_exit)
        _application_error(context, app_error, exit_code_override=effective_exit)
    payload = record.get("result")
    _emit_terminal(context, payload)
    if exit_code != 0:
        result_status = str(payload.get("status", "failed")) if isinstance(payload, dict) else "failed"
        if result_status == "success":
            fallback_result_exit = ExitCode.INTERNAL
        else:
            fallback_result_exit = _case_exit_code(result_status)
        normalized_exit = _normalize_cli_exit_code(exit_code, fallback_result_exit)
        if result_status == "success" and exit_code not in _VALID_CLI_EXIT_CODES and context.obj["output"] == "human":
            diag_details: dict[str, object] = {}
            _attach_guest_exit_code_details(diag_details, exit_code)
            rendered = _format_exit_code_value(diag_details, "guest")
            if rendered is not None:
                click.echo(f"Guest Exit Code: {rendered} (normalized to exit {normalized_exit}, {_exit_code_label(normalized_exit)})", err=True)
        raise click.exceptions.Exit(normalized_exit)


def _emit_human_error(error: ApplicationError, exit_code: int) -> None:
    _safe_echo(f"Error: {error.message}", err=True)
    _safe_echo(f"Code: {error.code.value} (exit {exit_code}, {_exit_code_label(exit_code)})", err=True)
    if error.action:
        _safe_echo(f"Action: {error.action}", err=True)
    _emit_safe_internal_diagnostic(error)


def _application_error(context: click.Context, error: ApplicationError, *, exit_code_override: int | None = None) -> None:
    resolved_exit = _normalize_cli_exit_code(exit_code_override, _error_exit_code(error)) if exit_code_override is not None else int(_error_exit_code(error))
    if context.obj["output"] == "human":
        _emit_human_error(error, resolved_exit)
    else:
        try:
            _echo_json(_error_record_with_diagnosis(error, operation=_context_operation(context)), default=str)
        except OSError as exc:
            raise click.exceptions.Exit(ExitCode.INTERNAL) from exc
    raise click.exceptions.Exit(resolved_exit)


def _valid_native_timing(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value) and value > 0
    except OverflowError:
        return False


def _format_exit_code_value(details: dict[str, object], prefix: str) -> str | None:
    code = details.get(f"{prefix}_exit_code")
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    hex_code = details.get(f"{prefix}_exit_code_hex")
    name = details.get(f"{prefix}_exit_code_name")
    if not isinstance(hex_code, str) or not hex_code:
        described = describe_windows_exit_code(code)
        hex_code = described.get("hex")
        name = name if isinstance(name, str) and name else described.get("name")
    tags = [part for part in (hex_code, name) if isinstance(part, str) and part]
    if tags:
        return f"{code} ({', '.join(tags)})"
    return str(code)


def _emit_safe_internal_diagnostic(error: ApplicationError) -> None:
    if error.details.get("provider") == "github_copilot":
        diagnostic = error.details.get("diagnostic")
        if isinstance(diagnostic, dict):
            for key in ("stage", "error_code", "http_status", "elapsed_seconds", "expires_at", "remaining_seconds", "poll_interval_seconds", "poll_attempts", "last_http_status", "last_oauth_error"):
                if key in diagnostic:
                    click.echo(f"{key}: {diagnostic[key]}", err=True)
        return
    emitted_reason = False
    if error.code.value.startswith("quick_test.") and error.details:
        target_name = error.details.get("target_name")
        reason = error.details.get("reason")
        url = error.details.get("url")
        candidates = error.details.get("candidates")
        if isinstance(target_name, str) and target_name:
            click.echo(f"Target: {target_name}", err=True)
        if isinstance(reason, str) and reason:
            click.echo(f"Reason: {reason}", err=True)
            emitted_reason = True
        if isinstance(url, str) and url:
            click.echo(f"URL: {url}", err=True)
        if isinstance(candidates, list) and candidates:
            labels = []
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                item_id = item.get("id")
                label = item.get("label") or item.get("candidate_id") or ""
                if isinstance(item_id, str) and item_id:
                    labels.append(f"{item_id} ({label})" if label and label != item_id else item_id)
                elif label:
                    labels.append(str(label))
            if labels:
                click.echo(f"Candidates: {', '.join(labels)}", err=True)
    if not error.details:
        return
    run_id = error.details.get("run_id")
    if isinstance(run_id, str) and run_id:
        click.echo(f"Run: {run_id}", err=True)
    stage = error.details.get("stage")
    if isinstance(stage, str) and stage:
        click.echo(f"Stage: {stage}", err=True)
    if not emitted_reason:
        reason = error.details.get("reason")
        if isinstance(reason, str) and reason:
            click.echo(f"Reason: {reason}", err=True)
    for prefix, label in (("wsb", "WSB Exit Code"), ("exec", "Sandbox Exec Exit Code"), ("guest", "Guest Exit Code")):
        rendered = _format_exit_code_value(error.details, prefix)
        if rendered is not None:
            click.echo(f"{label}: {rendered}", err=True)
    exception_type = error.details.get("exception_type")
    guest_exception_type = error.details.get("guest_exception_type")
    bootstrap_exception_type = error.details.get("bootstrap_exception_type")
    if isinstance(exception_type, str) and exception_type:
        extra_parts: list[str] = []
        if isinstance(guest_exception_type, str) and guest_exception_type:
            extra_parts.append(guest_exception_type)
        if isinstance(bootstrap_exception_type, str) and bootstrap_exception_type:
            extra_parts.append(f"bootstrap: {bootstrap_exception_type}")
        if extra_parts:
            click.echo(f"Diagnostic: {exception_type} ({', '.join(extra_parts)})", err=True)
        else:
            click.echo(f"Diagnostic: {exception_type}", err=True)
    elif isinstance(guest_exception_type, str) and guest_exception_type:
        click.echo(f"Diagnostic: {guest_exception_type}", err=True)
    elif isinstance(bootstrap_exception_type, str) and bootstrap_exception_type:
        click.echo(f"Diagnostic: bootstrap: {bootstrap_exception_type}", err=True)


def _error_exit_code(error: ApplicationError) -> ExitCode:
    if error.code == ApplicationErrorCode.RUN_CANCELLED:
        return ExitCode.INTERRUPTED
    mapping = {
        "request_validation": ExitCode.USAGE,
        "configuration": ExitCode.CONFIGURATION,
        "unavailable": ExitCode.UNAVAILABLE,
        "internal": ExitCode.INTERNAL,
    }
    return mapping[error.category.value]


def _validate_sandbox_suite_inputs(request: QuickTestSuiteReplayRequest) -> None:
    if request.device is not None or request.url is not None:
        raise click.UsageError("Windows Sandbox execution does not accept --device or --url.")
    exports = [(request.current_directory / path).resolve() for path in (request.junit_xml_path, request.markdown_summary_path) if path is not None]
    if not exports:
        return
    store_root = resolve_run_store_root()
    if len(set(exports)) != len(exports) or any(is_fsq_case_file(path) or path in request.case_paths or path.is_relative_to(store_root) for path in exports):
        raise click.UsageError("Suite report destinations must use distinct non-Case paths outside the internal Run store.")


def _stdout_is_tty() -> bool:
    isatty = getattr(sys.stdout, "isatty", None)
    return bool(callable(isatty) and isatty())


class _InteractiveAuthOscGuard:
    """Ensure interactive human auth OSC 7501 always terminates with done or error."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled
        self._prompted = False

    def blocked_auth(self) -> None:
        self._prompted = True
        emit_osc_7501("blocked", kind="auth", enabled=self._enabled)

    def working(self) -> None:
        emit_osc_7501("working", enabled=self._enabled)

    def __enter__(self) -> "_InteractiveAuthOscGuard":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self._prompted:
            emit_osc_7501("done" if exc_type is None else "error", enabled=self._enabled)


class _ExecutionProgress:
    """Progress callback adapter selecting JSONL, interactive TTY Rich timeline, or plain human lines."""

    def __init__(self, *, output: str, operation: str, interactive_tty: bool) -> None:
        self._output = output
        self._operation = operation
        self._timeline = RichTimelineProgress(stream=sys.stdout, enable_osc=True) if output == "human" and interactive_tty else None

    def start(self) -> None:
        if self._timeline is not None:
            self._timeline.start()

    def __call__(self, event: dict[str, object]) -> None:
        if self._output == "jsonl":
            _echo_json(event_record(event, operation=self._operation), default=str)
        elif self._timeline is not None:
            self._timeline(event)
        elif self._output == "human":
            _safe_echo(event.get("message") or event.get("title") or event.get("phase", ""))

    def finish(self, *, ok: bool = True) -> None:
        if self._timeline is not None:
            self._timeline.finish(ok=ok)

    def __enter__(self) -> "_ExecutionProgress":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.finish(ok=exc_type is None)


def _execution_progress(context: click.Context) -> _ExecutionProgress:
    output = context.obj["output"]
    operation = _context_operation(context)
    return _ExecutionProgress(output=output, operation=operation, interactive_tty=_stdout_is_tty())


def _context_operation(context: click.Context) -> str:
    parts: list[str] = []
    current: click.Context | None = context
    while current is not None and current.parent is not None:
        parts.append(current.info_name or current.command.name or "unknown")
        current = current.parent

    return ".".join(reversed(parts)) or "fsq"


main.add_command(make_sandbox_group(emit_terminal=_emit_terminal, emit_error=_application_error))
