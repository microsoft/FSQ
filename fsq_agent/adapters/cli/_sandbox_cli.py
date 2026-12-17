# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import re
from collections.abc import Callable
from pathlib import Path

import click

from fsq_agent.application import ApplicationError, ApplicationErrorCategory, ApplicationErrorCode
from fsq_agent.application.contracts.quick_test import QuickTestSandboxMount, QuickTestSandboxSpec
from fsq_agent.config import load_project_config
from fsq_agent.models import ConfigurationError

from . import _windows_sandbox

_BACKENDS = click.Choice(["wsb"], case_sensitive=False)
_START_MOUNT = re.compile(r"(?P<host>(?:[A-Za-z]:)?[^:]+):(?P<guest>(?:[A-Za-z]:[/\\]|[/\\]{2})[^:]*)(?::(?P<mode>ro|rw))?")
_TTL = re.compile(r"([0-9]+)([smh])")
_TTL_MULTIPLIERS = {"s": 1, "m": 60, "h": 3600}


def _ttl_seconds(value: str) -> int:
    if value == "0":
        return 0
    match = _TTL.fullmatch(value)
    if match is not None:
        digits, unit = match.groups()
        try:
            seconds = int(digits) * _TTL_MULTIPLIERS[unit]
            if seconds > 0:
                float(seconds)  # The host lease uses a floating-point timestamp.
                return seconds
        except (ValueError, OverflowError):
            pass
    raise click.BadParameter("Use a positive duration such as 30s, 5m, or 1h, or 0 to disable expiry.", param_hint="--ttl")


def _mount(host: str, guest: str, *, readonly: bool) -> QuickTestSandboxMount:
    if not host.strip() or any(ord(char) < 32 or ord(char) == 127 for char in host):
        raise click.UsageError("The mount host directory must be non-blank and free of control characters.")
    return QuickTestSandboxMount(host=Path(host), guest=guest, readonly=readonly)


def _start_mount(value: str) -> QuickTestSandboxMount:
    match = _START_MOUNT.fullmatch(value)
    if match is None:
        raise click.BadParameter("Use HOST:GUEST[:ro|rw].", param_hint="--mount")
    return _mount(match["host"], match["guest"], readonly=match["mode"] != "rw")


def _start_app(app: str | None, *, base: Path) -> str | None:
    if app is None:
        return None
    if not app.strip() or any(ord(char) < 32 or ord(char) == 127 for char in app):
        raise click.BadParameter("Provide a bundled Windows preset or an existing local .exe.", param_hint="--app")
    app = app.strip()
    if _windows_sandbox._is_windows_preset_id(app):
        return app
    try:
        candidate = (base / app).resolve()
        if candidate.suffix.casefold() == ".exe" and candidate.is_file():
            return str(candidate)
    except (OSError, ValueError):
        pass
    raise click.BadParameter("Provide a bundled Windows preset or an existing local .exe.", param_hint="--app")


