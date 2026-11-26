"""Local policy checks for image inputs when Docker is unavailable.

These guard the specific accidental-copy regression; an actual image-layer
inspection remains necessary in a Docker-capable environment.
"""

from pathlib import Path
import re


BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"


def _copy_sources(dockerfile: Path) -> list[str]:
    sources = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("COPY "):
            continue
        # The project uses simple COPY instructions with optional --chown.
        fields = [field for field in line.split() if not field.startswith("--")]
        sources.extend(fields[1:-1])
    return sources


def test_backend_image_copies_only_source_and_migrations():
    """A future broad COPY or data COPY must not reintroduce local data."""
    sources = _copy_sources(BACKEND / "Dockerfile")
    assert sources
    assert set(sources) <= {
        "requirements.txt", "app/", "alembic/", "alembic.ini",
        "vendor/sqlite/sqlite-amalgamation-3530400.zip", "tools/build_sqlite.py",
        "sqlite_runtime.py", "sitecustomize.py", "tools/migrate.py",
        "tools/audit_foreign_keys.py", "tools/check_readiness.py",
    }


def test_backend_image_includes_read_only_foreign_key_audit():
    """The documented audit entry point must be available in the image."""
    assert "tools/audit_foreign_keys.py" in _copy_sources(BACKEND / "Dockerfile")


def test_backend_context_excludes_local_state_and_secrets():
    """A build context must omit local database, backups and .env files."""
    ignored = set((BACKEND / ".dockerignore").read_text(encoding="utf-8").splitlines())
    assert {"data/", "backups/", "uploads/", "logs/", ".env", ".env.*", "venv/"} <= ignored
    assert {"**/.env", "**/.env.*", "**/*.db", "**/*.bak", "**/*.qbbackup"} <= ignored


def test_backend_runtime_is_non_root_with_empty_writable_directories():
    """The final image user must own fresh runtime directories."""
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"(?m)^USER qbank$", dockerfile)
    assert re.search(r"(?m)^RUN mkdir -p /app/data /app/uploads /app/backups /app/logs", dockerfile)
    assert "chown -R qbank:qbank /app/data /app/uploads /app/backups /app/logs" in dockerfile


def test_frontend_context_excludes_local_secret_and_build_outputs():
    """Frontend COPY . . must not include developer .env or old dist."""
    ignored = set((FRONTEND / ".dockerignore").read_text(encoding="utf-8").splitlines())
    assert {".env", ".env.*", "node_modules/", "dist/", ".git/"} <= ignored
    assert {"**/.env", "**/.env.*"} <= ignored
