# KYROS × ITACHI — Design System

**Baseline date:** 2026-12-21  
**Scope:** Web UI (`kyros-v1/web/`), overlay HUD (`mini.html`), Android overlay, optical core, motion, sound.

## 1. Brand & modes

| Mode | Purpose | Palette |
| --- | --- | --- |
| **KYROS** (default) | Everyday assistant identity | Midnight Glass & Electric Cyan |
| **ITACHI** (switchable) | Advanced intelligence, visual & execution mode; auto-engaged only on genuine Deep Path / multi-system execution | Ice-white, deep graphite, neutral translucent surfaces, Sharingan crimson |

**Restraint rules:** no card walls, no permanent sidebars, no fake telemetry numbers, no always-spinning borders, no neon glow spam, no generic AI-slop gradients. Resting states rest: `0` wasted animation ticks when hidden or idle. Honor `prefers-reduced-motion`. Portrait mobile ergonomics: `dvh` safe areas, ≥ 44 px touch targets, smooth scrolling, reduced-blur mode for budget GPUs.

## 2. Color tokens

| Token | KYROS | ITACHI | Usage |
| --- | --- | --- | --- |
| `--bg` | `#07111F` | `#0B0D10` | App background |
| `--surface` | `#0D1B2D` | `#15171B` | Raised surface |
| `--surface-2` | `#12243A` | `#1E2126` | Elevated surface / active |
| `--accent` | `#20C8F5` | `#E8EEF4` | Primary accent / focus ring |
| `--accent-2` | `#987BFF` | `#8A93A0` | Secondary gradient partner |
| `--crimson` | — | `#E11D48` | Sharingan / Mangekyo / critical |
| `--ink` | `#F3F7FC` | `#F3F7FC` | Primary text |
| `--ink-2` | `#91A3B8` | `#91A3B8` | Secondary text |
| `--good` | `#34D399` | `#34D399` | Verified success |
| `--warn` | `#F59E0B` | `#F59E0B` | Approvals / warnings |
| `--bad` | `#F87171` | `#FB7185` | Errors |
| `--edge` | `rgba(32,200,245,.22)` | `rgba(232,238,244,.18)` | Micro-border |

Existing CSS (`web/css/liquid-glass.css`) currently uses `--bg:#0b0d10`, `--ink:#f4f6f8`, `--accent-rgb:196,208,224` with four theme dots (Pearl Gray, Neon Blue, Neon Green, Neon Cyan) in `web/js/orb.js::THEMES`. Migration: keep theme mechanism, make Midnight Glass + Electric Cyan the default theme, and add the ITACHI mode class (`data-mode="kyros" | "itachi"`).

Surfaces: layered translucent glass with 1px luminance gradient border, inner top highlight, deep soft shadow. Specular gradient uses the accent RGB variable so the glass responds to theme.

## 3. Typography

| Role | Stack | Size / Weight | Notes |
| --- | --- | --- | --- |
| Display (greeting) | `-apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, Arial, sans-serif` | 28–32 px / 650 | Tight tracking `-0.02em` |
| Heading | same | 18–20 px / 650 | |
| Body | same | 14.5–15 px / 400 | line-height 1.5 |
| Small / meta | same | 12–13 px / 500 | `--ink-2` |
| Numerals | same with `font-variant-numeric: tabular-nums` | | Clocks, timers, latency, counters |
| Mono / code | `ui-monospace, "SF Mono", Menlo, Consolas, monospace` | 12.5–13 px | Code, diffs, logs |
| Hindi / Hinglish | system fallback with Devanagari coverage (Android `Noto Sans Devanagari`) | same as body | No forced transliteration |

## 4. Spacing, radius, elevation, motion

- Spacing scale: `4, 8, 12, 16, 20, 24, 32` px.
- Radius: `--radius: 28px` (cards), `--radius-lg: 34px` (sheets), pill `999px`, control `14px`.
- Bottom nav height: `--nav-h: 72px`; fixed 4 tabs: `Home`, `Chat`, `Study`, `More` with sliding `tab-pill`.
- Touch target: minimum `44 × 44 px`.
- Motion easing: `--ease: cubic-bezier(.32,.72,0,1)` (standard), `--spring: cubic-bezier(.22,1.2,.36,1)` (micro-feedback).
- Motion intensity levels:
  - **L1** brief micro-feedback for simple actions (≤ 180 ms).
  - **L2** restrained optical activation and meaningful execution feedback (≤ 450 ms).
  - **L3** advanced transformation for genuinely complex work (≤ 900 ms, only when Deep Path selected).
  - **L4** distinctive concise mission sequence for substantial multi-system operations.
- No artificial processing delay, bounce, shake, or flashing. Animations pause when hidden (`document.hidden`) or off-screen (`orb.js` pattern preserved).

