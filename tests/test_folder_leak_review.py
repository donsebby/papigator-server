"""Nachprüfung des Ordnernamen-Lecks (Prüf-Agent 16.12.2026): Tag-Speichern ohne Verluste, Regeln, Verlauf.
Nur erfundene Daten."""
import sqlite3

import pytest

from app import db, processing
from app.db import connect, init_db


def _tag(api, name, scope="all"):
    return next((t for t in api.get("/tags", params={"scope": scope}).json() if t["name"] == name), None)


def _doc_tag_rows(doc_id):
    with connect() as con:
        return sorted((r["tag_id"], r["source"], r["name"], r["kind"]) for r in con.execute(
            "SELECT dt.tag_id, dt.source, t.name, t.kind FROM document_tags dt JOIN tags t ON t.id=dt.tag_id "
            "WHERE dt.document_id=?", (doc_id,)))


def test_b_rule_copies_private_parent_into_foreign_pot(admin, make_user):
    alex = admin
    kim = make_user("kim")
    alex.upload(text="x", title="Ablage", tags="Kxq-Geheim")
    folder = _tag(alex, "Kxq-Geheim")
    r = alex.post("/tags", json={"name": "Strom", "parent_id": folder["id"]})
    assert r.status_code == 201, r.text
    assert alex.post("/rules", json={"pattern": "stromzähler", "tag": "Strom"}).status_code in (200, 201)
    kd = kim.upload(text="Ablesung Stromzähler 2026", title="Ablesung").json()["id"]
    with connect() as con:
        processing.apply_rules(con, kd, "Ablesung Stromzähler 2026")
    names = {t["name"] for t in kim.get("/tags", params={"scope": "all"}).json()}
    detail = {t["name"] for t in kim.get(f"/documents/{kd}").json()["tags"]}
    assert "Kxq-Geheim" not in names and "Kxq-Geheim" not in detail, (names, detail)


def test_b2_rule_invisible_but_applied(admin, make_user):
    alex = admin
    bob = make_user("bob", is_admin=True)
    assert alex.post("/rules", json={"pattern": "stromzähler", "tag": "Strom"}).status_code in (200, 201)
    bd = bob.upload(text="Stromzähler", title="B").json()["id"]
    with connect() as con:
        processing.apply_rules(con, bd, "Stromzähler")
    tagged = {t["name"] for t in bob.get(f"/documents/{bd}").json()["tags"]}
    listed = [r["pattern"] for r in bob.get("/rules").json()] if isinstance(bob.get("/rules").json(), list) \
        else [r["pattern"] for r in bob.get("/rules").json().get("rules", [])]
    assert not ("Strom" in tagged and "stromzähler" not in listed), (tagged, listed)


def test_c_patch_keeps_ids_sources_case_ws(admin):
    alex = admin
    d = alex.upload(text="x", title="D", tags="Strom,Steuer,Auto").json()["id"]
    with connect() as con:
        con.execute("UPDATE document_tags SET source='llm' WHERE document_id=? AND tag_id=(SELECT id FROM tags WHERE name='Steuer')", (d,))
        con.execute("UPDATE document_tags SET source='rule' WHERE document_id=? AND tag_id=(SELECT id FROM tags WHERE name='Auto')", (d,))
    before = {n: i for i, _, n, _ in _doc_tag_rows(d)}
    r = alex.patch(f"/documents/{d}", json={"tags": ["  strom ", "STEUER", "Auto", "Auto", "Neu"]})
    assert r.status_code == 200, r.text
    after = {n: i for i, _, n, _ in _doc_tag_rows(d)}
    assert after["Strom"] == before["Strom"] and after["Steuer"] == before["Steuer"] and after["Auto"] == before["Auto"]
    assert set(after) == {"Strom", "Steuer", "Auto", "Neu"}
    r = alex.patch(f"/documents/{d}", json={"tags": ["Neu"]})
    assert {n for _, _, n, _ in _doc_tag_rows(d)} == {"Neu"}


def test_c_folder_parent_single_pot(admin):
    alex = admin
    alex.upload(text="x", title="H", tags="Haus")
    haus = _tag(alex, "Haus")
    alex.post("/tags", json={"name": "Strom", "parent_id": haus["id"]})
    d = alex.upload(text="y", title="D", tags="Strom").json()["id"]
    assert {(n, s) for _, s, n, _ in _doc_tag_rows(d)} == {("Strom", "user"), ("Haus", "parent")}
    # client echoes all shown names
    alex.patch(f"/documents/{d}", json={"tags": ["Strom", "Haus"]})
    assert {(n, s) for _, s, n, _ in _doc_tag_rows(d)} == {("Strom", "user"), ("Haus", "parent")}
    alex.patch(f"/documents/{d}", json={"tags": ["Haus"]})
    assert {(n, s) for _, s, n, _ in _doc_tag_rows(d)} == {("Haus", "user")}
    assert [x["title"] for x in alex.get("/documents", params={"tag": "Haus"}).json()].count("D") == 1


def test_d_person_typed_by_name(admin, make_user):
    alex = admin
    sam = make_user("sam")
    assert alex.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code in (200, 204)
    mia = alex.post("/persons", json={"name": "Mia"}).json()
    assert sam.post("/persons", json={"name": "Mia"}).json()["id"] == mia["id"]
    d = sam.upload(text="x", title="S").json()["id"]
    sam.patch(f"/documents/{d}", json={"tags": ["Mia"]})
    rows = _doc_tag_rows(d)
    assert rows and rows[0][0] == mia["id"], rows


