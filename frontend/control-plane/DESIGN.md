# FSQ Control Plane design

## Direction

A light developer workbench: neutral surfaces, graphite typography, compact
controls, and restrained indigo emphasis. One shell supports repeated test
operation, reading Case source, and comparing persisted evidence.

The module [SPEC](./SPEC.md) owns supported behavior and layout constraints.
This document provides component recipes within that contract.

## References

Original FSQ adaptation informed by two analyses in
[VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md),
at commit 8147538b4226ae41e2487a9179e3bcc1f68e8554:

- [Vercel](https://github.com/VoltAgent/awesome-design-md/blob/8147538b4226ae41e2487a9179e3bcc1f68e8554/design-md/vercel/DESIGN.md):
  neutral canvas, fine separators, clear typography, sparse decoration.
- [Linear](https://github.com/VoltAgent/awesome-design-md/blob/8147538b4226ae41e2487a9179e3bcc1f68e8554/design-md/linear.app/DESIGN.md):
  compact rhythm, restrained indigo, crisp navigation and state hierarchy.

The reference documents analyze marketing sites. FSQ uses their visual principles
at application density with local system fonts and its existing icons. No reference
document, proprietary typeface, logo, or third-party brand asset is bundled.

## Palette

| Role | Value | Use |
| --- | --- | --- |
| Canvas | #fafafa | Ordinary page backgrounds |
| Elevated / soft | #f6f6f8 | Sidebar, toolbars, code blocks |
| Surface | #ffffff | Content and controls |
| Ink | #18181b | Headings, values, body text |
| Secondary | #62626b | Descriptions and metadata |
| Divider | #e5e5e8 | Structural separators |
| Control border | #85858f | Editable fields and outlined actions |
| Accent | #5e6ad2 | Primary actions and active selection |
| Accent hover / focus | #4f5abd | Hover, keyboard focus |
| Accent surface | #eeeffb | Selected rows and active context |
| Success | #237348 / #eff8f2 | Ready, passed, completed |
| Warning | #8b5e13 / #fff8eb | Attention and unavailable prerequisites |
| Danger | #b82e38 / #fff1f2 | Errors and destructive actions |

Colors are centralized in src/styles/tokens.css. Status always includes a word or
icon. Primary buttons retain white text against the indigo background; secondary
actions use graphite text on white. Control borders and focus rings are stronger
than non-interactive panel dividers.

## Type and spacing

- System sans: -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif.
- Monospace: ui-monospace, SFMono-Regular, Consolas, monospace for paths,
  commands, source, and logs.
- Body 14px; metadata and status 12px; compact controls 12–13px;
  subsection headings 16px, section headings 18px, dialog titles 20px and page headings 24px.
- Body weight 400, controls 500, headings and important values 600.
- Use 4 / 8 / 12 / 16 / 20 / 24 / 28 / 32px spacing. Labels sit close to their
  fields; separate workflow regions with more space than rows inside a region.
- Controls use 6–8px corners and ordinary panels 10–12px. Small status chips may
  use 4–6px corners. Original screenshot edges remain unaltered.

## Component recipes

### Shell and navigation

Use a pale sidebar, bundled FSQ light SVG and aligned icon/label rows. The order
is **Create / Run**, **Cases**, **Runs**, and bottom **Settings**. Only the active
page has `aria-current="page"`; a soft indigo fill and vertical edge identify
it visually. A fresh launch opens Create / Run. The same shell owns the narrow
drawer and keyboard focus restoration.

### Create / Run

Place the composer beside environment checks, with the Start action and its
first blocking reason together. Unselected or unchecked conditions are not
failures. As soon as Start is pending, show the activity/evidence workbench,
with actual status and no fabricated action rows or captures. Keep the
activity/Case-step column narrower than the Screen/UI Tree/Logs/Case YAML
panel; only Screen uses the grid. Desktop panes scroll independently below
the context and action bars. Terminal actions include Save Case, Replay Case,
Open report, and New test when applicable.

### Cases and Runs

Cases groups the current project's Cases by platform and module. Keep replay
selection, progress, and retry controls separate from the YAML preview.
Runs starts with the persisted history list; it needs no Workspace selection.
When inspecting a Run, show the result above timeline and evidence, preserve
original image edges, and keep artifact/export errors local to their region.

### Settings (config feature) and dialogs

Settings shares the global type hierarchy and control tiers. Provider details
are aligned label/value rows. Dialogs use an opaque white surface, restrained
shadow, and a labelled action group. Secrets are masked by default; visibility
controls remain native, named, and keyboard operable.

## Interaction and responsive behavior

Hover changes color or surface over 120ms, without moving or resizing controls.
Keyboard focus has a visible 2px indigo outline. Reduced motion disables transitions
and spinner animation. Loading and errors preserve input context and explain the
available next action. Busy and disabled controls retain recognizable geometry.

Desktop panels contain long content and independent scrolling. Narrow pages
stack the workbench, controls and status labels without clipping. Verify the
shell, dialog focus, responsive evidence and browser errors on desktop and
narrow viewports.


## Shared controls

- Standard buttons/inputs/selects/picker triggers: 40px minimum. Compact toolbar
  actions: 32px. Use the same tier within one action row and 44px effective coarse
  pointer targets. Busy labels keep a stable action area.
- Button variants: primary, secondary, quiet and destructive. One group emphasizes
  its principal action. Status chips have no button hover affordance.
- ContentTabs owns roving keyboard focus and underline selection; feature owners
  retain state and eligibility. Use it for evidence and Preview/Code views.
- Fields keep visible labels, optional/required guidance, and local errors.
  Native selects retain platform/target semantics.
- Disabled Start always has a nearby reason. Retry never starts execution. Secret
  controls keep show/hide names, masking and cleanup. Focus returns to a connected
  initiating control after cancellation.

## Consistency details

Typography roles and line heights come from tokens.css: page 24/32, dialog 20/28, section 18/26, subsection 16/24, body 14/21, label 13/20 and metadata 12/18. Weights are 400 for values, 500 for controls and 600 for headings. Browser-default heading and legend margins are reset.

The bundled FSQ light SVG retains its original artwork. Forms use 6px label gaps,
16px field gaps, and 24px section spacing. Dialogs have 12px corners, 24px
padding (16px on narrow screens), and bounded scrolling.
