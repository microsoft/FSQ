# Web Browser Testing and Provider-Free Fallback

## Readiness and Session Preflight

On Linux desktops, verify `DISPLAY` or `WAYLAND_DISPLAY` is set in the environment before
non-headless browser runs; stop early and report the session blocker when absent.

Check Web readiness and proceed when zero checks are `unavailable` or `error`:

`fsq --output json --non-interactive doctor --platform web`

## Target Selection and URL Rules (`--platform web`)

- Select a Chromium browser channel (`chromium`, `chrome`, `chrome-beta`, `chrome-dev`,
  `chrome-canary`, `msedge`, `msedge-beta`, `msedge-dev`, `msedge-canary`) via
  `--target-id "<target-id>"`. When omitted, FSQ auto-selects the sole ready channel; if
  multiple channels are available, list them for the user instead of guessing. For `case test`,
  override the browser channel with `--device "<target-id>"` if needed.
- Pass a known starting HTTP(S) URL verbatim via `--url "<exact-url>"` (or `target.url` with
  `target.device_id` in `--spec -`), keeping actions and checkable assertions in `--goal`.
  Preserve exact URLs and query fragments without reconstruction.
- **Never pass `--app` or `--sandbox` on Web**.

Standard Web creation template (pass `--save "<module>/<slug>"` when destination is known):

`fsq --output jsonl --non-interactive case create --platform web --target-id "<target-id>" --url "<exact-url>" --goal "<confirmed-goal>"`

## Explicit Provider-Free Web Troubleshooting Fallback

Use `assets/getting-started.web.fsq.yaml` **only** when the user explicitly selects
provider-free Web troubleshooting, never as a prerequisite for a normal Goal:

1. Resolve `assets/getting-started.web.fsq.yaml` to an exact absolute path relative to the
   directory containing the currently loaded `SKILL.md`.
2. Check Web readiness and static Case validity before replay:

   `fsq --output json --non-interactive doctor --platform web`

   `fsq case format "<exact-case-path>" --check --json`

3. Disclose replay effects, obtain explicit user confirmation, and run the unchanged file at
   most once without `--suggest` or configuring a Provider:

   `fsq --output json --non-interactive case test "<exact-case-path>"`
