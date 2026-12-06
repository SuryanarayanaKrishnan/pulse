"""The daily live check (.github/workflows/live-smoke.yml) must only probe routes the app serves.

On 2026-12-03 the share relay replaced the plain-text split routes, but the live check kept asking for
/v1/splits/groups and failed every day with a 404 while the server was healthy.
"""

import re
from pathlib import Path

from starlette.routing import Match

from app.main import app

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "live-smoke.yml"


def _probed() -> set[tuple[str, str]]:
    text = WORKFLOW.read_text(encoding="utf-8")
    calls = {(m, p) for m, p in re.findall(r'call\("(GET|POST|PUT|DELETE)",\s*"(/[^"]*)"', text)}
    loop = re.search(r"for p in \((.*?)\):", text, re.S)
    assert loop, "live-smoke.yml: auth loop not found"
    calls |= {("GET", p) for p in re.findall(r'"(/v1/[^"]*)"', loop.group(1))}
    return calls


def _served(method: str, path: str) -> bool:
    scope = {"type": "http", "method": method, "path": path, "root_path": ""}
    for route in app.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return True
    return False


def test_live_smoke_only_probes_routes_that_exist() -> None:
    probed = _probed()
    assert ("GET", "/health") in probed and len(probed) > 10
    missing = sorted(f"{m} {p}" for m, p in probed if not _served(m, p))
    assert not missing, f"live-smoke.yml probes routes the app does not serve: {missing}"
