"""Änderungsverlauf je Dokument (30.11.2026): nur echte Änderungen, mit Person und Zeit; Rechte wie beim Öffnen."""
from app import history
from app.db import connect


def _hist(api, doc_id):
    r = api.get(f"/documents/{doc_id}/history")
    assert r.status_code == 200, r.text
    return r.json()


def test_changes_are_recorded_once_with_person(admin):
    i = admin.upload("Rechnung Stadtwerke", "Strom").json()["id"]
    h = _hist(admin, i)
    assert [e["field"] for e in h] == ["created"]
    admin.patch(f"/documents/{i}", json={"title": "Stromrechnung", "due_date": "2026-12-15", "amount": 84.2})
    # Alles noch einmal mitgeschickt (wie das Web): keine neuen Einträge
    admin.patch(f"/documents/{i}", json={"title": "Stromrechnung", "due_date": "2026-12-15", "amount": 84.2})
    admin.patch(f"/documents/{i}", json={"due_done": True})
    admin.patch(f"/documents/{i}", json={"tags": ["Strom", "Haus"]})
    admin.patch(f"/documents/{i}", json={"tags": ["Haus", "Strom"]})          # gleiche Tags: nichts
    h = _hist(admin, i)
    fields = [e["field"] for e in h]
    assert fields[:2] == ["tags", "due_done"] and set(fields[2:5]) == {"amount", "due_date", "title"} and fields[5:] == ["created"], fields
    title = next(e for e in h if e["field"] == "title")
    assert (title["old"], title["new"], title["who"], title["actor"]) == ("Strom", "Stromrechnung", "Alex", "user")
    assert next(e for e in h if e["field"] == "amount")["new"] == "84.20"
    assert next(e for e in h if e["field"] == "tags")["new"] == "Haus, Strom"
    assert next(e for e in h if e["field"] == "due_done")["new"] == "1"


def test_trash_restore_owner_and_rights(admin, sam):
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    i = admin.upload("Brief", "Brief").json()["id"]
    admin.delete(f"/documents/{i}")
    admin.post(f"/documents/{i}/restore")
    assert [e["field"] for e in _hist(admin, i)][:2] == ["restore", "trash"]
    assert _hist(sam, i)[0]["field"] == "restore"                     # Partner mit Leserecht sieht den Verlauf
    sam.put("/shares", json={"user_id": admin.id, "can_edit": True})
    admin.post("/documents/owner", json={"document_ids": [i], "owner_id": sam.id})
    own = _hist(sam, i)[0]
    assert (own["field"], own["old"], own["new"]) == ("owner_id", "Alex", "sam")
    # Ohne Leserecht: 404
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    j = admin.upload("Privat", "Privat").json()["id"]
    admin.delete(f"/shares/{sam.id}")
    assert sam.get(f"/documents/{j}/history").status_code == 404


def test_ai_entry_and_cleanup(admin):
    i = admin.upload("Brief", "Brief").json()["id"]
    with connect() as con:
        history.add(con, i, None, "ai", actor="ai")
    e = _hist(admin, i)[0]
    assert (e["field"], e["actor"], e["who"]) == ("ai", "ai", None)
    with connect() as con:   # Begrenzung je Dokument
        for n in range(history.MAX_PER_DOC + 5):
            history.add(con, i, admin.id, "title", str(n), str(n + 1))
        assert con.execute("SELECT COUNT(*) FROM document_history WHERE document_id=?", (i,)).fetchone()[0] == history.MAX_PER_DOC
    admin.delete(f"/documents/{i}?permanent=true")
    with connect() as con:
        assert con.execute("SELECT COUNT(*) FROM document_history WHERE document_id=?", (i,)).fetchone()[0] == 0
