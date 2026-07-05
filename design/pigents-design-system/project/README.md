# Pigents Design System

A design system reverse-engineered from **Pigents** — a multi-agent orchestration system for Raspberry Pi clusters. The visible UI surface is a single product, the **web dashboard**, which already ships with a self-contained token CSS file. This design system makes those tokens, components, and content rules portable to other artifacts (mockups, slides, prototypes, marketing pages).

> **Source repo (private):** https://github.com/MindsAtLargeRepos/Pigent
> Reference paths inside it: `pigents/dashboard/static/css/pigents.css` (full token file), `pigents/dashboard/templates/*.html` (component patterns), `README.md` + `project_idea.md` (voice & positioning).
>
> Reading the codebase directly is recommended — the dashboard is small and the design intent is captured in the CSS comments.

---

## What is Pigents?

Pigents is a small, open-source harness for deploying collaborative AI agents onto bare-metal devices (initially Raspberry Pi 4s). Agents:

- Share a task board in **PostgreSQL** (`SELECT ... FOR UPDATE SKIP LOCKED` + LISTEN/NOTIFY — no Redis, no MQ).
- Run a small local model (`qwen2.5:1.5b` via Ollama) and escalate to Anthropic / OpenAI for heavier tasks.
- Coordinate peer-to-peer, with the optional designation of a coordinator agent.
- Talk to humans through **Telegram / Slack** bots.
- Are observed / administered through a **web dashboard** (the lone graphical surface).

The dashboard is intentionally minimal — server-rendered Jinja + htmx, no SPA, no JS framework. The design language reflects this: it is a function-first admin tool with strong typography and a tight token system.

## Products covered by this system

Pigents has **one** product surface:

| Product   | What it is                                                                                                                                                | Location in repo                                          |
| --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| Dashboard | Server-rendered admin/observation UI for the collective. Pages: Agents, Tasks, Audit Log, Messages, Agent Detail. Polls live via `hx-trigger="every 30s"`. | `pigents/dashboard/` (`app.py`, `templates/`, `static/`) |

There is **no marketing site**, **no mobile app**, **no docs site**. The CLI (`onboard.sh`, `python -m pigents`) and the chat bots are non-visual. This is reflected in the UI kit: there's a single kit, for the dashboard.

---

## Content Fundamentals

The voice of Pigents is **technical, terse, lowercased**. It treats the user as an operator, not a customer.

### Tone

- **Direct, factual, no marketing.** "No tasks found." not "Looks like you don't have any tasks yet!"
- **Lowercased status & enum labels.** `pending`, `in_progress`, `completed`, `failed`, `blocked`, `cancelled`. Badges render these verbatim.
- **Sentence case for headings.** `Tasks`, `Audit Log`, `Configuration`, `Bot Identities`, `Memory`.
- **Imperative for actions.** `Create Task`, `Save Changes`, `Filter`, `Clear`, `Remove`, `Save Slack`.
- **No emoji. Anywhere.** Not in copy, not in titles, not in empty states.
- **No exclamation marks.** Pigents never shouts.
- **First person plural is absent.** Don't say "We'll send you a message." Just say "Agent dennis was notified."
- **Second person is rare.** Use it only in help text under a field ("Leave blank to use default.") or in onboarding prompts (the script `onboard.sh` directly asks "Agent name?").

### Casing & punctuation

- **Em dash `—`** is the canonical empty placeholder in tables. Not "N/A", not "—" with hyphens.
- **Bullet hyphens** in tables/forms: avoid. Tables and grids are the structure.
- **Mono for IDs, timestamps, paths, tokens.** Task UUIDs are mono-truncated to 16 chars; times use `%Y-%m-%d %H:%M:%S UTC`.
- **No trailing periods** on table cells, badges, or labels. Periods only in full sentences.
- **Numbers are unformatted small / comma-separated large.** "Heartbeat 60 s", "Local Tokens 1,243,891".

### Real examples lifted from the codebase

