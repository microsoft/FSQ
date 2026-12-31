# Module: case_dsl

## Purpose

Canonically load, validate, normalize, and serialize FSQ AI Test DSL Cases, lifecycle metadata, goal-only Cases, replay input, and deterministic commands, then convert commands into executable steps using a supplied capability registry snapshot. It does not execute Cases or hooks, allocate Case identities, or publish files.

## Dependencies

- `models`: canonical Case, lifecycle, capability snapshot, executable-step, parameter, and error contracts.

The package must not import Core, Capabilities, Execution, Application, adapters, drivers, harnesses, providers, or tools.

## Public Interface

`__init__.py` exports `FSQ_CASE_SUFFIX`, `FsqCaseLoader`, `FsqCaseValidator`, `FsqCaseSerializer`, `FsqExecutableStepAdapter`, `check_case_hygiene`, `find_absolute_coordinate_commands`, `run_case_static_check`, `CaseStaticCheckDiagnostic`, `CaseStaticCheckResult`, `validate_repair_assertion_guardrail`, `REPAIR_ASSERTION_WEAKENED_ERROR_CODE`, and `is_fsq_case_file`. The legacy `fsq` package forwards these exact objects and preserves existing private module identity where repository callers observe it.

`FsqCaseLoader` accepts file paths and in-memory YAML with a diagnostic source path through `load_case` and `load_text`. `FsqCaseValidator.validate(case)` validates a parsed Case against its supplied registry snapshot without persistence or execution. `FsqCaseSerializer.normalize(case)` returns a canonical Case without mutating the input; `serialize(case)` validates and returns canonical UTF-8 bytes. Serializer and step adapter share command validation and parameter normalization rather than maintaining separate rules. `check_case_hygiene(case)` inspects a parsed Case statically (zero LLM, zero I/O) and returns deterministic non-blocking warning strings with stable `case.hygiene.*` codes for recording-detour smells: `case.hygiene.multiple_launches` (at least two `launchApp` commands or any `killApp` command), `case.hygiene.recovery_target_hint` (command `target` or `reason` matching `(?i)(accidental|workaround|fallback|retry|oops)`), `case.hygiene.precision_anchor` (a locator `anchor` with `x` or `y` strictly `< 0.1` or `> 0.9`), `case.hygiene.timestamped_arg` (`extra_args` entry containing a `20\d{6}` date/timestamp token), `case.hygiene.excessive_scrolls` (at least three consecutive same-direction `scrollOn` commands), `case.hygiene.dynamic_numeric_automation_id` (locator `automation_id` or `parent_automation_id` matching `_\d+$`), and `case.hygiene.long_fixed_wait` (single `waitMs` step with `duration_ms > 3000`). Pure-action or hook Cases with zero assertions are never flagged or rejected.

`run_case_static_check(...)` provides the single unified Stage A static check engine shared by `fsq case format --check` and `fsq case create` (pre-publish). It enforces the 6 hard-blocking Error checks (`FsqCaseLoader` YAML/Schema, `FsqCaseValidator` command parameters, `FsqExecutableStepAdapter` executable compilation, `validate_case_lifecycle_references` hook containment/existence/cycles, `find_absolute_coordinate_commands` absolute pixel coordinates/regions, and `sensitive_parameters_redacted` checks) and optionally collects the 7 non-blocking `case.hygiene.*` warnings (`include_warnings=True`). Disabling warnings never bypasses hard errors.

`validate_repair_assertion_guardrail(original_case, repaired_case, registry_snapshot)` provides the deterministic engine-level assertion-preservation check for guarded single-round auto-repair. Across all capabilities where `step_kind == "assertion"`, it requires: (1) total assertion count does not decrease, (2) every original assertion capability is preserved without deletion or downgrade/replacement, (3) every `assertWithAI` `assertion`/`prompt` text matches verbatim, and (4) core expected fields on other assertions (and non-optional strictness) are neither deleted nor weakened. Any violation raises `ConfigurationError` with code `repair.assertion_weakened`.

## Internal Structure

- `_loader.py`: YAML parsing, Case shape and lifecycle validation, goal-only normalization, and discovery.
- `_step_adapter.py`: registry-backed command resolution, parameter validation, and executable-step conversion.
- `_validation.py`: shared static Case and command validation and model-backed parameter normalization.
- `_serializer.py`: deterministic Case document construction and YAML byte serialization.
- `_hygiene.py`: deterministic static Case hygiene heuristics returning non-blocking `case.hygiene.*` warnings.
- `_static_check.py`: unified Stage A static check engine (6 hard errors + 7 hygiene warnings) and shared absolute-coordinate detection.
- `_repair_guardrail.py`: deterministic assertion-weakening guardrail (`repair.assertion_weakened`) and structured step-diff summary for guarded auto-repair.

## Python Architecture

