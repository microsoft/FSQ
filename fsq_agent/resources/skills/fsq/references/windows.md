# Windows Desktop and Windows Sandbox

## Desktop GUI Session Preflight and `doctor`

Both host Windows automation and `--sandbox wsb` require an unlocked interactive desktop
session. Verify the current process Session ID is non-zero; Session 0 and headless service
runners cannot drive desktop UI or start Windows Sandbox -- stop early and report the blocker.

Check Windows readiness (and disposable WSB readiness when `--sandbox wsb` or
`windows.sandbox: wsb` applies):

`fsq --output json --non-interactive doctor --platform windows`

`fsq --output json --non-interactive doctor --sandbox wsb`

`doctor --sandbox wsb` checks **disposable-slot** readiness (`windows_sandbox_slot` reports
`unavailable` / `windows.sandbox_busy` when a live warm sandbox already occupies the slot). When
`windows_sandbox_slot` is busy, inspect the live instance via `fsq sandbox status --json`: if it
is `running` with healthy `ExistingLogin` (FSQ-owned), proceed (`case create` and `case test`
with `--sandbox wsb` attach to it automatically); if it is `unmanaged_wsb_running` or `stale`,
stop and report the occupied slot without touching it. Otherwise proceed when zero checks are
`unavailable` or `error` (`pending` app-level checks before target binding are normal). Enabling
the Windows Sandbox OS feature plus reboot, first-launch `WindowsSandbox.exe`, and VC++
redistributables are manual operator steps only.

## Target and Application Identity Rules

- Specify the target via `--app "<app-target>"`, supporting the 7 built-in preset IDs (`edge`,
  `edge-beta`, `edge-dev`, `edge-canary`, `chrome`, `notepad`, `calculator`) or a local `.exe`
  executable path (pass a resolved **absolute path** whenever the `.exe` is outside
  `<project-root>`).
- **Never pass `--target-id` or `--url` on Windows** (both fail validation with `exit 2`); for
  desktop browsers, place target URLs in `--goal` or `target.launch_args`.

## Host Direct vs `--sandbox wsb` Isolation

- **Host direct**: drives windows on the active desktop and captures keyboard and mouse focus.
- **`--sandbox wsb`**: runs inside an isolated VM. Disclose mapped host paths and `ro`/`rw`
  permissions first; when `--app` is a local `.exe` and `mounts` are omitted, FSQ automatically
  maps its parent directory read-only to `C:\fsq_app`.

## Structured `--spec -` Template (PowerShell Here-String)

Use `--spec -` when passing `launch_args`, `window_title_re`, custom `sandbox.mounts` or
`sandbox.setup`, or `save_case: false` (`target.app_id` and `target.app_path` are mutually
exclusive):

```powershell
@'
{
  "platform": "windows",
  "goal": "Verify toolbar visibility persists across relaunch.",
  "target": {
    "app_path": "D:\\builds\\app.exe",
    "launch_args": ["--lang=en-US"],
    "window_title_re": ".*Contoso.*"
  },
  "sandbox": {
    "backend": "wsb",
    "mounts": [{"host": "D:\\builds", "guest": "C:\\fsq_app", "readonly": true}],
    "setup": ["cmd /c echo ready"]
  },
  "save_case": false
}
'@ | fsq --output jsonl --non-interactive case create --spec -
```

## Warm Windows Sandbox Lifecycle

Checking live instance state with `fsq sandbox status --json` is an ordinary status check (both
`doctor --sandbox wsb` and `sandbox status` clean up expired or dead FSQ-owned leases while
leaving active leases and unmanaged VMs untouched). Only **lifecycle mutations**
(`fsq sandbox start --backend wsb --app "<app-target>"`,
`fsq sandbox mount --backend wsb "<host-dir>" "<guest-dir>"`, `start --reset`, or
`fsq sandbox stop --json`) require explicit user request, prior disclosure of mapped host paths,
`ro`/`rw` permissions, and `--setup` commands, and user confirmation; never stop an unmanaged VM
or stop/reset another session's managed instance without explicit user authorization.