```
Pigents                                ← brand wordmark (sidebar)
Agents · Tasks · Audit Log · Messages  ← top-level nav, sentence case

Tasks                                  ← h1, no decoration
+ Create Task                          ← inline-disclosure trigger
— select agent —                       ← placeholder option in <select>

Assign to Agent
Payload (JSON)
Heartbeat Interval (s)
Local Model
API Key (leave blank to keep)

No tasks found.                        ← empty state
No memory entries.                     ← empty state
not configured · enabled · disabled    ← bot-identity status

Save Changes · Save Slack · Filter · Clear · Remove
configured — leave blank to keep       ← password help text

claude-haiku-4-5-20251001              ← values are exact, never humanized
qwen2.5:1.5b (recommended for Pi 4)    ← parenthetical hint allowed
```

### What is **not** Pigents

- Onboarding flows with celebration screens
- Modal dialogs with hero illustrations
- Marketing capitalisation (Title Case Buttons)
- Tooltips on every cell — the dashboard uses `title=""` for native browser tooltips, nothing custom

---

## Visual Foundations

### Mood

Function-first admin. The dashboard reads like a well-formatted technical document: zinc neutrals, sharp 1px borders, mono cells, sticky table headers. Color is **earned** — indigo is the only saturated hue in chrome (active nav, primary buttons, focus rings). Pink (`#db2777`, "Pigents accent") is reserved for moments that need brand identity (e.g., a wordmark mark, a key marketing surface — **not** routine UI).

### Color

| Role                  | Token                  | Hex       | Where it appears                                  |
| --------------------- | ---------------------- | --------- | ------------------------------------------------- |
| Primary               | `--color-primary`      | `#4f46e5` | `.btn-primary`, active sidebar item, focus rings |
| Primary hover         | `--color-primary-hover`| `#4338ca` | `.btn-primary:hover`                              |
| Accent                | `--color-accent`       | `#db2777` | Brand mark; deliberately rare in chrome           |
| Ink (text + sidebar)  | `--color-ink`          | `#18181b` | `.sidebar` bg, headings, body text                |
| Ink soft              | `--color-ink-soft`     | `#27272a` | Sidebar hover row                                 |
| App bg                | `--color-bg`           | `#f4f4f5` | `body` background                                 |
| Surface               | `--color-surface`      | `#ffffff` | Cards, tables                                     |
| Surface alt           | `--color-surface-alt`  | `#fafafa` | Even-row table stripes                            |
| Border                | `--color-border`       | `#e4e4e7` | All default borders                               |
| Border strong         | `--color-border-strong`| `#d4d4d8` | Emphasised borders (rare)                         |
| Muted                 | `--color-muted`        | `#71717a` | Form labels, help text, time cells                |
| Text soft             | `--color-text-soft`    | `#52525b` | `.btn-sm` text                                    |

Status pairs (each is a `bg` tint + matching darker `text`):

| State    | Text       | Bg         |
| -------- | ---------- | ---------- |
| success  | `#15803d`  | `#dcfce7`  |
| warning  | `#854d0e`  | `#fef9c3`  |
| error    | `#991b1b`  | `#fee2e2`  |
| info     | `#1d4ed8`  | `#dbeafe`  |

The status palette drives **all** badges — `online/offline/idle`, `pending/in_progress/completed/failed/blocked/cancelled`, inbound/outbound message direction, audit-log event types. Always pair text + tint background; never use a flat block of saturated color.

### Typography

**No webfonts.** Pigents uses the OS stack on purpose — the dashboard is served from a Pi and needs to render without any font request. If you bring this system into a marketing artifact and want display type, you may layer a webfont *above* this base, but tokens should remain native.

```
sans:  system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif
mono:  ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace
```

Scale (in pixels, not rems — admin density beats document scaling):

| Token       | Size | Used for                                            |
| ----------- | ---- | --------------------------------------------------- |
| `--text-xs` | 11px | Badge labels, micro-help, table label-caps         |
| `--text-sm` | 12px | Mono cells, form help, small buttons               |
| `--text-base` | 14px | Default body, inputs, primary buttons              |
| `--text-md` | 16px | h2 / section headers within a page                 |
| `--text-lg` | 20px | h1 / page title; sidebar brand                     |
| `--text-xl` | 24px | `.stat-card` value                                 |
| `--text-2xl` | 30px | Reserved (marketing only)                          |

Headings use **600** (`--weight-semibold`); the sidebar brand and stat-card value use **700** (`--weight-bold`). Body weight is **400**. Labels use **600 + uppercase + 0.05em tracking**.