- Architecture level: Level 2 Simple Package.
- Public API: loader, validator, serializer, step adapter, hygiene checker, suffix, and filename predicate.
- Internal modules: `_loader.py`, `_validation.py`, `_serializer.py`, `_step_adapter.py`, and `_hygiene.py`.
- Domain boundaries: deterministic Case syntax, validation, normalization, and non-blocking static hygiene warnings only.
- Boundary models: shared values come from `models`.
- Dependency direction: depends only on public Models contracts.
- Rationale: parsing and normalization are focused stateless behavior.

## Error Handling

Invalid YAML, schema versions, lifecycle metadata, command shapes, aliases, replay support, and parameter payloads raise safe `ConfigurationError` values before execution. Goal-only Cases remain valid.

Diagnostics identify source path, zero-based command index or metadata field path, and stable error code without echoing input values or raw exception bodies. Duplicate YAML keys, recursive aliases, and values without a deterministic supported representation are rejected instead of silently losing data.

## Canonical Case Output

- Output consists of a metadata mapping followed by the ordered command-list document, including `[]` for goal-only Cases. Each command uses its registry replay alias and an object payload, including `{}` for parameterless commands. Unsupported commands fail validation.
- Metadata uses public aliases in this order: `schemaVersion`, `name`, `description`, `platform`, `appId`, `url`, `isolation`, `tags`, `env`, `properties`, `onCaseStart`, `onCaseComplete`; supported extra metadata follows in lexical key order (`isolation` is omitted when `None`, preserving canonical byte compatibility). Lifecycle hook entries serialize optional `timeoutSec` when explicitly set. Known model fields, including nested parameter fields, use model declaration order. Model field ordering is an output contract.
- Model validation resolves defaults before serialization. Non-null effective defaults are emitted, including false, zero, empty strings, lists, and mappings. A null model field is omitted only when absence has the same meaning; required nullable values and nulls inside free data are preserved. Input field presence does not change canonical bytes for equivalent values.
- Free mappings use lexical string-key order recursively; unsupported non-string keys fail explicitly. Lists retain order and duplicates. Lifecycle hook fields serialize as ordered lists of public hook mappings, preserving action order inside each mapping; hook action mappings are not sorted because their order is executable behavior.
- Legacy runtime-secret text references normalize to `text` plus `textType: runtimeSecret`; implicit literal text normalizes to explicit `textType: literal`. Secret names remain references and are never resolved. Valid runner-owned `timeout` is retained after capability parameter fields and remains separate from driver parameters; an explicit invalid timeout is a validation error.
- Canonicalization preserves Case identity, description, authored user data, runtime-secret references, lifecycle behavior, and effective execution parameters. It never adds or removes actions, weakens assertions, trims action text, or rounds numeric values to conceal a difference. Existing recording metadata is preserved as user data by formatting; Run-metadata separation is a recording policy, not a formatter migration.
- YAML uses UTF-8 without a BOM, LF line endings, two-space indentation with indented block sequences, Unicode text, deterministic scalar quoting, no anchors or aliases, one `---` between documents, no final document-end marker, and exactly one final newline. General comments and authored presentation are not retained by canonical serialization, except that an optional single read-only inherited-lifecycle header line (`# Inherited from fsq.yaml (<platform>): ...`) emitted when saving a Case under a project `fsq.yaml` platform `caseLifecycle` is accepted by `FsqCaseLoader` and preserved by `FsqCaseSerializer` / `fsq case format --check` and `--write` without copying platform hooks into Case YAML fields.
- Serialization is idempotent after reloading its output. Equivalent Cases under the same schema and capability contracts produce identical bytes independent of input mapping order and equivalent default/null spellings.

## Static Validation Boundary

Document-level `FsqCaseValidator` covers the selected document's schema, metadata, hook syntax, active platform command/replay support, parameter models, and timeout fields. In addition, `validate_case_lifecycle_references` (invoked by `fsq case format --check` through Application) statically validates `@hooks/` target existence and contained-path/anti-symlink boundaries, `runShell` local script path existence and containment, and `runCase` circular references without executing actions, inspecting live UI, or resolving credentials. Runtime preflight and config-level hook execution remain Execution responsibilities.

Windows `locator.title_re` is accepted in `fsq.ai-test/v1` through the registered capability parameter models. Static validation and step conversion use the same model rules, and canonical formatting and serialization preserve the exact pattern string without attempting control lookup.

## Verification Scope

Verification proves deterministic bytes, reload/serialize idempotence, model-aware null/default behavior, preservation of ordered hooks and steps, timeout and runtime-secret semantics, shared generation/formatting behavior, safe validation failures, deterministic `case.hygiene.*` warning detection and non-mutation, and no execution or input mutation during static operations.

## Current Invariants

- `*.fsq.yaml` remains canonical and `*.codex.yaml` retains its current warning compatibility.
- Registry snapshots determine active commands and parameter validation.
- Lifecycle hooks remain metadata; path resolution, recursion, shell execution, cancellation, and failure policy belong to Execution.
- Runtime-secret references remain unresolved safe names until Core execution.
- Relocation does not alter models, executable steps, warnings, exceptions, or Case behavior.
