---
name: pigents-design
description: Use this skill to generate well-branded interfaces and assets for Pigents (a multi-agent orchestration system for Raspberry Pi clusters), either for production or throwaway prototypes/mocks/etc. Contains essential design guidelines, colors, type, fonts, assets, and UI kit components for prototyping.
user-invocable: true
---

Read the `README.md` file within this skill, and explore the other available files.

If creating visual artifacts (slides, mocks, throwaway prototypes, etc), copy assets out and create static HTML files for the user to view. Start by linking `colors_and_type.css` (tokens + base elements) or `pigents.css` (the full live dashboard CSS, lifted verbatim — fastest 1:1 chrome). The wordmark lives in `assets/`.

If working on production code, you can copy assets and read the rules here to become an expert in designing with this brand. The single canonical source is `colors_and_type.css` for tokens and `pigents.css` for component primitives — these are byte-identical to the live dashboard styles in the source repo (`MindsAtLargeRepos/Pigent`, file `pigents/dashboard/static/css/pigents.css`).

The `ui_kits/dashboard/` folder contains a pixel-faithful React recreation of the Pigents web dashboard (the only graphical product surface). Use those components as a starting point when mocking dashboard screens; they already use the design tokens.

If the user invokes this skill without any other guidance, ask them what they want to build or design, ask some questions, and act as an expert designer who outputs HTML artifacts _or_ production code, depending on the need. Some specific things to ask:

- Which Pigents surface are they extending — the existing dashboard, or a new surface (CLI output, marketing site, slide deck) that doesn't exist in the source?
- Are they sticking to native OS stacks (the default) or layering a webfont for display type?
- Is the output for the Pi-hosted dashboard (must be lightweight) or a higher-fidelity artifact (slide, PDF, etc.) that can afford more visual flourish?
- Do they need to introduce iconography? The source has none — flag any icon-set choice as a substitution.

**Voice & tone rules** (lifted from the codebase):
- Lowercase status enums (`pending`, `in_progress`, `completed`, `failed`, `blocked`, `cancelled`).
- Sentence case for headings; imperative for actions ("Create Task", "Save Changes").
- No emoji, ever. No exclamation marks. No marketing capitalisation.
- Em dash `—` for empty placeholders. Mono font for IDs, timestamps, paths, tokens.
- Direct factual copy. "No tasks found." not "Looks like you don't have any tasks yet!"

**Visual rules**:
- Indigo (`#4f46e5`) primary, zinc neutrals, status palette (success/warning/error/info) for badges.
- Pink (`#db2777`) accent is sparing — brand mark moments only.
- 8px corner radius for cards/tables, 6px for inputs/buttons, full-pill for badges/avatars.
- 1px solid borders + `--shadow-md` on cards. No gradients in chrome. No glassmorphism.
- 120ms ease on color/background — the entire motion vocabulary.