def make_sandbox_group(*, emit_terminal: Callable[..., None], emit_error: Callable[..., None]) -> click.Group:
    """Build lifecycle commands using the host CLI's protocol."""

    def run(context: click.Context, operation: Callable[[], dict]) -> None:
        try:
            value = operation()
        except ApplicationError as error:
            if error.code == ApplicationErrorCode.RUN_CANCELLED:
                exit_code = 130
            elif error.category == ApplicationErrorCategory.REQUEST_VALIDATION:
                exit_code = 2
            else:
                exit_code = 4
            emit_error(context, error, exit_code_override=exit_code)
        except OSError as exc:
            emit_error(
                context,
                ApplicationError(
                    code=ApplicationErrorCode.ENVIRONMENT_UNAVAILABLE,
                    category=ApplicationErrorCategory.UNAVAILABLE,
                    message="The managed Windows Sandbox operation could not complete.",
                    action="Check Windows Sandbox readiness and verify the host paths are accessible.",
                    details={"exception_type": type(exc).__name__},
                ),
                exit_code_override=4,
            )
        else:
            emit_terminal(context, value)

    @click.group("sandbox")
    def sandbox_group() -> None:
        """Manage a reusable Windows Sandbox."""

    @sandbox_group.command()
    @click.option("--backend", type=_BACKENDS, help="Select wsb, or use windows.sandbox in fsq.yaml.")
    @click.option("--app", help="Bundled Windows preset or local .exe (defaults to windows.app in fsq.yaml).")
    @click.option("--mount", "mounts", multiple=True, metavar="HOST:GUEST[:ro|rw]", help="Map a host directory; defaults to read-only.")
    @click.option("--setup", multiple=True, help="Ordered guest setup command; repeat to run multiple commands.")
    @click.option("--ttl", default="1h", show_default=True, help="Idle lifetime (s, m, h); 0 disables expiry.")
    @click.option("--reset", is_flag=True, help="Rebuild only the verified FSQ-managed instance.")
    @click.pass_context
    def start(context: click.Context, backend: str | None, app: str | None, mounts: tuple[str, ...], setup: tuple[str, ...], ttl: str, reset: bool) -> None:
        """Start or renew the managed Windows Sandbox."""
        cwd = Path.cwd()
        project = None
        if backend is None or app is None:
            try:
                project = load_project_config(cwd)
            except ConfigurationError as exc:
                raise click.UsageError(str(exc)) from exc
        windows = project.windows if project is not None else None
        if backend is None and (windows is None or windows.sandbox is None):
            raise click.UsageError("Select --backend wsb or set windows.sandbox: wsb in fsq.yaml.")
        app_base = cwd
        if app is None and project is not None and windows is not None:
            app = windows.app
            app_base = project.root_dir
        app = _start_app(app, base=app_base)
        spec = QuickTestSandboxSpec(mounts=[_start_mount(raw) for raw in mounts], setup=list(setup))
        ttl_seconds = _ttl_seconds(ttl)
        run(
            context,
            lambda: _windows_sandbox.start_managed_windows_sandbox(
                current_directory=cwd,
                app=app,
                sandbox_spec=spec,
                ttl_seconds=ttl_seconds,
                reset=reset,
            ),
        )

    @sandbox_group.command()
    @click.option("--backend", type=_BACKENDS, required=True, help="Select the sandbox backend.")
    @click.option("--rw", is_flag=True, help="Allow the guest to write to the host directory.")
    @click.argument("host")
    @click.argument("guest")
    @click.pass_context
    def mount(context: click.Context, backend: str, rw: bool, host: str, guest: str) -> None:
        """Add a host directory mapping to the live managed instance."""
        mount_spec = _mount(host, guest, readonly=not rw)
        run(context, lambda: _windows_sandbox.mount_managed_windows_sandbox(current_directory=Path.cwd(), mount=mount_spec))

    @sandbox_group.command()
    @click.option("--backend", type=_BACKENDS, help="Filter by sandbox backend.")
    @click.option("--json", "json_output", is_flag=True, help="Return a terminal JSON envelope.")
    @click.pass_context
    def status(context: click.Context, backend: str | None, json_output: bool) -> None:
        """Report live Windows Sandbox ownership and readiness."""
        if json_output:
            context.obj["output"] = "json"
        run(context, _windows_sandbox.status_managed_windows_sandbox)

    @sandbox_group.command()
    @click.option("--backend", type=_BACKENDS, help="Filter by sandbox backend.")
    @click.option("--json", "json_output", is_flag=True, help="Return a terminal JSON envelope.")
    @click.pass_context
    def stop(context: click.Context, backend: str | None, json_output: bool) -> None:
        """Stop only the verified FSQ-managed Windows Sandbox."""
        if json_output:
            context.obj["output"] = "json"
        run(context, _windows_sandbox.stop_managed_windows_sandbox)

    return sandbox_group
