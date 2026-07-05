"""Idempotent seeding of personas into Postgres (`pigents seed`).

The source of truth for agent personas is editable markdown in
``personas/<agent>/<filename>.md``. Seeding ensures a collective exists,
ensures an ``agents`` row per persona directory (upsert by unique name), and
upserts each markdown file into ``agent_instruction_files`` — which is what
the runtime and dashboard actually read. Re-running is always safe.
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path

from sqlalchemy import text

from pigents.db.session import build_engine

logger = logging.getLogger(__name__)

DEFAULT_PERSONAS_DIR = Path(__file__).resolve().parent.parent / "personas"


def load_persona_files(
    agents: list[str] | None = None,
    personas_dir: Path | None = None,
) -> dict[str, dict[str, str]]:
    """Return ``{agent_name: {filename: content}}`` from the personas directory.

    Each agent is a sub-directory; each ``*.md`` file inside is one instruction
    file keyed by its full filename (e.g. ``persona.md``).
    """
    root = personas_dir or DEFAULT_PERSONAS_DIR
    result: dict[str, dict[str, str]] = {}
    if not root.is_dir():
        return result
    for agent_dir in sorted(root.iterdir()):
        if not agent_dir.is_dir():
            continue
        if agents and agent_dir.name not in agents:
            continue
        files = {
            md.name: md.read_text(encoding="utf-8").strip() + "\n"
            for md in sorted(agent_dir.glob("*.md"))
        }
        if files:
            result[agent_dir.name] = files
    return result


async def seed(
    db_url: str,
    agents: list[str] | None = None,
    personas_dir: Path | None = None,
) -> int:
    """Seed collective, agents, and instruction files. Returns files written."""
    personas = load_persona_files(agents, personas_dir)
    if not personas:
        raise SystemExit(
            f"No persona files found under {personas_dir or DEFAULT_PERSONAS_DIR}"
        )

    engine = build_engine(db_url)
    written = 0
    try:
        async with engine.begin() as conn:
            # Ensure a collective exists (adopt the oldest, else create "default").
            row = await conn.execute(
                text("SELECT id FROM collectives ORDER BY created_at LIMIT 1")
            )
            crow = row.one_or_none()
            if crow is not None:
                collective_id = uuid.UUID(str(crow[0]))
            else:
                collective_id = uuid.uuid4()
                await conn.execute(
                    text(
                        "INSERT INTO collectives (id, name, created_at)"
                        " VALUES (:id, 'default', NOW())"
                        " ON CONFLICT (name) DO NOTHING"
                    ),
                    {"id": str(collective_id)},
                )
                print(f"  + collective 'default' ({collective_id})")

            for agent_name, files in personas.items():
                # Ensure the agents row exists (agents also self-register at
                # startup; seeding just makes personas attachable up front).
                await conn.execute(
                    text(
                        "INSERT INTO agents"
                        " (id, collective_id, name, role, status, created_at)"
                        " VALUES (:id, :cid, :name, 'general', 'offline', NOW())"
                        " ON CONFLICT (name) DO NOTHING"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "cid": str(collective_id),
                        "name": agent_name,
                    },
                )
                row = await conn.execute(
                    text("SELECT id FROM agents WHERE name = :name"),
                    {"name": agent_name},
                )
                agent_id = uuid.UUID(str(row.one()[0]))

                for filename, content in files.items():
                    await conn.execute(
                        text(
                            "INSERT INTO agent_instruction_files "
                            "(id, agent_id, filename, content) "
                            "VALUES (:id, :agent_id, :filename, :content) "
                            "ON CONFLICT ON CONSTRAINT "
                            "agent_instruction_files_agent_filename_unique "
                            "DO UPDATE SET content = EXCLUDED.content, "
                            "updated_at = now()"
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "agent_id": str(agent_id),
                            "filename": filename,
                            "content": content,
                        },
                    )
                    written += 1
                    print(f"  ✓ {agent_name}/{filename}")
    finally:
        await engine.dispose()
    return written
