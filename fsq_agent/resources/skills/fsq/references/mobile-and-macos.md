# macOS, Android, and iOS Testing

`macos`, `android`, and `ios` share the `appium-connect-agent` managed runtime
(`~/.appium-connect-agent/`).

## Readiness Check

Run `fsq --output json --non-interactive doctor --platform "<platform>"` (`macos`, `android`,
or `ios`; proceed when zero checks are `unavailable` or `error`, as `pending` app-level checks
before target binding are normal). **Never pass `--url` or `--sandbox`** on these platforms.

## Tier 1: Shared User-Space Managed Appium Initialization

When `doctor` reports `~/.appium-connect-agent/` uninitialized or missing its platform driver,
disclose the exact command, obtain explicit user confirmation, and execute `doctor`'s
initialization call strictly through the `uv` tool Python environment for `fsq-agent`:

- Windows PowerShell (Android): `& "$(uv tool dir)\fsq-agent\Scripts\python.exe" -c "..."`
- macOS / Linux: `"$(uv tool dir)/fsq-agent/bin/python" -c "..."`

Run the exact `Runtime(LocalSettings()).install(InstallRequest())` call reported by `doctor`,
plus `ensure_managed_driver('mac2')` on macOS or `ensure_managed_driver('xcuitest')` on iOS
when reported. Never invoke bare system `python` or `uv run python`; if
`$(uv tool dir)/fsq-agent` is absent, migrate the CLI install to `uv tool` first. Re-run
`doctor` to confirm zero `unavailable` or `error` checks.

## Per-Platform Target Rules and Tier 2 Manual Prerequisites

Never run `sudo` or privileged installers, and never collect signing values in chat.

### macOS (`--platform macos`)

- Pass bundle ID or resolved absolute `.app` path via `--app "<app-target>"`; **never pass
  `--target-id`**.
- Full Xcode (`sudo xcode-select`) and macOS Accessibility / Automation permissions are manual
  operator steps.

`fsq --output jsonl --non-interactive case create --platform macos --app "<app-target>" --goal "<confirmed-goal>"`

### Android (`--platform android`)

- Pass package ID via `--app "<package-id>"` and device serial via `--target-id "<serial>"`
  (sole online authorized device is auto-selected when omitted; ask the user when multiple
  devices are connected). Override replay device with `--device "<serial>"` on `case test` if
  needed.
- Starting `adb` and approving USB debugging are manual operator steps.

`fsq --output jsonl --non-interactive case create --platform android --target-id "<serial>" --app "<package-id>" --goal "<confirmed-goal>"`

### iOS (`--platform ios`)

- Pass Simulator or physical-device UDID via `--target-id "<udid>"` (or `--device "<udid>"` on
  `case test`), and pass bundle ID via `--app "<app-target>"` (Simulators also accept an
  absolute local `.app` path).
- Full Xcode is manual guidance. If a physical device is blocked on `wda_signing`, direct the
  user to configure local `~/.fsq/ios-signing.yaml` privately (never request signing values in
  chat); when physical-device app enumeration is unavailable, pass only an exact user-supplied
  bundle ID and note that installation is unverified.

`fsq --output jsonl --non-interactive case create --platform ios --target-id "<udid>" --app "<app-target>" --goal "<confirmed-goal>"`
