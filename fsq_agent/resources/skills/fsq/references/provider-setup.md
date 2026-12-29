# Provider Setup

Inspect active user-level Provider readiness before changing configuration:

`fsq --output json --non-interactive providers status`

When `status` is `ready` and the user did not ask to switch providers or models, keep the
active configuration unchanged. Provider-free `case test` runs without `assertWithAI` or
`--suggest` require no configured Provider.

## Preferred Secret-Free Setup: GitHub Copilot (`--gh`)

Reuse an authenticated local GitHub CLI session without touching tokens:

1. Probe `gh` authentication in a subprocess with `GH_TOKEN` and `GITHUB_TOKEN` temporarily
   cleared:
   `gh auth status --hostname github.com`
2. Confirm an active OAuth login (`gho_` or `github_pat_` compatible session; `ghp_` classic
   PATs are unsupported). **Never** run gh auth token or pass `--show-token`.
3. If `gh` is unauthenticated, ask the user to run `gh auth login` in their own terminal first.
4. Once eligible, disclose the command and obtain explicit user confirmation to run:

`fsq --output json --non-interactive providers configure github_copilot --gh`

This mode natively supports host-to-guest credential snapshot sync for `--sandbox wsb` without
requiring `gh` inside Windows Sandbox.

## Alternative Secret-Free Setup: Azure OpenAI (`--credential`)

Use Microsoft Entra ID `DefaultAzureCredential` **only** when the user explicitly requests
Entra ID credential auth, supplies `<base-url>` and `<deployment>`, and Windows Sandbox
(`--sandbox wsb` or `windows.sandbox: wsb` in `fsq.yaml`) is **not** active (`azure_openai`
`credential` mode and WSB are mutually exclusive). Disclose the command and obtain user
confirmation before running:

`fsq --output json --non-interactive providers configure azure_openai --credential --base-url "<base-url>" --model "<deployment>"`

## API-Key and Interactive Device Flow Providers

For `openai`, `deepseek`, `google_gemini`, `kimi`, `azure_openai` key mode, or interactive
`github_copilot` Device Flow:

- Never ask for API keys or tokens in chat, read auth files, or pass `--api-key`.
- Direct the user to configure privately in their own terminal (`providers configure ...`) or
  local FSQ Settings UI, then re-verify with
  `fsq --output json --non-interactive providers status`.
