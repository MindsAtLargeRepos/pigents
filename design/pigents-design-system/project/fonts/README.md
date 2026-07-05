# Fonts

Pigents uses **native OS stacks** deliberately — there are no webfonts shipped with the source.

```
--font-sans: system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
--font-mono: ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
```

**Rationale (from the live CSS comments + project context):** the dashboard is served from a Raspberry Pi to a local network. A webfont request is a network round-trip that buys nothing — admin density and instant render beat brand differentiation. The mono stack is critical because the dashboard renders UUIDs, timestamps, raw JSON payloads, and tokens in `.mono` cells; the OS mono is what reads tabular.

**Do not introduce a webfont into the design tokens.** If you're producing a marketing surface and want display type, layer it *above* these tokens; never replace `--font-sans` or `--font-mono`.

**No font files needed.** This folder is intentionally empty. If you're cloning the system for a context where the native stack is unavailable (e.g., a printed PDF or a slide deck whose target machine lacks `system-ui`), the closest matches on Google Fonts are:

- Sans → **Inter** (very close metrics; the modern web's `system-ui` analog)
- Mono → **JetBrains Mono** or **IBM Plex Mono**

Flag the substitution to the user if you make it.
