# Project Knowledge and Failure Drift Triage

## Zero-Config Layout and Runtime Isolation

Project UI knowledge lives under `<project-root>/fsq-tests/knowledge/` alongside
`<project-root>/fsq-tests/<platform>/` Cases:

- `project.md`: concise cross-platform launch assumptions, test accounts/data prerequisites,
  common dialogs, and global gotchas (~100 lines).
- `<platform>/index.md`: route index containing an embedded `page_knowledge_index_v1` JSON
  block (`page_id`, contained relative `file` such as `pages/<module>.md`, module/name, and
  user intents).
- `<platform>/pages/<page_id>.md`: high-signal page or module notes (`<= 32 KiB` hard limit,
  ~150-200 lines) with four fixed sections:
  1. `Entry Navigation` (user-level menu paths, shortcuts, URLs)
  2. `Stable Locators` (verified `title_re`, `parent_title_re`, `automation_id`, `anchor`,
     `within`)
  3. `Operations & Verification Surfaces` (how to confirm state persistence in a second view)
  4. `Known Gotchas` (timing, focus, dialogs, non-clickable centers)

**Runtime boundary**:

- `case create` (Explore) auto-loads `fsq-tests/knowledge/` read-only with zero configuration
  (including isolated read-only staging in Windows Sandbox) and reads `project.md`,
  `<platform>/index.md`, and on-demand `pages/*.md` files.
- `case test` (Strict Replay) never reads, binds, or stages `fsq-tests/knowledge/`.

## Incremental Distillation and Static Validation

Update `fsq-tests/knowledge/` **only** on three triggers:

1. Distilling verified locators, navigation paths, and gotchas after a new or updated
   `.fsq.yaml` passes cold `case test` (Strict Replay).
2. Updating affected page notes in the same PR as a legitimate product UI change.
3. Resolving confirmed `Knowledge drift` during replay failure triage.

Authoring rules:

- Never rewrite knowledge after every Explore run, delete unrelated entries, maintain manual
  version/commit stamps (rely on `git log`), or commit silently; leave edits in the Git
  working tree for normal PR and `git diff` review.
- Immediately after creating or editing any file under `fsq-tests/knowledge/`, run static
  validation from `<project-root>`:

`fsq knowledge check --json`

## Three-Way `case test` Failure Triage

When `case test` ends in `FAIL` or `INCONCLUSIVE`, inspect persisted Run facts (`runs show`,
failed step error and locator query, before/after screenshots, corresponding
`pages/<module>.md`, and recent product `git diff`), then classify into **one** category:

1. **`Knowledge drift`**: screenshots confirm the product works as intended, but UI navigation,
   labels, or controls legitimately changed. Update
   `fsq-tests/knowledge/<platform>/pages/<module>.md`, validate with
   `fsq knowledge check --json`, update or re-record the Case, and verify with cold
   `case test`.
2. **`Harness gap`**: the UI and locator are sound, but an FSQ driver, wait, or capture
   limitation caused the failure. Report or fix the FSQ harness; never pollute project
   knowledge or weaken assertions with workarounds.
3. **`Product bug`**: evidence proves the product violated expected behavior. Preserve the
   failure and unmodified Run evidence; never edit project knowledge or weaken assertions to
   mask a product defect.
