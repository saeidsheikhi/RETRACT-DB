# Visual assets

The graphics used by the top-level [README](../../README.md). All files are hand-editable SVG with no external
references (no web fonts, no linked images, no scripts).

| File | Use |
|---|---|
| `logo-light.svg`, `logo-dark.svg` | Logo: the taint-cone mark and the wordmark |
| `logo-mark.svg` | The mark alone; one file for light and dark backgrounds |
| `architecture-light.svg`, `architecture-dark.svg` | System architecture diagram |
| `hypotheses-light.svg`, `hypotheses-dark.svg` | Outcome of the five preregistered hypotheses |
| `highlights-light.svg`, `highlights-dark.svg` | Four key numbers of the evaluation |
| `icon-*.svg` | Feature icons; one file for light and dark backgrounds |

The demo screenshots are in [`../images/`](../images/) and are produced by `scripts/demo_screenshots.py`.

## Light and dark mode

GitHub selects the variant that matches the reader's theme through a `<picture>` element:

```html
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
  <img src="docs/assets/logo-light.svg" alt="RETRACT" width="400">
</picture>
```

All graphics have a transparent background.

## The mark

A small lineage graph inside a cone: the poisoned root (crimson) fans out through agent steps (indigo) to the
database versions that the repair restores (teal).

## Visual identity

| Role | Light | Dark |
|---|---|---|
| Capture and system (indigo) | `#4f46e5` | `#818cf8` |
| Taint, refuted (crimson) | `#e11d48` | `#fb7185` |
| Repair, supported (teal) | `#0d9488` | `#2dd4bf` |
| Evaluation (amber) | `#b45309` | `#fbbf24` |
| Text | `#0f172a` | `#e6edf3` |
| Secondary text | `#526070` | `#9aa7b4` |
| Panels | `#f6f8fa` | `#161b22` |

The wordmark is set in Inter Display SemiBold (SIL Open Font License 1.1) and stored as outlines, so it looks
the same on every system. All other text is live SVG text in the system font stack that GitHub itself uses,
with enough room in every box for wider fonts.

## Numbers in the graphics

`hypotheses-*.svg` and `highlights-*.svg` contain result values. They are copies of the values in
[`results/reported_numbers.csv`](../../results/reported_numbers.csv) (`H1Value` … `H4CIHi`, `MedJRetract`,
`MedJBTwo`, `MedCallsRetract`, `MedCallsBTwo`, `NClinEqCsess`, `NRuns`, `MedCaptureMs`). If the results are
ever regenerated with different values, these four files must be edited to match.
