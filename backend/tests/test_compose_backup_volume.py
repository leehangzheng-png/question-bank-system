"""Compose persistence contract for SQLite backup packages."""

from pathlib import Path

import yaml


COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def test_backend_backups_survive_container_recreation():
    """A database volume without its backup files cannot support restore."""
    config = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    mounts = config["services"]["backend"]["volumes"]

    assert "backend_backups:/app/backups" in mounts
    assert "backend_backups" in config["volumes"]
