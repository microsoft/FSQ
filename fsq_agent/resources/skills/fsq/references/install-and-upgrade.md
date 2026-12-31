# FSQ Installation and Upgrade

Consult this guide only when `fsq` is unavailable or the user explicitly requests installing
or upgrading FSQ. Disclose exact commands and environment or file effects, and obtain one
explicit user confirmation before mutating anything.

## Three-Branch `PATH` Probe

Before installing anything, locate an existing `fsq` binary in order:

1. **Direct probe**: run `fsq --output json --non-interactive --version`. If it succeeds,
   invoke `fsq` directly with zero prefix.
2. **Environment `PATH` refresh**: if the direct probe fails, refresh the subprocess `PATH`
   from the current OS user/machine `PATH` plus `$HOME/.local/bin` (and the output of
   `uv tool dir --bin` when `uv` is installed), then re-run
   `fsq --output json --non-interactive --version`. When found, prepend that `PATH` refresh
   to `fsq` subprocess calls in this session instead of reinstalling.
3. **Absent**: only when `fsq` remains absent across both probes, proceed to `uv`-managed
   installation after user confirmation.

## Pure `uv` Install and Upgrade

Standardize user-space CLI management on `uv tool`:

- **Install `uv` if missing** (after disclosing the command and receiving user confirmation):
  - Windows:
    `winget install --id=AstralSoftware.uv -e --accept-source-agreements --accept-package-agreements`
    (fallback when `winget` is unavailable:
    `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`).
  - macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`.
- **Fresh install**: run `uv tool install fsq-agent`.
- **Upgrade an existing `fsq`**: inspect the resolved `fsq` executable path before mutating:
  - **Existing `uv tool` install**: run `uv tool upgrade fsq-agent`.
  - **Legacy `pip` install**: after user confirmation, uninstall the `pip` copy first, then
    run `uv tool install fsq-agent`. If shared bin shims (such as `~/.local/bin`) conflict,
    take ownership via `uv tool install --force fsq-agent` (never run `pip uninstall`
    afterward) and prepend `uv tool dir --bin` to the current subprocess `PATH`.
- **Finalize**: run `uv tool update-shell` and verify the active binary:

`fsq --output json --non-interactive --version`

## Workspace Skill Copy Refresh

Whether to refresh `.agents/skills/fsq/` depends on how this Skill is hosted:

- **Workspace-local Skill copy** (`<workspace-root>/.agents/skills/fsq/` exists, or the user
  explicitly requests a workspace-local Skill bootstrap): run from `<workspace-root>`:

`fsq init --agent skill`

Review per-file `created`, `updated`, `unchanged`, and `skipped` results plus any `.bak.*`
backup paths (`--no-overwrite` skips existing files rather than upgrading them), then ask the
user to reload skills or start a new session.

- **External plugin or host-managed Skill** (`<workspace-root>/.agents/skills/fsq/` does not
  exist): **never** run `fsq init --agent skill`. Keep the workspace clean and resolve bundled
  assets relative to the loaded `SKILL.md` directory.
