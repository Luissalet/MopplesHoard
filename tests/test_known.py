"""What is known about a thing: names in a text, dated facts, clashing figures, notes and settled values."""

import io
import time

import pytest
from fastapi.testclient import TestClient

from mopple_hoard.app import create_app
from mopple_hoard.brain_index import sync
from mopple_hoard.known._figures import figures
from mopple_hoard.skillbank.routes import bank_of

WORK = {"sphere": "work", "project": "studio"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    return create_app(tmp_path)


@pytest.fixture
def client(app):
    return TestClient(app)          # without the lifespan: no background threads in these tests


@pytest.fixture
def store(app):
    store = bank_of(app).store
    store.add_document("hoard://talos/meeting/2", "Reunión de primavera", None, [
        {"locator": "t:1", "text": "Ada Rivas pide el folleto con 48 páginas."},
        {"locator": "t:2", "text": "El presupuesto queda en 3.200 euros."}], scope=WORK, valid_from="2026-01-09")
    store.put_item("hoard://hermes/thread/9", "email", "Presupuesto del folleto", "Ada Rivas: aprobado con 2.950 euros.", scope=WORK,
                   valid_from="2026-01-11")
    store.put_item("hoard://people/person/5", "person", "Ada Rivas", "Dirige el estudio. Llama por la mañana.", scope=WORK)
    store.put_item("hoard://cicero/deck/1", "deck", "Propuesta del folleto", "Presupuesto de 3.200 euros para Ada Rivas.", scope=WORK,
                   valid_from="2026-01-10")
    store.link("hoard://cicero/deck/1", "hoard://talos/meeting/2", "derived-from", scope=WORK)
    return store


def ask(client, **body):
    answer = client.post("/api/known", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_thing_brings_names_links_and_the_figure_that_clashes(client, store):
    found = ask(client, uri="hoard://cicero/deck/1")
    assert [n["name"] for n in found["names"]] == ["Ada Rivas"]
    assert found["names"][0]["line"] == "Dirige el estudio."
    assert [(r["label"], r["title"]) for r in found["links"]] == [("Sale de", "Reunión de primavera")]
    clash, = found["differs"]
    assert clash["name"] == "Presupuesto" and clash["here"]["shown"] == "3.200 euros"
    assert [t["shown"] for t in clash["there"]] == ["2.950 euros"]
    assert [a["uri"] for a in clash["agree"]] == ["hoard://talos/meeting/2"]


def test_unsaved_text_marks_names_where_they_are(client, store):
    text = "Escribe a Ada Rivas y a nadie más."
    found = ask(client, text=text, title="Borrador", parts=["names"])
    start, end = found["names"][0]["spans"][0]
    assert text[start:end] == "Ada Rivas"
    assert "links" not in found


def test_a_settled_figure_reaches_every_place(client, store):
    answer = client.post("/api/known/settle", json={"label": "budget", "value": "2.950 euros", "source": "hoard://hermes/thread/9",
                                                    "uris": ["hoard://cicero/deck/1", "hoard://hermes/thread/9"]})
    assert answer.status_code == 200, answer.text
    clash, = ask(client, uri="hoard://cicero/deck/1")["differs"]
    assert clash["settled"]["value"] == "2.950 euros"
    # A text that already says the settled value has nothing left to look at.
    assert ask(client, title="Folleto de Ada Rivas", text="Ada Rivas acepta un presupuesto de 2.950 euros.")["differs"] == []


def test_a_note_about_a_thing_shows_with_it_in_its_scope(client, store):
    made = client.post("/api/known/note", json={"uri": "hoard://cicero/deck/1", "text": "Quitar la cuarta hoja", "about": "Propuesta"}).json()
    assert [n["text"] for n in ask(client, uri="hoard://cicero/deck/1")["notes"]] == ["Quitar la cuarta hoja"]
    assert store.get_item(made["uri"], scope={**WORK, "world": None})


def test_what_is_dated_ahead_and_facts_that_changed(client, store):
    store.put_item("hoard://kafka/deadline/1", "deadline", "Enviar el folleto a Ada Rivas", "", valid_from="2090-05-01")
    store.put_fact("hoard://cicero/deck/1", "papel", "120 g", valid_from="2025-01-01", valid_to="2025-06-01", state="ratified", scope=WORK)
    store.put_fact("hoard://cicero/deck/1", "papel", "90 g", valid_from="2025-06-01", state="ratified", scope=WORK)
    found = ask(client, uri="hoard://cicero/deck/1")
    assert [a["title"] for a in found["ahead"]] == ["Enviar el folleto a Ada Rivas"]
    fact, = found["facts"]
    assert (fact["value"], fact["was"][0]["value"]) == ("90 g", "120 g")
    dossier = client.get("/api/known/markdown", params={"uri": "hoard://cicero/deck/1"}).json()["markdown"]
    assert "Antes: 120 g" in dossier and "2.950 euros" in dossier


@pytest.mark.parametrize("text, expected", [
    ("La renta mensual es de 1.250,50 € desde marzo.", [("rent", "€", 1250.5)]),
    ("The budget is €3,200.", [("budget", "€", 3200.0)]),
    ("Entrega antes del 20 de febrero.", [("delivery", "date", "02-20")]),
    ("Tiene 34 años y vive en el 2.º B.", []),
    ("Costó 12 euros.", []),
])
def test_figures_are_read_with_what_names_them(text, expected):
    assert [(f["label"], f["unit"], f["value"]) for f in figures(text)] == expected


def test_vault_notes_and_entities_are_found_as_items(app, client, store, tmp_path):
    made = client.post("/api/agent/mopple_entity_save", headers=auth(tmp_path), json={
        "name": "Faro Norte", "type": "place", "aliases": ["el faro"], "relations": [{"rel": "located_in", "value": "Cabo Alto"}]}).json()
    client.post("/api/brain/note", json={"title": "Ideas", "content": "Subir a [[Faro Norte]] de noche."})
    sync(store, tmp_path)
    found = ask(client, text="Mañana iremos a Faro Norte.", title="Plan")
    assert found["names"][0]["uri"] == made["entity"]["uri"]
    assert found["names"][0]["facts"][0]["value"] == "Cabo Alto"
    assert "Ideas" in [m["title"] for m in found["mentions"]]
    client.request("DELETE", "/api/brain/note", params={"path": "Notes/Ideas.md"})
    assert sync(store, tmp_path)["removed"] == 1


def auth(tmp_path):
    return {"Authorization": "Bearer " + (tmp_path / "mcp-token").read_text().strip()}


def call(client, tmp_path, name, **arguments):
    answer = client.post("/api/agent/call", headers=auth(tmp_path), json={"name": name, "arguments": arguments}).json()
    assert answer.get("ok"), answer
    return answer


def test_anything_can_be_kept(app, client, store, tmp_path):
    kept = call(client, tmp_path, "mopple_keep", quote={"uri": "hoard://babel/book/1", "title": "Un libro", "text": "Una frase.", "locator": "p. 4"})["kept"]
    assert kept["kind"] == "note"
    source = tmp_path / "Manual del horno.md"
    source.write_text("# Limpieza\nCada mes.\n\n# Averías\nSi no calienta, mirar la resistencia.", encoding="utf-8")
    kept = call(client, tmp_path, "mopple_keep", path=str(source))["kept"]
    source.unlink()
    material = client.get("/api/family/material", params={"uri": kept["uri"], "type": "text/markdown"}).json()
    assert "mirar la resistencia" in material["text"]
    contact = call(client, tmp_path, "mopple_keep", contact={"name": "Bruno Sanz", "phone": "600 000 001"})["kept"]
    sync(store, tmp_path)
    assert ask(client, uri=contact["uri"], parts=["facts"])["facts"][0]["value"] == "600 000 001"
    things = client.get("/api/family/things", params={"kind": "note,document,entity"}).json()["things"]
    assert {t["title"] for t in things} == {"Un libro", "Manual del horno", "Bruno Sanz"}


def test_proposed_changes_are_kept_discarded_and_undone(app, client, store, tmp_path):
    text = "Primera idea del folleto.\n\nSegunda idea del folleto.\n\nTercera idea del folleto, la más larga de todas y la que más pesa al final."
    path = client.post("/api/brain/note", json={"title": "Folleto", "content": text}).json()["path"]
    uri = "hoard://mopple/note/Notes%2FFolleto.md"
    after = text.replace("Primera idea", "Portada").replace("la más larga", "la más corta")
    made = client.post("/api/family/proposals", json={"uri": uri, "request": "Repasa la nota", "changes": [
        {"path": "text", "after": after, "reason": "Más claro"}]}).json()
    assert [c["status"] for c in made["changes"]] == ["pending", "pending"]
    client.post(f"/api/family/proposals/{made['id']}/decide", json={"keep": [1], "discard": [2]})
    now = client.get("/api/brain/note", params={"path": path}).json()["user_zone"]
    assert now.startswith("Portada del folleto.") and "la más larga" in now
    client.post(f"/api/family/proposals/{made['id']}/undo", json={"changes": [1]})
    assert client.get("/api/brain/note", params={"path": path}).json()["user_zone"] == text

    ident = client.post("/api/brain/entities", json={"name": "Ada Rivas", "type": "person"}).json()["entity"]["id"]
    uri = f"hoard://mopple/entity/{ident}"
    made = client.post("/api/family/proposals", json={"uri": uri, "request": "Completa la ficha", "changes": [
        {"path": "summary", "after": "Dirige el estudio"}, {"path": "relations/new", "after": {"rel": "lives_in", "value": "Gijón"}}]}).json()
    done = client.post(f"/api/family/proposals/{made['id']}/decide", json={"keep": "all"}).json()
    assert len(done["kept"]) == 2 and not done["failed"]
    relations = client.get(f"/api/brain/entities/{ident}").json()["relations"]
    assert [(r["rel"], r["dst_value"]) for r in relations] == [("lives_in", "Gijón")]
    client.post(f"/api/family/proposals/{made['id']}/undo", json={"changes": [2]})
    assert client.get(f"/api/brain/entities/{ident}").json()["relations"] == []


def test_a_pass_cut_half_way_does_not_lose_the_links_between_notes(tmp_path, monkeypatch):
    from urllib.parse import unquote

    from mopple_hoard import brain_index
    from mopple_hoard.store import Store
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        client.post("/api/brain/note", json={"title": "El faro", "content": "Véase [[Marta]] y [[La isla]]."})
        client.post("/api/brain/note", json={"title": "Marta", "content": "Fontanera."})
    store = Store(tmp_path / "again.db")

    def linked():
        with store._transaction() as conn:
            return sorted(unquote(row["to_uri"]).rsplit("/", 1)[-1] for row in conn.execute("SELECT to_uri FROM edges WHERE rel = 'wikilink'"))

    link = store.link
    monkeypatch.setattr(store, "link", lambda *a, **k: (_ for _ in ()).throw(OSError("no power")))
    with pytest.raises(OSError):
        brain_index.sync(store, tmp_path)
    assert linked() == []
    monkeypatch.setattr(store, "link", link)
    brain_index.sync(store, tmp_path)
    assert linked() == ["Marta.md"]
    assert brain_index.sync(store, tmp_path)["written"] == 0
    with TestClient(create_app(tmp_path)) as client:       # a note that did not exist when it was first linked
        client.post("/api/brain/note", json={"title": "La isla", "content": "Al norte."})
    brain_index.sync(store, tmp_path)
    assert linked() == ["La isla.md", "Marta.md"]


def test_a_pass_reads_only_what_changed_and_still_follows_the_links(tmp_path, monkeypatch):
    import os

    from mopple_hoard.brain import notes
    from mopple_hoard.store import Store
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        app.state.brain_index.stop()                # the app's own passes would be counted too
        app.state.brain_index._thread.join(10)
        for title, text in (("El faro", "Véase [[La isla]]."), ("Marta", "Fontanera."), ("Puerto", "Con [[Marta]].")):
            client.post("/api/brain/note", json={"title": title, "content": text})
        store = Store(tmp_path / "again.db")
        read, real = [], notes.read_note
        monkeypatch.setattr(notes, "read_note", lambda owner, path: read.append(path) or real(owner, path))

        def passes():
            read.clear()
            return sync(store, tmp_path)

        a_while_ago = time.time() - 60

        def age():
            for path in tmp_path.rglob("*.md"):
                os.utime(path, (a_while_ago, a_while_ago))

        age()
        assert passes()["written"] >= 3 and len(read) == 3
        assert passes()["written"] == 0 and read == []
        client.post("/api/brain/note", json={"title": "La isla", "content": "Al norte."})
        age()
        passes()
        assert sorted(p.rsplit("/", 1)[-1] for p in read) == ["El faro.md", "La isla.md"], "the new one, and the one that pointed at it"
        assert passes()["written"] == 0 and read == []
        with store._transaction(write=True) as conn:
            conn.execute("DELETE FROM items WHERE title = 'Marta'")
        assert passes()["written"] == 1 and [p.rsplit("/", 1)[-1] for p in read] == ["Marta.md"], "a copy that is missing is made again"
        next(tmp_path.rglob("Marta.md")).unlink()
        assert passes()["removed"] == 1


def test_a_note_just_kept_is_copied_alone(tmp_path, monkeypatch):
    from mopple_hoard import brain_index, keep
    from mopple_hoard.store import Store
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    with TestClient(create_app(tmp_path)) as client:
        client.post("/api/brain/note", json={"title": "Marta", "content": "Fontanera."})
    store = Store(tmp_path / "again.db")
    monkeypatch.setattr(brain_index, "sync", lambda *a, **k: pytest.fail("keeping a note does not wait for the whole vault"))
    kept = keep.keep(store, tmp_path, text="El grifo del faro gotea.", title="Grifo")
    assert store.get_item(kept["uri"], scope_mode="all")["title"] == "Grifo"


def test_the_copy_of_the_vault_follows_a_write(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    app = create_app(tmp_path)
    with TestClient(app) as client:
        client.post("/api/brain/note", json={"title": "Receta de pan", "content": "Harina y agua."})
        for _ in range(60):
            hits = client.post("/api/store/recall", json={"query": "harina"}).json()["hits"]
            if hits:
                break
            time.sleep(0.1)
        assert hits[0]["title"] == "Receta de pan"


def test_an_agent_also_reads_what_the_person_keeps_there(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from mopple_hoard import known as module
    from mopple_hoard.hoard_link import fam_taste
    from mopple_hoard.tools import _known

    asked = []
    monkeypatch.setattr(fam_taste, "brief", lambda uri, **kw: asked.append(uri) or {"text": "Cabecera\n- No añadas adverbios en -mente (descartó 18 de 20)", "preferences": ["P"]})
    monkeypatch.setattr(_known, "ask", lambda *a: {"ok": True, "title": "La casa", "took_ms": 1})
    context = SimpleNamespace(store=None, data_dir=tmp_path)
    found = _known.known(context, _known.Known(uri="hoard://writer/chapter/7"))
    assert found["prefers"] == ["No añadas adverbios en -mente (descartó 18 de 20)"] and asked == ["hoard://writer/chapter/7"]
    text = _known.known(context, _known.Known(uri="hoard://writer/chapter/7", format="markdown"))["markdown"]
    assert "## Lo que se conserva y se descarta aquí\n\n- No añadas adverbios" in text
    assert "prefers" not in _known.known(context, _known.Known(uri="hoard://writer/chapter/7", parts=["facts"]))
    monkeypatch.setattr(fam_taste, "brief", lambda uri, **kw: None)
    assert "prefers" not in _known.known(context, _known.Known(uri="hoard://writer/chapter/7")) and "prefers" not in module.PARTS


def test_a_link_to_a_thing_of_another_app_shows_its_name_and_not_its_address(client, store, monkeypatch):
    from mopple_hoard.known import titles
    calls = []

    def ask_hub(method, path, *, body=None, headers=None, timeout=0):
        calls.append(path)
        return answer

    monkeypatch.setattr(titles, "ask_hub", ask_hub)
    monkeypatch.setattr(titles, "_titles", {})
    monkeypatch.setattr(titles, "_silent_until", 0.0)
    store.link("hoard://cicero/deck/1", "hoard://darwin/gap/7", "about", scope=WORK)
    look = lambda: next(r["title"] for r in client.post("/api/family/known", json={"uri": "hoard://cicero/deck/1"}).json()["links"] if r["uri"] == "hoard://darwin/gap/7")
    answer = (0, {}, None)
    assert look() == "hoard://darwin/gap/7" and look() == "hoard://darwin/gap/7" and len(calls) == 1      # no Hub: the address stays and it is not asked again at once
    monkeypatch.setattr(titles, "_silent_until", 0.0)
    answer = (200, {}, io.BytesIO(b'{"ok": true, "thing": {"title": "Medir planos en papel"}}'))
    assert look() == "Medir planos en papel" == look() and len(calls) == 2
