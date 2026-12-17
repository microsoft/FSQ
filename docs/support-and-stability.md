# Support, Stability, and Privacy

FSQ is alpha software for evaluation and early contribution, not a 1.0 compatibility commitment.

## Stability

- CLI details, Case authoring, Python APIs, and Control Plane transport may evolve before 1.0.
- Breaking changes are described in release notes and the changelog once published.
- Generated candidate Cases are review inputs, not automatically trusted regression assets.

## Supported environment

Package metadata supports Python 3.11, 3.12, and 3.13. CI currently tests Python 3.11 on Linux and Python 3.13 on Linux, macOS, and Windows; Python 3.12 is supported but does not have a dedicated CI matrix cell. Web, Android, Windows, and macOS require external applications, devices, or services. The current Providers are OpenAI (official API), DeepSeek (official Responses API), Google Gemini (Developer API), Kimi (China or Global Responses API), GitHub Copilot, and Azure OpenAI.

Direct OpenAI uses Responses with account-visible GPT-5-or-later general models, excluding specialized and mini/nano variants. Model discovery is not proof of every runtime capability; perform the explicit saved connection test. Custom OpenAI-compatible endpoints and Chat Completions are not supported. Existing Azure/GitHub v2/v3 user configuration remains readable; version 3 also supports `type: openai`. Older FSQ binaries without that discriminator cannot read an active OpenAI configuration. Historical release notes describe their released versions rather than the current Provider set.

DeepSeek uses the existing stateless Responses backend with the fixed official endpoint and a dedicated local key. Discovery admits `deepseek-flash`, exact versioned Flash ids from 4.1 onward, and exact versioned Pro ids from 4.0 onward without an upper version bound. This family rule is selection eligibility, not proof of every feature, image support, or permanent wire compatibility. Custom endpoints, capability probes, automatic model substitution, image-specific retry, and Provider fallback are unsupported. Version 3 supports `type: deepseek`; select another Provider before downgrading to a binary without this discriminator.

Google Gemini uses the exactly pinned Google GenAI SDK, native stateless Interactions, and an AI Studio API key. Eligible models have stable exact Gemini 3-or-later Flash/Pro ids and content-generation metadata; Preview, latest aliases, Lite, media, embedding, and specialized agents are excluded. Discovery is complete and bounded, but does not establish every model feature or account quota. Real-client tests use controlled HTTP/SSE; live-service smoke evidence is reported separately and requires dedicated credentials. Vertex AI, ADC, service accounts, custom Gemini endpoints, and automatic Provider fallback are unsupported. Version 3 supports `type: google_gemini`; before downgrading to a binary without this discriminator, use a compatible release to select another Provider.

## Local data and privacy

Project Cases and optional `fsq.yaml` remain local. Provider selection (`~/.fsq/config.yaml`), authentication files (`~/.fsq/auth/`), and history (`~/.fsq/quick-test/`) retain their paths. Old `workspaces` entries are ignored without rewriting existing data on read. Model-backed operations send the necessary inputs only to the configured Provider; consult its data policy.

Evidence may capture visible application content, UI text, screenshots, local paths, or target metadata. Inspect artifacts before sharing them. Never use production credentials or private personal data in public demonstrations.

FSQ does not claim that a passing AI judgment proves application correctness. Review evidence, Case logic, target state, and verification policy in context.

For help, open a redacted GitHub Issue. Report vulnerabilities privately through [SECURITY.md](../SECURITY.md).
