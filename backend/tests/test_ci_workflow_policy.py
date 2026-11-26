"""GitHub must discover CI, and smoke must inspect readiness payload."""

from pathlib import Path


def test_ci_workflow_is_at_repository_root_and_checks_readiness_payload():
    git_root = Path(__file__).resolve().parents[2]
    workflow = git_root / ".github" / "workflows" / "ci.yml"
    assert workflow.is_file()
    source = workflow.read_text(encoding="utf-8")
    assert "branches: [master, main]" in source
    assert "working-directory: backend" in source
    assert "working-directory: frontend" in source
    assert "docker exec qbank-backend-smoke python tools/check_readiness.py" in source
    assert "python -S tools/run_tests.py tests/" in source
    assert "npm run typecheck" in source


def test_ci_enforces_locks_browser_suite_and_coverage():
    root = Path(__file__).resolve().parents[2]
    source = (root / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert 'tools/lock_dependencies.py --check' in source
    assert '--require-hashes' in source
    assert '-r requirements-dev.txt' in source
    assert 'pip check' in source
    assert 'npm test' in source
    assert 'QB_TEST_PYTHON: python' in source
    assert 'fetch-depth: 0' in source
    assert 'diff-cover coverage.xml' in source
    assert '--fail-under=85' in source
    assert 'github.event.pull_request.base.sha' in source
