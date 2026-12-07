"""Architecture guard (standard section 9, rules 10 and 11) - static, no DB, no Redis.

Violations that exist today are listed once in `tests/architecture_baseline.txt`
(one line per violation: `<rule> <file>`). The test fails on a violation that is
not in the baseline, and on a baseline line that is no longer a violation, so
the list only gets shorter.

Regenerate the baseline (only to shrink it): `python -m tests.architecture.test_architecture`.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "identity_app"
BASELINE = REPO / "tests" / "architecture_baseline.txt"

MAX_LINES = 800
SETTINGS_MODULE = "identity_app.core.settings"
FORBIDDEN_IN_DOMAIN = {"fastapi", "sqlalchemy", "redis", "httpx", "requests", "pydantic_settings", "asyncpg", "psycopg"}
# Where the settings object may be read (relative to identity_app/).
SETTINGS_ALLOWED = ("core/", "main.py")
SETTINGS_ALLOWED_LAYERS = ("infra", "presentation")

pytestmark = pytest.mark.unit


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _layer(path: Path) -> str | None:
    """`identity_app/modules/<m>/<layer>/...` -> layer, else None."""
    parts = path.relative_to(APP).parts
    if len(parts) >= 4 and parts[0] == "modules":
        return parts[2]
    return None


def test_domain_and_application_never_touch_correlation_or_telemetry():
    """Standard section 10: business code never reads headers, ContextVars or OpenTelemetry."""
    banned = (
        "opentelemetry",
        "contextvars",
        "identity_app.core.logging",
        "identity_app.core.tracing",
        "identity_app.core.http_client",
        "identity_app.core.observability",
    )
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        if _layer(path) not in {"domain", "application"}:
            continue
        bad = {name for name in _imports(path) if name.startswith(banned)}
        if bad:
            offenders.append(f"{_rel(path)}: {sorted(bad)}")
    assert not offenders, offenders


def test_shared_kernel_outside_infra_is_pure():
    """Standard section 9, rule 14: `shared_kernel/` (except `infra/`) imports no technology."""
    offenders = []
    for path in sorted((APP / "shared_kernel").rglob("*.py")):
        if "infra" in path.relative_to(APP / "shared_kernel").parts:
            continue
        bad = {name for name in _imports(path) if name.split(".")[0] in FORBIDDEN_IN_DOMAIN}
        if bad:
            offenders.append(f"{_rel(path)}: {sorted(bad)}")
    assert not offenders, offenders


def collect_violations() -> set[str]:
    violations: set[str] = set()
    for path in sorted(APP.rglob("*.py")):
        rel = _rel(path)
        layer = _layer(path)
        imported = _imports(path)

        if layer == "domain":
            for name in imported:
                if name.split(".")[0] in FORBIDDEN_IN_DOMAIN or name.startswith(SETTINGS_MODULE):
                    violations.add(f"domain-imports-technology {rel}")

        if layer == "application" and any(".infra" in f".{n}" and n.startswith("identity_app") for n in imported):
            violations.add(f"application-imports-infra {rel}")

        reads_settings = any(n == SETTINGS_MODULE or n.startswith(f"{SETTINGS_MODULE}.") for n in imported)
        app_rel = path.relative_to(APP).as_posix()
        allowed = app_rel.startswith(SETTINGS_ALLOWED) or layer in SETTINGS_ALLOWED_LAYERS
        if reads_settings and not allowed:
            violations.add(f"settings-read-outside-allowed-layers {rel}")

        if len(path.read_text(encoding="utf-8").splitlines()) > MAX_LINES:
            violations.add(f"file-over-{MAX_LINES}-lines {rel}")
    return violations


def read_baseline() -> set[str]:
    if not BASELINE.exists():
        return set()
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def test_no_new_architecture_violation():
    new = collect_violations() - read_baseline()
    assert not new, (
        "New architecture violation(s) (standard section 9). Fix the code, do not add to the baseline:\n"
        + "\n".join(sorted(new))
    )


def test_baseline_has_no_stale_line():
    stale = read_baseline() - collect_violations()
    assert not stale, "Fixed already - remove these lines from tests/architecture_baseline.txt:\n" + "\n".join(
        sorted(stale)
    )


if __name__ == "__main__":  # pragma: no cover
    current = collect_violations()
    header = (
        "# Architecture baseline (standard section 9). One line per violation: <rule> <file>.\n# Only remove lines.\n"
    )
    BASELINE.write_text(header + "".join(f"{v}\n" for v in sorted(current)), encoding="utf-8")
    sys.stderr.write(f"{len(current)} violation(s) written" + chr(10))
