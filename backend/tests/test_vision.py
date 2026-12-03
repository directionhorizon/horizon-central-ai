"""Vue de HORIZON : capture d'écran et compréhension d'image.

Aucun écran réel ni appel réseau : la capture et le modèle sont simulés. On vérifie
que la main RÉPOND, qu'elle transmet bien l'image au modèle multimodal, et qu'elle
échoue **honnêtement** quand il n'y a pas d'écran.
"""
from __future__ import annotations

from horizon import llm, tool_runtime, vision


def _fake_chat(seen: list):
    async def _chat(row, messages, *, model=None, temperature=0.2, timeout_s=60.0, tools=None):
        seen.append(messages)
        return {
            "content": "Un bureau avec un navigateur ouvert et un message d'erreur.",
            "tool_calls": [], "model": "m", "provider_id": "p", "provider_name": "P", "usage": {},
        }

    return _chat


def _provider(monkeypatch) -> None:
    from horizon import native_engine

    monkeypatch.setattr(
        native_engine,
        "choose_provider",
        lambda db: {"id": "p", "name": "P", "base_url": "http://x", "default_model": "m"},
    )


def test_vision_capture_puis_decrit(client, monkeypatch, tmp_path):
    """La main capture (simulé), transmet l'image au modèle et renvoie sa description."""
    image = tmp_path / "ecran.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    monkeypatch.setattr(vision, "capture_screen", lambda: image)
    seen: list = []
    monkeypatch.setattr(llm, "chat", _fake_chat(seen))
    _provider(monkeypatch)

    response = client.post("/api/v1/tools/tool-vision/run", json={"params": {"action": "screen"}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["action"] == "screen"
    assert result["description"]

    # Preuve : l'image est bien PARVENUE au modèle multimodal.
    content = seen[0][0]["content"]
    assert isinstance(content, list)
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_vision_sans_ecran_explique_pourquoi(client, monkeypatch):
    """Sur un hôte sans affichage, l'échec est explicite — jamais une image inventée."""

    def _boom():
        raise vision.VisionError("Capture impossible : cet hôte n'a pas d'affichage.")

    monkeypatch.setattr(vision, "capture_screen", _boom)
    response = client.post("/api/v1/tools/tool-vision/run", json={"params": {"action": "screen"}})
    assert response.status_code >= 400
    assert "affichage" in response.text


def test_vision_analyse_une_image_locale(client, monkeypatch, tmp_path):
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 32)
    seen: list = []
    monkeypatch.setattr(llm, "chat", _fake_chat(seen))
    _provider(monkeypatch)

    response = client.post(
        "/api/v1/tools/tool-vision/run",
        json={"params": {"action": "analyze", "path": str(image), "question": "Que vois-tu ?"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"]["description"]
    assert seen[0][0]["content"][0]["text"] == "Que vois-tu ?"


def test_vision_refuse_une_image_absente(client, monkeypatch):
    _provider(monkeypatch)
    response = client.post(
        "/api/v1/tools/tool-vision/run",
        json={"params": {"action": "analyze", "path": "C:/inexistant/rien.png"}},
    )
    assert response.status_code >= 400


def test_assistant_a_la_vue(client):
    """`tool-vision` (et `tool-ocr`) sont réellement branchées pour l'assistant."""
    ids = [
        tool["id"]
        for tool in client.get("/api/v1/agents/agent-horizon-assistant/tools").json()["items"]
    ]
    assert "tool-vision" in ids
    assert "tool-ocr" in ids
    assert "tool-vision" in tool_runtime.executable_tools()
    assert "tool-ocr" in tool_runtime.executable_tools()
