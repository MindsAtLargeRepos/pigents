"""Skill registry: sync discovered skills to Postgres and filter by agent config (P4-02, P4-03)."""
from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from pigents.skills.loader import SkillManifest, scan_skills_dir

logger = logging.getLogger(__name__)


async def sync_skills(skills_dir: Path, session: AsyncSession) -> list[SkillManifest]:
    """Scan skills_dir and upsert each valid skill into the skills table.

    Returns the full list of discovered manifests (regardless of enabled state).
    """
    manifests = scan_skills_dir(skills_dir)
    now = datetime.now(UTC)

    for m in manifests:
        manifest_json = json.dumps(
            {
                "name": m.name,
                "description": m.description,
                "input_schema": m.input_schema,
                "output_schema": m.output_schema,
            }
        )
        await session.execute(
            text(
                """
                INSERT INTO skills
                    (id, name, path, manifest, enabled_by_default, last_synced_at, created_at)
                VALUES (:id, :name, :path, cast(:manifest as jsonb), false, :now, :now)
                ON CONFLICT (name) DO UPDATE SET
                    path            = EXCLUDED.path,
                    manifest        = EXCLUDED.manifest,
                    last_synced_at  = EXCLUDED.last_synced_at
                """
            ),
            {
                "id": str(uuid.uuid4()),
                "name": m.name,
                "path": str(m.path),
                "manifest": manifest_json,
                "now": now,
            },
        )

    await session.commit()
    logger.info("Synced %d skill(s) to registry", len(manifests))
    return manifests


def filter_enabled(
    manifests: list[SkillManifest],
    enabled_skills: list[str],
) -> dict[str, SkillManifest]:
    """Return name→manifest for skills in the agent's enabled_skills list (SKL-03)."""
    enabled_set = set(enabled_skills)
    return {m.name: m for m in manifests if m.name in enabled_set}
