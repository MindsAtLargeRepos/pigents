# Skills

Skills are single-file Python tools that agents can call while working on a
task. They run in a **locked-down subprocess** — no credentials, no database
access, hard resource limits — and reach platform services (memory,
messaging) only through an allowlisted host-call protocol.

Four skills ship in `skills/`: `read_memory`, `write_memory`, `send_message`,
`web_search`. Drop your own `.py` file in the same directory
(`PIGENTS_SKILLS_DIR`, default `skills`) to add one.

## Anatomy of a skill

```python
"""One-line summary of what the skill does."""
from pigents.skills.sdk import host_call   # only if you need host services

MANIFEST = {
    "name": "read_memory",
    "description": "Read a stored value from memory.",   # shown to the LLM
    "input_schema": {"key": "str", "namespace": "str"},
    "output_schema": {"value": "any | null", "found": "bool"},
}

def execute(input_data: dict) -> dict:
    ...
    return {"value": ..., "found": True}
```

Rules:

- **`MANIFEST` must be a literal dict** at module top level. Discovery parses
  the file's AST and extracts it with `ast.literal_eval` — skill code is
  *never executed* during discovery, so a broken or malicious file in the
  skills directory can't run anything inside the agent process. Non-literal
  manifests, missing `execute`, or unparseable files are logged and skipped.
- **`execute(input_data: dict) -> dict`** is the entry point; `async def`
  works too. Return a dict; return `{"error": "..."}` (or raise) to fail.
- Files starting with `_` are ignored (internal helpers).
- The `description` and schemas are what the model sees when deciding to use
  the tool — write them for an LLM, short and concrete.

## Enabling skills for an agent

On startup each agent scans the skills directory and syncs every valid
manifest into the `skills` table (`enabled_by_default` is `false` for new
rows). A skill is available to an agent only if its name is in that agent's
`enabled_skills` list — editable from the dashboard's agent detail page.
This is deliberate: dropping a file into `skills/` never silently arms every
agent with it.

During execution, skill results feed back into the model in a bounded tool
loop (a capped number of iterations per task), and each call is audited.

## The sandbox

Each invocation runs `python _runner.py <skill_path>` as a fresh subprocess:

| Constraint | Value |
|---|---|
| Wall-clock timeout | 30 s (includes host-call time); the whole process group is SIGKILLed |
| CPU time | 30 s (`RLIMIT_CPU`) |
| Address space | 512 MB (`RLIMIT_AS`) |
| Open files | 128 (`RLIMIT_NOFILE`) |
| File writes | 16 MB (`RLIMIT_FSIZE`) |
| Environment | scrubbed to `PATH`, `LANG`, `HOME` (HOME = a throwaway tempdir) |
| Working dir | fresh temporary directory, deleted afterwards |
| argv / env secrets | none — input arrives on stdin, so nothing leaks via `ps` |

What the sandbox is **not**: a container or syscall-level jail. Skills can
open network connections and read world-readable files. Treat skill code as
*trusted-but-constrained* — review what you put in the skills directory. See
[security.md](security.md).

## The wire protocol

Newline-delimited JSON over stdin/stdout:

1. Parent writes one line to the skill's stdin: the input object.
2. The skill may emit host calls on stdout and read responses from stdin:

   ```
   stdout →  {"host_call": {"id": 1, "method": "memory.get", "params": {"key": "k"}}}
   stdin  ←  {"id": 1, "result": {"value": 42, "found": true}}     (or {"id": 1, "error": "..."})
   ```

3. The final stdout line is `{"result": {...}}` or `{"error": "..."}`.

Stray `print()` lines that aren't valid JSON are ignored (logged at debug),
and stderr is captured for diagnostics — but keep protocol hygiene in mind
when printing from a skill.

You normally don't touch the protocol directly:
`pigents.skills.sdk.host_call(method, params)` does the exchange for you and
raises `HostCallError` on rejection.

## Host-call API (v1)

The parent agent process validates every call against an allowlist and
executes it **scoped to the calling agent's identity** — skills pass business
parameters only, never credentials, DSNs, or UUIDs.

| Method | Params | Returns |
|---|---|---|
| `memory.get` | `{key, namespace?}` | `{value, found}` |
| `memory.set` | `{key, value, namespace?}` | `{ok}` |
| `message.send` | `{content, to_agent?}` | `{ok, recipients}` |

- `namespace` is `private` (default — this agent only) or `collective`
  (shared across the collective); anything else falls back to `private`.
- `message.send` without `to_agent` broadcasts to every other agent in the
  collective, and NOTIFYs each recipient so they wake immediately.
- Unknown methods are rejected; failures come back as the host-call `error`
  and surface in the skill as `HostCallError`.

## Example: a skill using host calls

```python
"""Remember the last thing said to each agent."""
from pigents.skills.sdk import host_call

MANIFEST = {
    "name": "note_to",
    "description": "Send a note to another agent and remember that you sent it.",
    "input_schema": {"agent": "str", "note": "str"},
    "output_schema": {"ok": "bool"},
}

def execute(input_data: dict) -> dict:
    agent = str(input_data.get("agent", "")).strip()
    note = str(input_data.get("note", "")).strip()
    if not agent or not note:
        return {"error": "agent and note are required"}
    host_call("message.send", {"content": note, "to_agent": agent})
    host_call("memory.set", {"key": f"last_note_to_{agent}", "value": note})
    return {"ok": True}
```

Test it without any Pigents infrastructure — the protocol is just pipes:

```bash
echo '{"agent": "mac", "note": "hi"}' | python pigents/skills/_runner.py skills/note_to.py
```

(Host calls will fail in this bare invocation — the parent normally answers
them — but manifest validation, input handling, and error paths are easy to
exercise this way. The unit-test suite has fixtures for a scripted host side;
see `tests/unit/` for examples.)
