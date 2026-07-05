# Dashboard UI Kit

A pixel-faithful React recreation of the Pigents web dashboard — the only graphical surface in the product.

## Source of truth

This kit mirrors `pigents/dashboard/` in https://github.com/MindsAtLargeRepos/Pigent. Where the live dashboard is Jinja + htmx server-rendered, this kit is a small React app that demonstrates the same components, screens, and interactions in a single self-contained `index.html`. The CSS is imported verbatim from `../../pigents.css` (lifted from `pigents/dashboard/static/css/pigents.css`) so the components stay byte-identical to production.

## Files

| File           | What it is                                                                                         |
| -------------- | -------------------------------------------------------------------------------------------------- |
| `index.html`   | Entry point. Loads React + Babel + the JSX modules and mounts the app. Open this to interact.    |
| `AppShell.jsx` | The persistent chrome: sidebar (nav) + topbar (page title + live clock).                          |
| `ui.jsx`       | Atomic primitives: `Badge`, `Card`, `StatCard`, `Button`, `Filters`, `Avatar`, `MonoCell`, etc.  |
| `pages.jsx`    | The five screen components: `AgentsPage`, `AgentDetailPage`, `TasksPage`, `AuditPage`, `MessagesPage`. |
| `data.js`      | A fake in-memory store of agents, tasks, audit entries, messages. Mutates as you interact.       |

## Screens covered

1. **Agents** — table of all registered agents, with health/status badges, heartbeat times, task counts. Live-polled in production via htmx every 30s; here a button refreshes from the in-memory store.
2. **Agent Detail** — token stat cards, configuration form (role, heartbeat, local model, cloud model + API key, enabled skills), bot identities (Slack + Telegram), memory viewer.
3. **Tasks** — `+ Create Task` collapsible disclosure, status/agent filter row, paginated table with mono UUIDs, started/completed timestamps, and result/error cells.
4. **Audit Log** — filterable table of agent events with event-type badges (`completed` green, `failed` red, default `pending` blue).
5. **Messages** — inbound/outbound filterable table for Slack + Telegram conversations routed through each agent.

## Interactions wired up

- Clicking an agent name → opens that agent's detail screen.
- "+ Create Task" disclosure expands a form; submitting it pushes a new task into the in-memory store and the table reflects it instantly.
- Filter selects on every list page update the rendered rows.
- The clock in the topbar ticks live (seconds resolution).
- Sidebar nav highlights the active route.

These are **cosmetic** behaviours — there is no real Postgres, no real LISTEN/NOTIFY. The kit's job is high-fidelity visuals + interaction patterns, not a working agent runtime.

## What is intentionally absent

- Real authentication.
- htmx polling (replaced with manual refresh buttons).
- The `_memory_edit_row.html` inline editor (it's an htmx swap — would need a different abstraction in React).
- The cloud-provider hidden-field JS coupling — the kit just shows the select.
