# Windows Harness Skill

Use when `harness.platform` is Windows. This skill contains Windows-specific stability guidance; the active tool schema already defines callable names and arguments.

## Snapshot-First Rules

- Call `ui_snapshot` after launch and after state-changing actions when the next target is not already unambiguous. It returns a compact XML envelope (`format: "xml"`, `xml: "<Window ...>..."`, 160-character text clipping, and `offscreen_nodes_omitted` / `layout_nodes_removed` compaction metadata) whose XML tags (`control_type`) and attributes (`automation_id`, `title`, `class_name`, `value`, `bounds`) map directly to `WindowsLocator` fields.
- Prefer stable control locators (`automation_id`, then `title` + `control_type`) over `index` or visual guessing.
- Use `index` (1-based) only to disambiguate when multiple controls share the same locator fields.
- Do not infer that the window changed from a screenshot path alone. Use a fresh `ui_snapshot` or assertion after the action.
- Treat screenshots as evidence artifacts. They can support debugging, but they do not replace `ui_snapshot` for action targeting.
- If a target is stale or missing, refresh the snapshot once and retry the same semantic action with corrected schema-valid arguments.
- Right after `launch_app`, if the application loads an asynchronous startup overlay or onboarding dialog (for example a browser New Tab page modal), wait briefly (`wait_ms`) or dismiss the overlay before opening transient dropdown menus so late focus changes do not close the menu during Strict replay; when a direct URL or shortcut (such as `edge://settings`) satisfies the goal without requiring menu navigation, prefer it or ensure the page is settled before opening the menu.
- Use `inspect_element` (`inspectElement`) on one uniquely resolved `locator` to read complete unclipped `title`/`text`/`value` or exact boolean UIA states (`enabled`, `visible`, `focused`, `selected`, `checked`) when `ui_snapshot` clips long strings at 160 characters or omits default booleans. Password controls withhold `title`, `text`, and `value` as `not_applicable`.

- Use `inspect_with_ai` (`inspectWithAI`) only for pixel-only Canvas, chart, map, or rendered image content (`mode: "extract"`), or custom-drawn targets without usable UIA child controls after fresh `ui_snapshot` refinement (`mode: "locate"`). `locate` returns validated screen `pointer_center` coordinates only when the bound window's `GetWindowRect` matches the `PrintWindow` PNG 1:1 on the primary screen; otherwise it returns `pointer_mapping_unavailable` without guessed coordinates. When eligible in current Run policy, invoke visual AI tools directly; per-frame upload authorization (`allow_provider_upload`) is enforced by the host runtime. On `privacy_blocked` or `provider_unavailable`, stop all visual AI calls for this task and leave any required visual check unverified.
- Measure exact RGB with authoritative application readback or local `sample_color` (`sampleColor`); prefer a small uniform interior region away from edges and text (`coordinate_space: "image"` or verified `"pointer"`). Never use a model estimate as a color value; `sample_color` does not upload an image.

## Control Locator and Pointer Rules

- A control locator may combine `title`, `control_type`, `automation_id`, `class_name`, and `index`.
- `title` matches the control name; `control_type` is the UIA control type (for example `Button`, `Edit`, `Document`, `Tab`); `automation_id` is the stable UIA automation id; `class_name` is the native class.
- Extract `control_type` from the actual `ui_snapshot` output. Do not assume a control type from the displayed text.
- Prefer `automation_id` when available because it is the most stable. Fall back to `title` + `control_type` when it is not.
- Never hardcode volatile or runtime-generated values in `locator` fields (`title`, `title_re`, or `automation_id`), such as browser tab memory suffixes (`- Memory usage - 220 MB`), timestamps (`7:33 PM`), random URL query parameters (`?zx=...`), transient numeric `automation_id` values, or live third-party/AI search result paragraphs. Use `title_re` with a stable prefix/pattern (for example `^CGTN` without `Memory usage`), stable semantic attributes, or `assert_with_ai` for dynamic page content.
- Pointer actions (`clickOn`, `doubleClickOn`, `rightClickOn`, `hoverOn`, `scrollOn`) follow a 3-tier targeting priority (`typeText`, `assertVisible`, and `assertNotVisible` remain `locator`-only; for custom-drawn text inputs, focus with `clickOn` then `pressKey`):
  1. `locator` alone when a target UIA control exists.
  2. `locator` + normalized relative `anchor: {"x": 0.0..1.0, "y": 0.0..1.0}` for blank areas or relative positions inside a resolved container control (for example, right-clicking blank space in a list/canvas or clicking a relative spot inside a pane); `anchor` requires `locator`, is mutually exclusive with `point`, and remains recordable in `.fsq.yaml`.
  3. Explicit screen `point: {"x": ..., "y": ...}` within the active bound window only as a last resort for custom-drawn surfaces without usable UIA containers, using a current validated `inspectWithAI(mode="locate")` `pointer_center` or verified `ui_snapshot` container `bounds` (never guessed offsets or raw image coordinates; absolute `point` coordinates prevent automatic Case recording).