### Spacing

Pure 4px scale: `1, 2, 3, 4, 5, 6, 8, 10` → `4, 8, 12, 16, 20, 24, 32, 40px`. No 24px gap between an h2 and the card it titles — the h2 itself has `margin: 24 0 12`. Card interior padding is `--space-5` (20px). Card-to-card vertical rhythm is `--space-6` (24px).

### Radii

- Cards/tables/surfaces: **8px** (`--radius-lg`). The canonical Pigents corner.
- Inputs/buttons: **6px** (`--radius-md`).
- Small chips / btn-sm: **4px** (`--radius-sm`).
- Badges, avatars: **9999px** (`--radius-full`).
- 12px (`--radius-xl`) exists but is rare — reserved for feature panels.

### Shadows

Three levels — always paired with a 1px solid border, never a shadow alone:

```
--shadow-sm: 0 1px 2px rgba(0, 0, 0, .06);
--shadow-md: 0 1px 3px rgba(0, 0, 0, .08), 0 1px 2px rgba(0, 0, 0, .04);
--shadow-lg: 0 4px 12px rgba(0, 0, 0, .10);
```

Cards and the table wrapper use `--shadow-md`. `--shadow-lg` is reserved for elevated dialogs/menus (rare in the live dashboard). Inner shadows are not used.

### Borders

- Default: `1px solid var(--color-border)` (`#e4e4e7`).
- Strong: `1px solid var(--color-border-strong)` (`#d4d4d8`). Use rarely.
- Sticky table headers and tab strips use a single bottom border `1px solid var(--color-border)`.
- The active tab "bites" the strip with a `-1px` negative margin + `2px solid --color-primary` bottom — the canonical Pigents tab indicator.
- No double-borders. Cards do not stack inside cards.

### Focus & interaction states

- **Focus ring** (form fields): `outline: none; border-color: var(--color-primary); box-shadow: 0 0 0 3px rgba(79, 70, 229, .15);`. Always indigo at 15% opacity.
- **Button hover**: primary → `--color-primary-hover`; ghost → fill with `--color-bg`; danger → `filter: brightness(1.1)`.
- **Sidebar hover**: row goes from `--color-muted` text → white text on `--color-ink-soft` bg.
- **Active nav**: white text on `--color-primary` indigo pill.
- **Table row hover**: row bg goes to `--color-bg`.
- **Press states**: not used. No active-scale, no shadow-pop. Color shift is the entire interaction language.

### Transitions

Only one transition in the live CSS, and it's the model:

```css
transition: background .12s ease, color .12s ease;
```

Snappy, short, on color/background only. No bounces, no springs, no animated icons, no skeleton shimmer. Tabular data flicks in on `every 30s` htmx polls; that's the whole motion vocabulary.

### Backgrounds

- Pages: flat `--color-bg` (`#f4f4f5`).
- Surfaces: flat `--color-surface` (`#fff`).
- No gradients in chrome. No images, no patterns, no textures.
- The sidebar is flat `--color-ink` (`#18181b`) — the only large dark region.
- Marketing surfaces *may* introduce subtle gradients (indigo→pink at very low saturation), but the dashboard itself is opaque flat color end to end.

### Transparency & blur

Not used. There is no glassmorphism, no backdrop-filter, no semi-transparent overlay anywhere in the source. Status badges are *tinted but opaque*, not translucent.

### Cards

The defining Pigents surface: white, `border: 1px solid #e4e4e7`, `border-radius: 8px`, `box-shadow: --shadow-md`, `padding: 20px`, `margin-bottom: 24px`. The `.stat-card` variant tightens to `padding: 16px 20px` and `min-width: 150px`. The shadow is so subtle it reads as "lifted by a hair" — most of the visual weight comes from the border.

### Layout rules

- Two-region shell: `220px` dark sidebar (left) + `56px` top bar (white, bordered bottom) + content area.
- `padding: 24px` (`--space-6`) on `.content`.
- Cards stack with `margin-bottom: 24px`.
- Filter rows above tables use `flex; gap: 8px; flex-wrap: wrap`.
- Form fields use `display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px`.
- On `max-width: 640px` the sidebar collapses to a horizontal strip across the top.
- Fixed elements: none. The dashboard scrolls normally. Sticky-positioned: only table `<th>` cells.

