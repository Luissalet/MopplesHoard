"""Skill drafts from saved sources: reading, the model's answer checked, review, publishing and staleness."""

from fastapi.testclient import TestClient

from mopple_hoard.app import create_app
from mopple_hoard.skillbank import open_bank
from mopple_hoard.skillbank._draft import Drafts, select
from mopple_hoard.store import open_store

ANSWER = {
    "name": "Prueba: elegir tasa de aprendizaje",
    "description": "Úsala para elegir la tasa de aprendizaje de una red antes de entrenarla (prueba).",
    "when_to_use": ["Antes de entrenar una red nueva"],
    "steps": ["Barre tasas de 1e-5 a 1 en escala logarítmica", "Elige la mayor antes de que diverja la pérdida"],
    "checks": ["La pérdida baja en las primeras iteraciones"],
    "concepts": [{"term": "tasa de aprendizaje", "meaning": "tamaño del paso del gradiente"}],
    "sources": [{"locator": "tema1.md · Tasa", "why": "el barrido"}, {"locator": "p. 999", "why": "inventada"}],
    "tags": ["prueba", "entrenamiento"],
}


def fake_chat(messages, **kw):
    assert "[tema1.md · Tasa]" in messages[1]["content"]
    return {"ok": True, "json": ANSWER, "model": "fake-model"}


def notes(tmp_path):
    folder = tmp_path / "apuntes"
    folder.mkdir()
    (folder / "tema1.md").write_text("# Tasa\nBarrer la tasa de aprendizaje en escala logarítmica.\n"
                                     "# Pérdida\nVigilar que la pérdida baje.\n", encoding="utf-8")
    return folder


def test_draft_from_a_folder_of_notes_is_checked_reviewed_and_published(tmp_path):
    store = open_store(tmp_path)
    bank = open_bank(tmp_path, store=store)
    drafts = Drafts(tmp_path, bank=lambda: bank, store=lambda: store, chat=fake_chat)
    draft = drafts.create(path=str(notes(tmp_path)))
    assert draft["state"] == "draft" and draft["model"] == "fake-model"
    assert [s["locator"] for s in draft["fields"]["sources"]] == ["tema1.md · Tasa"]
    assert any("p. 999" in w for w in draft["warnings"])
    assert "## Pasos" in draft["body"] and "1. Barre tasas" in draft["body"] and "tema1.md · Tasa" in draft["body"]
    assert bank.get("prueba-elegir-tasa-de-aprendizaje", log=False) is None      # nothing in the bank yet
    drafts.update(draft["id"], description=draft["description"] + " Revisada.")
    out = drafts.publish(draft["id"])
    assert out["skill"]["state"] == "shelved" and "from-source" in out["skill"]["tags"]
    assert drafts.get(draft["id"])["state"] == "published"
    assert drafts.check(draft["id"])["stale"] is False
    (tmp_path / "apuntes" / "tema2.md").write_text("# Otro\nMás texto de prueba.\n", encoding="utf-8")
    assert drafts.check(draft["id"])["stale"] is True
    again = drafts.regenerate(draft["id"])
    assert len(again["history"]) == 1 and drafts.check(draft["id"])["stale"] is False


def test_draft_from_a_store_item_and_without_a_model(tmp_path):
    store = open_store(tmp_path)
    store.put_item("hoard://links/digest/prueba-1", "digest", "Vídeo de prueba",
                   "00:01 Introducción. 02:10 Cómo barrer la tasa de aprendizaje.", scope={"sphere": "work"})
    drafts = Drafts(tmp_path, bank=lambda: open_bank(tmp_path, store=store), store=lambda: store,
                    chat=lambda messages, **kw: {"ok": False, "error": "no_model"})
    assert drafts.sources("tasa")[0]["uri"] == "hoard://links/digest/prueba-1"
    draft = drafts.create(uri="hoard://links/digest/prueba-1")
    assert draft["model"] is None and draft["source"]["app"] == "links"
    assert draft["fields"]["steps"] and any("Sin modelo" in w for w in draft["warnings"])
    assert drafts.discard(draft["id"])["state"] == "discarded"


def test_select_keeps_the_budget_and_the_focus():
    passages = [{"locator": f"p. {n}", "text": ("relleno " * 300) + ("bayes" if n == 40 else "")} for n in range(80)]
    chosen = select(passages, "bayes", budget=6000)
    assert sum(len(p["text"]) for p in chosen) <= 6000 + 600
    assert any(p["locator"] == "p. 40" for p in chosen)


def test_draft_routes(tmp_path, monkeypatch):
    import mopple_hoard.skillbank._draft as module
    monkeypatch.setattr(module, "_family_chat", fake_chat)
    client = TestClient(create_app(tmp_path))
    made = client.post("/api/skillbank/drafts", json={"path": str(notes(tmp_path))}).json()
    assert made["state"] == "draft"
    assert client.get("/api/skillbank/drafts").json()["drafts"][0]["id"] == made["id"]
    token = (tmp_path / "mcp-token").read_text().strip()
    tool = client.post("/api/agent/mopple_skill_draft", headers={"Authorization": f"Bearer {token}"},
                       json={"action": "publish", "draft_id": made["id"]}).json()
    assert tool["ok"] and tool["skill"]["state"] == "shelved"