- For `drag_to` (`dragTo`), prefer `source.locator` (with optional `source.anchor`) paired with `destination.locator` (with optional `destination.anchor`) or relative `destination.offset` (`{"x": dx, "y": dy}`, for directional or beside-control drags such as reordering tabs or sliders). Use `source.point` or `destination.point` only as a last resort when neither `locator` (+ `anchor`) nor relative `offset` can express the drag, because absolute `point` coordinates prevent automatic Case recording.
## Verification and Assertion Rules

- Use `assert_visible` for required presence of a control.
- Use `assert_not_visible` (`assertNotVisible`) to verify that a control is absent or not visible; do not pass `locator.index`, and supply `parent_title`, `parent_control_type`, or `parent_automation_id` when absence must be verified inside a specific container (for example, a toolbar or dialog) rather than the entire window.
- Use `assert_state` (`assertState`) for deterministic text (`equals` / `contains` with `attribute: auto | value | title | text`) or boolean state (`enabled`, `visible`, `focused`, `selected`, `checked`) checks on one uniquely resolved `locator` (for example, verifying a RadioButton `selected: true`, a CheckBox/ToggleSwitch `checked: true`, a disabled Button `enabled: false`, or exact input `value`). Prefer `assert_state` over `assert_with_ai` whenever UIA exposes the property.
- Use `assert_elements_order` (`assertElementsOrder`) for relative order, such as tabs after a drag or visible items in a list. Pass the current control locators under `elements` in expected order: `horizontal` means left to right, `vertical` means top to bottom. Keep `require_all: true` for required controls. Separate `assert_visible` calls or a snapshot alone do not record an order check.
- Reserve `assert_with_ai` (`assertWithAI`) strictly for pure visual appearance, custom-canvas, map, or image-content checks that `ui_snapshot` and `assert_visible`/`assert_not_visible` do not expose, supplying `assertion`, `surface`, and either `full_screen_reason` (preferred when automatic Case recording is desired) or `region: {"kind": "image_rect", "rect": ...}` (note that pixel `region` prevents automatic Case recording). Never use it to locate controls, guess coordinates, or override deterministic checks. Interpret tri-state `outcome` (`passed`, `failed`, or `inconclusive` when unverified) truthfully.
- Use `ui_snapshot` to inspect, locate, or collect context before an assertion. Do not rely on a truncated (`partial`) `ui_snapshot` alone to claim absence.

## Argument Rules

- Use the Windows key syntax accepted by the active schema for shortcuts, such as `^s` for Ctrl+S or `{ENTER}`, only when that shortcut is the requested semantic action.
- Mouse action `target` describes the step; use `locator` (with optional `anchor`), `point`, or `offset` fields from the active schema for execution coordinates.
- `scrollOn.wheel_dist` is positive for up and negative for down.

## Correct Key Examples

Use one payload from the matching semantic action. Do not combine unrelated fields.

### `clickOn` with a control locator

```json
{
  "target": "Click Save",
  "locator": {
    "title": "Save",
    "control_type": "Button"
  }
}
```

### `pressKey: {key: ^s}`

```json
{
  "key": "^s"
}
```

### `typeText` with a runtime secret

```json
{
  "target": "Enter password",
  "locator": {
    "control_type": "Edit",
    "automation_id": "PasswordBox"
  },
  "text": "TEST_ACCOUNT_PASSWORD",
  "textType": "runtimeSecret"
}
```

### Mouse actions

```json
{"target": "Hover Save", "locator": {"title": "Save", "control_type": "Button"}}
```

```json
{"target": "Right-click blank area in Files list", "locator": {"automation_id": "ItemsView", "control_type": "List"}, "anchor": {"x": 0.85, "y": 0.9}}
```

```json
{"target": "Scroll results", "locator": {"automation_id": "Results"}, "wheel_dist": -5}
```

```json
{
  "target": "Move item",
  "source": {"locator": {"automation_id": "Item"}},
  "destination": {"offset": {"x": 120, "y": 0}},
  "mouse_button": "left"
}
```

### Recordable `assertWithAI` (full window with reason)

```json
{
  "assertion": "The preview pane renders a blue chart without clipping.",
  "surface": "custom_canvas",
  "full_screen_reason": "Verify the rendered chart appearance without binding to pixel region coordinates so the Case remains recordable."
}
```

## Tool Usage Error Recovery

- If a Windows tool validation fails, rebuild the payload from the active schema and the requested semantic action.
- If an action executes but the expected state is not present, take a fresh `ui_snapshot`, then decide whether retrying the same semantic action is justified.
- If a key action returns the wrong window state, do not count it. Retry the requested key/action with a schema-valid payload or report the mismatch.
- Before `assert_with_ai`, keep the window at the intended visual state.
- For `assert_with_ai`, use the returned tri-state verdict (`passed`, `failed`, or `inconclusive`) rather than deciding from screenshot existence.