def test_e_same_name_two_tags(admin, make_user):
    alex = admin
    sam = make_user("sam")
    assert alex.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code in (200, 204)
    mia = alex.post("/persons", json={"name": "Mia"}).json()
    sam.post("/persons", json={"name": "Mia"})
    d = sam.upload(text="x", title="S", tags="Mia").json()["id"]       # plain own "Mia"
    sam.post(f"/documents/{d}/person", json={"tag_id": mia["id"]})      # + person
    shown = [t["name"] for t in sam.get(f"/documents/{d}").json()["tags"]]
    before = _doc_tag_rows(d)
    assert len(before) == 2, before
    sam.patch(f"/documents/{d}", json={"tags": shown})
    assert _doc_tag_rows(d) == before, (before, _doc_tag_rows(d))


def _rows(doc_id):
    with connect() as con:
        return sorted((r["tag_id"], r["source"], r["name"], r["owner_id"]) for r in con.execute(
            "SELECT dt.tag_id, dt.source, t.name, t.owner_id FROM document_tags dt JOIN tags t ON t.id=dt.tag_id "
            "WHERE dt.document_id=?", (doc_id,)))


def test_g_hidden_same_name_as_parent(admin, make_user):
    alex = admin
    sam = make_user("sam")
    kim = make_user("kim")
    assert sam.put("/shares", json={"user_id": kim.id, "can_edit": True}).status_code in (200, 204)
    alex.upload(text="a", title="A", tags="Haus")                 # alex-owned "Haus" (kim cannot see it)
    alex_haus = _tag(alex, "Haus")["id"]
    sam.upload(text="s", title="S0", tags="Haus")                 # sam-owned "Haus"
    sam_haus = next(t for t in sam.get("/tags", params={"scope": "mine"}).json() if t["name"] == "Haus")["id"]
    assert sam_haus != alex_haus
    with connect() as con:
        con.execute("INSERT INTO tags(name, owner_id, created_by, parent_id) VALUES ('Strom', ?, ?, ?)", (sam.id, sam.id, sam_haus))
    d = sam.upload(text="x", title="D", tags="Strom").json()["id"]
    with connect() as con:   # e.g. person/residue from alex's pot carrying the same name
        con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?,?,'user')", (d, alex_haus))
    shown = [t["name"] for t in kim.get(f"/documents/{d}").json()["tags"]]
    assert sorted(shown) == ["Haus", "Strom"], shown
    r = kim.patch(f"/documents/{d}", json={"tags": ["Haus"]})   # kim removes Strom, keeps Haus
    assert r.status_code == 200
    assert "Haus" in [t["name"] for t in r.json()["tags"]], (r.json()["tags"], _rows(d))


def test_h_migration_old_trigger(admin, make_user):
    alex = admin
    sam = make_user("sam")
    alex.upload(text="a", title="A", tags="Geheim")
    geheim = _tag(alex, "Geheim")["id"]
    mia = alex.post("/persons", json={"name": "Mia"}).json()["id"]
    alex.patch(f"/tags/{mia}", json={"name": "Mia", "parent_id": geheim})
    d = sam.upload(text="s", title="S").json()["id"]
    con = sqlite3.connect(db.DB_PATH, isolation_level=None)
    con.execute("DROP TRIGGER document_tags_parents")
    con.execute("CREATE TRIGGER document_tags_parents AFTER INSERT ON document_tags BEGIN "
                "INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) "
                "SELECT new.document_id, parent_id, 'parent' FROM tags WHERE id = new.tag_id AND parent_id IS NOT NULL; END")
    con.execute("PRAGMA recursive_triggers=ON")
    con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?,?,'user')", (d, mia))
    con.execute("DELETE FROM settings WHERE key='parents_same_pot_v1'")
    con.close()
    assert (geheim, "parent") in {(r[0], r[1]) for r in _rows(d)}
    init_db()
    init_db()
    assert (geheim, "parent") not in {(r[0], r[1]) for r in _rows(d)}
    with connect() as con:
        assert "owner_id" in con.execute("SELECT sql FROM sqlite_master WHERE name='document_tags_parents'").fetchone()[0]
        assert con.execute("SELECT value FROM settings WHERE key='parents_same_pot_v1'").fetchone()


def test_j_history_person(admin, make_user):
    alex = admin
    sam = make_user("sam")
    assert alex.put("/shares", json={"user_id": sam.id, "can_edit": True}).status_code in (200, 204)
    assert sam.put("/shares", json={"user_id": alex.id, "can_edit": True}).status_code in (200, 204)
    mia = alex.post("/persons", json={"name": "Mia"}).json()["id"]
    d = sam.upload(text="s", title="S").json()["id"]
    assert alex.post(f"/documents/{d}/person", json={"tag_id": mia}).status_code == 200
    hist = sam.get(f"/documents/{d}/history").json()
    assert any(h["field"] == "tags" and "Mia" in (h["new"] or "") for h in hist), hist


def test_k_casefold_collision(admin):
    d = admin.upload(text="x", title="D", tags="Ärzte,ärzte").json()["id"]
    with connect() as con:
        before = sorted(r[0] for r in con.execute("SELECT tag_id FROM document_tags WHERE document_id=?", (d,)))
    assert len(before) == 2, before
    names = [t["name"] for t in admin.get(f"/documents/{d}").json()["tags"]]
    admin.patch(f"/documents/{d}", json={"tags": names})
    with connect() as con:
        after = sorted(r[0] for r in con.execute("SELECT tag_id FROM document_tags WHERE document_id=?", (d,)))
    assert after == before, (before, after)