## 5. Central Optical Assistant Core (`web/js/orb.js` → `optical-core.js`)

States: `Idle`, `Listening`, `Thinking`, `Speaking`, `Executing`, `Error` (existing `STATE_META`).

**KYROS standard:** procedural cyan core — soft reactive ring and points, voice-reactive amplitude, resting at low energy.

**ITACHI mode transformation (authored vector path morph, not crossfade):**

| Stage | Geometry | Timing |
| --- | --- | --- |
| `DORMANT` | Small crimson center point, faint ring | 0 ms |
| `ASSEMBLY` | 3 tomoe segments draw in around center via parametric arcs | 0–220 ms |
| `ALIGNMENT` | Tomoe rotate to 120° spacing, ring closes | 220–420 ms |
| `3-TOMOE` | Standard Sharingan state for ordinary conversation / routine work | steady |
| `ITACHI_MANGEKYO` | Parametric 3-blade Mangekyo: each blade is a curved sickle path generated with polar coordinates `r(θ)` from center, blades at 0°, 120°, 240°, with negative-space pinwheel core | 420–900 ms |

Activation rule: `ITACHI_MANGEKYO` plays **only** when the backend reports `path = "deep"` and routing to a cloud/deep provider or multi-agent swarm is actually running. If the deep provider is unavailable, the UI shows the real reason and does not imply stronger intelligence. Reduced motion: snap to final frame, no animation loop.

The 4 existing theme dots can remain as accent presets inside KYROS mode, but the default first theme is Midnight Glass & Electric Cyan.

## 6. Contextual interface modes

Only the mode relevant now is shown.

| Mode | Surface | Content |
| --- | --- | --- |
| `Ambient` | Small indicator | Core + state, minimal info |
| `Conversation` | Chat surface | Messages, listening/speaking state |
| `Knowledge` | Card stack | Typed visual cards |
| `Execution` | Action strip | AI cursor/annotations, step status |
| `Mission` | Home briefing | Greeting, date, priorities, deadlines, issues |
| `Focus` | Focus bar | Current work, timer, discipline cues |
| `Research` | Research sheet | Concepts, evidence, sources |
| `Control Center` | More tab / sheets | Study, Creator Studio, Agents, Providers, Memory Inspector, Quota/Budget, Permissions |

## 7. Schema-validated visual cards

Allowed card types (JSON schema validated server- then client-side; rendered by fixed templates, never `innerHTML` from raw model text):

`person`, `product_spec` (GPU/product), `sponsor_deal`, `channel_analytics`, `timeline`, `map_route`, `code`, `task_progress`, `comparison`, `alert`, `chart`.

AI-generated HTML apps remain strictly in `/creations/` sandbox (served only under `/creations/`, opened via explicit button, never embedded inside privileged views).

## 8. Soundscape (`web/js/sfx.js` + Termux SoX)

All cues are original synthesized tones (sine/triangle/noise bursts with envelopes via SoX or WebAudio); no copyrighted anime/movie audio.

| Event | Character | Duration |
| --- | --- | --- |
| `startup` | Soft rising two-note chime | ~320 ms |
| `assembly` | Subtle low tick + shimmer | ~180 ms |
| `listening` | Quiet soft press | ~70 ms |
| `thinking` | Very low muted pulse (once, not looped) | ~120 ms |
| `optical_activate` | Glassy rising fifth | ~260 ms |
| `sharingan` | Short crisp snap | ~90 ms |
| `mangekyo` | Deeper resonant sweep | ~520 ms |
| `task_start` | Neutral tick | ~60 ms |
| `deep_route` | Two-tone confirm | ~220 ms |
| `info_reveal` | Soft pluck | ~110 ms |
| `success` | Rising major arpeggio (verified completion only) | ~360 ms |
| `warning` | Amber double-tone | ~200 ms |
| `error` | Low descending minor third | ~260 ms |
| `dismiss` | Quick downward click | ~80 ms |
| `shutdown` | Falling resolved chord | ~420 ms |

Existing `termux_bridge.py::ensure_scifi_sfx` generates `wake`, `thinking`, `done`, `error` WAVs; extend to the events above, with a mute switch and reduced-effects setting. Sound respects Quiet, Recording and DND modes.

## 9. Accessibility

- Semantic landmarks, `aria-label`s on icon buttons, `role="tablist"` on bottom nav.
- Focus-visible outlines using `--accent`.
- Contrast ≥ 4.5:1 for body text on glass surfaces (glass has solid fallback when `backdrop-filter` is unsupported).
- Reduced motion and reduced blur toggles.
- Haptic feedback only through Android `VIBRATE` intent; never described as measured physical haptics beyond actual vibration calls.
