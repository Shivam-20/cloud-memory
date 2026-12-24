"""Source contracts for the Users, Audit, Help and Review screens."""
import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "memory_mcp"
STATIC = PACKAGE / "web" / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_every_recorded_action_has_a_plain_sentence() -> None:
    recorded = set(re.findall(r'action="([a-z_]+\.[a-z_]+)"', "".join(
        path.read_text(encoding="utf-8") for path in (PACKAGE / "web").glob("*.py"))))
    # Workspace admin actions use the generic wording.
    recorded = {a for a in recorded if not a.startswith("organization.")}
    assert len(recorded) > 25
    table = _read("app.js").split("const AUDIT_TEXT = {", 1)[1].split("\n};", 1)[0]
    assert recorded <= set(re.findall(r'"([a-z_.]+)":', table))


def test_ids_are_unique_and_script_lookups_exist() -> None:
    html = _read("index.html")
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    # Unguarded bindings run during boot: a missing element would break the app.
    bound = re.findall(r'\n\s+\$\("#([\w-]+)"\)\.addEventListener', _read("app.js"))
    made_by_script = set(re.findall(r'id="([\w-]+)"', _read("app.js")))
    assert bound and set(bound) - made_by_script <= set(ids)


def test_side_panel_forms_wait_outside_the_inert_page() -> None:
    html = _read("index.html")
    shell_end = html.index("</main>")
    for name in ("side-panel", "side-store", "tok-form", "wh-form", "skill-prompt-body"):
        assert html.index(f'id="{name}"') > shell_end


def test_old_skill_address_opens_help() -> None:
    js = _read("app.js")
    assert 'if (route.tab === "skill") route.tab = "help";' in js
    assert 'data-tab="skill"' not in _read("index.html")


def test_token_snippet_points_at_the_mcp_endpoint() -> None:
    assert '"url": "${base}/api/mcp"' in _read("app.js")


def test_review_groups_cover_every_tool() -> None:
    js = _read("product-ui.js")
    tools = set(re.findall(r"(\w+):\[\"", js.split("const tools = {", 1)[1].split("};", 1)[0]))
    groups = js.split("const groups = {", 1)[1].split("};", 1)[0]
    assert tools == set(re.findall(r'"([a-z]+)"', groups))
