"""Tests du système d'orchestration natif MARKETING 360.

Vérifie la composition du système (un coordinateur, six spécialistes) et
l'attribution des mains (outils) : seul l'agent Digital Marketing reçoit
`tool-mcp` (accès aux serveurs MCP, dont le navigateur Playwright). Aucun autre
agent ne l'obtient par défaut (attribution volontairement restreinte).
"""
from __future__ import annotations

SYSTEM_ID = "system-marketing-360"
DIGITAL_ID = "agent-marketing-360-digital"


def _agents(client) -> list[dict]:
    return client.get("/api/v1/agents", params={"orchestrator_id": SYSTEM_ID}).json()["items"]


def test_systeme_marketing_360_complet(client):
    agents = _agents(client)
    assert len(agents) == 7
    assert sum(1 for a in agents if a["role"] == "orchestrator") == 1
    assert sum(1 for a in agents if a["role"] == "specialist") == 6


def test_digital_marketing_recoit_tool_mcp(client):
    """Digital Marketing dispose de l'accès navigateur/MCP (branché, pas inventé)."""
    tools = client.get(f"/api/v1/agents/{DIGITAL_ID}/tools").json()["items"]
    assert "tool-mcp" in [tool["id"] for tool in tools]


def test_autres_agents_sans_tool_mcp(client):
    """Aucun agent du système, hors Digital Marketing, n'obtient tool-mcp."""
    for agent in _agents(client):
        if agent["id"] == DIGITAL_ID:
            continue
        tools = client.get(f"/api/v1/agents/{agent['id']}/tools").json()["items"]
        assert "tool-mcp" not in [tool["id"] for tool in tools], agent["id"]
