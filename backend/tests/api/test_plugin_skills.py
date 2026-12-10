import json
import re
from pathlib import Path

from amoeba_api.services.agent_runtime import registry
from amoeba_api.services.agent_runtime.system_agents import CONNECTOR_GRANTS

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins/amoeba"


def _skills() -> list[Path]:
    return sorted(PLUGIN.glob("skills/*/SKILL.md"))


def _frontmatter(text: str) -> dict[str, str]:
    block = text.split("---", 2)[1]
    return dict(re.findall(r"^(\w+):\s*(.+)$", block, re.M))


def test_every_skill_tool_is_a_connector_tool():
    skills = _skills()
    assert {p.parent.name for p in skills} == {"what-needs-me", "month-end-close"}
    for path in skills:
        text = path.read_text()
        meta = _frontmatter(text)
        assert meta["name"] == path.parent.name
        assert meta["description"]
        section = text.split("## Tools", 1)[1].split("\n## ", 1)[0]
        names = re.findall(r"`([a-z_]+)`", section)
        assert names, path
        for name in names:
            spec = registry.by_model_name(name)
            assert spec is not None, f"{path.parent.name}: unknown tool {name}"
            assert spec.key in CONNECTOR_GRANTS, f"{name} is not a connector tool"


def test_plugin_has_no_mcp_json():
    assert not (PLUGIN / ".mcp.json").exists()


def test_plugin_manifest_name():
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    assert manifest["name"] == "amoeba"
    # The plugin is MIT (see plugins/amoeba/LICENSE); the rest of Amoeba is AGPL-3.0.
    assert manifest["license"] == "MIT"
