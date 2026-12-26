# Terminal Hub — Tokyo Storm UI Design System

This document defines the visual tokens, spacing geometry, typography, and interaction rules for **Terminal Hub**. All tokens map directly to CSS custom properties in [`static/styles.css`](static/styles.css).

## 1. Color Palette (Tokyo Storm)

| Token | Hex | Role |
|---|---|---|
| `--bg-base` | `#24283b` | Primary canvas background |
| `--bg-deep` | `#1a1b26` | App bar, inputs, code blocks, inset wells, PWA chrome |
| `--bg-surface` | `#292e42` | Elevated cards, panels, interactive surface containers |
| `--border` | `#414868` | Primary 1px structural borders and dividers |
| `--text-primary` | `#c0caf5` | Headings, primary labels, active controls |
| `--text-body` | `#a9b1d6` | Body copy, secondary labels, Windows host badge |
| `--text-muted` | `#565f89` | Placeholders, timestamps, subtle metadata |
| `--accent` | `#7aa2f7` | Primary interactive accent, focus rings, active filters |
| `--cyan` | `#7dcfff` | Secondary highlight, pinned indicators, code tags |
| `--os-macos` | `#bb9af7` | macOS platform badge / Mac mini accent |
| `--os-windows` | `#a9b1d6` | Windows platform badge / Surface Pro accent |
| `--status-healthy` | `#9ece6a` | Online indicator, healthy metrics, Android accent, success toast |
| `--status-warn` | `#ff9e64` | Elevated CPU/RAM warning threshold (`>= 75%`), offline-client notice |
| `--status-error` | `#f7768e` | Offline host indicator, critical threshold (`>= 90%`), destructive hover |

## 2. Typography

- **UI Sans**: `"Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`
  - Used for headings, navigation, buttons, labels, and bookmark titles.
- **Monospace**: `"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`
  - Used for telemetry metrics, latency, hostnames, uptime, command drops, tags, and URLs.
- **Tabular Figures**: `font-variant-numeric: tabular-nums` is enforced on all metrics, timers, latency readings, and percentage bars to eliminate layout jitter during live polling.

### Type Scale
- Page title: `20px` (`1.25rem`), weight `600`, tight tracking (`-0.015em`)
- Section title: `13px` (`0.8125rem`), uppercase, weight `600`, tracking `0.08em`
- Card title: `16px` (`1rem`), weight `600`
- Body / inputs: `14px` (`0.875rem`), line-height `1.5`
- Monospace snippet: `13px` (`0.8125rem`), line-height `1.55`
- Meta / badge: `12px` (`0.75rem`)

## 3. Spacing Scale (Strict 4px Grid)

Every margin, padding, and gap uses a token from the strict 4px scale:

| Token | Value | Typical Use |
|---|---|---|
| `--space-1` | `4px` | Micro gaps between badge dot and label |
| `--space-2` | `8px` | Compact control spacing, inline button clusters |
| `--space-3` | `12px` | Card internal rows, form field gaps |
| `--space-4` | `16px` | Standard card padding, grid gutters |
| `--space-6` | `24px` | Section separation, desktop page padding |
| `--space-8` | `32px` | Major vertical section rhythm |
| `--space-12` | `48px` | Bottom viewport breathing room |

## 4. Surfaces, Borders & Elevation

- **1px Border Discipline**: Hierarchy is established via tonal layering (`#1a1b26` -> `#24283b` -> `#292e42`) and crisp `1px solid var(--border)` strokes rather than heavy drop shadows.
- **Corner Radii**: `6px` for buttons, badges, and inputs; `8px` for cards and panels; `999px` for status dots and compact pills.

## 5. Responsive Grid (4 / 8 / 12 Columns)

- **Mobile (`< 640px`, Pixel)**: 4-column grid, `16px` outer padding, `12px`–`16px` gaps, single-column stacked workspace.
- **Tablet (`640px – 1023px`, Surface portrait)**: 8-column grid, 2-up fleet cards, balanced 2-column bookmark grid.
- **Desktop (`>= 1024px`, Surface landscape / Mac mini)**: 12-column grid (max width `1280px`), 2-up fleet cards across the top, 8-column Command Drops paired with 4-column Quick Launch sidebar.

## 6. Touch Targets & Interaction States

- **Minimum Touch Target**: All interactive controls (buttons, icon buttons, filter chips, links, inputs) enforce a `44px × 44px` minimum hit area (`min-height: 44px; min-width: 44px`).
- **Hover**: Subtle surface lift or border tint (`--accent` / `--cyan` / `--status-error` for destructive actions), `120ms ease` transition.
- **Focus Visible**: Explicit `2px solid var(--accent)` outline with `2px` offset (`:focus-visible`) so keyboard navigation on Mac mini and Surface Pro is unmistakable.
- **Active**: `1px` downward tactile press or darker inset surface.
- **Reduced Motion**: Honors `@media (prefers-reduced-motion: reduce)` by disabling animations and transitions.