---

## Iconography

**Pigents has no icon system.** Reading the entire dashboard CSS + every template — there is not a single `<svg>`, no icon font, no PNG glyph, no Lucide / Heroicons / Feather import, no emoji.

Where another product would reach for an icon, Pigents reaches for:

1. **A status badge** with a lowercase word: `online`, `offline`, `idle`, `pending`, `completed`, `failed`.
2. **A typographic glyph** baked into the copy itself:
   - `←` U+2190 LEFTWARDS ARROW — the back link (`← All Agents`).
   - `—` U+2014 EM DASH — universal empty placeholder.
   - `+` plain plus — disclosure / create affordance (`+ Create Task`).
   - `·` middle dot — separator in inline metadata.
   - `••••••••` bullets — masked-secret placeholder for password fields.
3. **A bold label.** "Slack" / "Telegram" / "Anthropic" / "OpenAI" are written out, never replaced with a logo.

**Do not introduce an icon library** into Pigents chrome without flagging it explicitly. If you are designing a marketing surface where icons are non-negotiable, use **Lucide** (`https://unpkg.com/lucide-static@latest/icons/{name}.svg`) at `stroke-width: 1.5`, `width/height: 16px`, `color: var(--color-muted)` for inline, `color: var(--color-text)` for emphasis. Lucide is the closest stylistic match to the existing zinc/indigo palette and stroke language. **This is a flagged substitution — there is no canonical Pigents icon set.**

The single visual brand asset is the **wordmark** ("Pigents"), rendered in `--weight-bold` system-ui at `--text-lg` (20px) in white on the sidebar's ink background. Everything else is text and rectangles.

> **Open ask:** the repo has no logo file, no favicon, no mark. The wordmark in `assets/pigents-wordmark.svg` is a literal transcription of the live CSS (`font-weight: 700; system-ui; #fff on #18181b`) so an artifact can drop it in without redrawing. If the project ships a real mark later, replace it.

---

## Index

The root of this project is the design system. Files & folders, top to bottom:

| Path                     | What's in it                                                                                          |
| ------------------------ | ----------------------------------------------------------------------------------------------------- |
| `README.md`              | This file — context, content rules, visual foundations, iconography.                                  |
| `SKILL.md`               | Front-matter skill manifest for use as an Agent Skill in Claude Code.                                 |
| `colors_and_type.css`    | All design tokens as CSS custom properties + base element styles. Drop into any page.                |
| `pigents.css`            | The full live dashboard CSS, lifted verbatim. Use this for fastest 1:1 chrome.                       |
| `fonts/`                 | Empty — Pigents uses native OS stacks deliberately. README inside explains.                          |
| `assets/`                | `pigents-wordmark.svg` (text mark, white on ink) + `pigents-wordmark-light.svg` (mark on light bg).  |
| `preview/`               | Small HTML cards that populate the Design System tab — one per atomic concept.                       |
| `ui_kits/dashboard/`     | Pixel-faithful recreation of the live dashboard as React components + an interactive `index.html`.   |

External references:

- **Repo:** https://github.com/MindsAtLargeRepos/Pigent
- **Live CSS source of truth:** `pigents/dashboard/static/css/pigents.css` inside that repo.
- **Voice source of truth:** `README.md`, `project_idea.md`, `CLAUDE.md` inside the repo.
- **Templates to model:** `pigents/dashboard/templates/*.html`.

If you have access to the repo, read the CSS file and a couple of the template files before designing anything new — they are short and self-explanatory.

---

## Caveats / known substitutions

- **No icon set in the source.** Documented above; Lucide is the suggested substitution if icons are needed and you must flag the call.
- **No real logo.** The wordmark in `assets/` is a literal-text SVG, not a designed mark.
- **No webfonts.** This is intentional. If your output is a marketing surface and you want display type, layer one *above* the tokens; do not modify `--font-sans` / `--font-mono`.
- **No motion design.** The single transition in the source CSS is 120ms ease on color/background. Resist springs/bounces unless the user explicitly asks for them.
- **One product.** No mobile, no marketing site, no docs site exist to reference. New surfaces should be invented honestly, marked as such, and stay within these foundations.
