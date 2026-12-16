"""Umstellung „Tags je Bestand“ (tags_owner_v1) an einer Datenbank im alten Format mit absichtlich verzwickten Daten:
Tags in Beständen, die sich nicht sehen, fremde Oberordner, Personen, Notfallmappe, Aufbewahrung, Regeln und Links.
Prüft, dass nichts verloren geht und jeder danach genau dieselben Namen sieht wie vorher (alte Regeln aus
folders.hidden_tag_ids bis 28.11.2026). Öffentliche Instanzen können die Umstellung nicht proben – das hier ist ihr Schutz."""
import sqlite3

from app import config, tagmigrate
from app.db import DB_PATH, connect

OLD_TAGS = """CREATE TABLE tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, color TEXT,
    parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL, created_by INTEGER, kind TEXT)"""


def _old_world(alex, sam, kim):
    """Dokumente über die API, dann die Tag-Tabelle von Hand ins alte Format (ein Tag je Name, serverweit)."""
    docs = {k: u.upload(text=k, title=k).json()["id"] for k, u in (
        ("a_arzt", alex), ("k_arzt", kim), ("k_psych", kim), ("a_strom", alex), ("k_strom", kim),
        ("k_anwalt", kim), ("a_mia", alex), ("s_mia", sam), ("a_notfall", alex), ("k_trash", kim))}
    con = sqlite3.connect(DB_PATH, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    # Trigger, wie ihn eine Datenbank von damals hatte (ohne Bestands-Prüfung, die kam erst 15.12.2026)
    trig = ("CREATE TRIGGER document_tags_parents AFTER INSERT ON document_tags BEGIN "
            "INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) "
            "SELECT new.document_id, parent_id, 'parent' FROM tags WHERE id = new.tag_id AND parent_id IS NOT NULL; END")
    con.execute("DROP TRIGGER document_tags_parents")
    con.execute("DELETE FROM document_tags")
    con.execute("DROP TABLE tags")
    con.execute(OLD_TAGS)
    con.execute(trig)
    con.execute("DELETE FROM settings WHERE key=?", (tagmigrate.FLAG,))
    A, S, K = alex.id, sam.id, kim.id
    t = {}
    for name, created_by, parent, kind, color in [
            ("Haus", A, None, None, "#123456"),      # Admin-Ordner nur als Oberordner → bleibt gemeinsam
            ("Strom", A, "Haus", None, None),        # an Dokumenten von alex und kim (keine Partner) → Kopie
            ("Arzt", A, None, None, "#aa0000"),      # alex und kim → Kopie mit Farbe und Aufbewahrung
            ("Psychotherapie", K, None, None, None),  # nur kim
            ("Scheidung", K, None, None, None),      # kims Ordner ohne eigene Dokumente
            ("Anwalt", K, "Scheidung", None, None),
            ("Mia", A, None, "person", None),        # Person von alex und sam
            ("Notfallmappe", A, None, "emergency", None),
            ("Leer", S, None, None, None)]:          # leerer Ordner eines Nicht-Admins
        t[name] = con.execute("INSERT INTO tags(name, created_by, parent_id, kind, color) VALUES (?,?,?,?,?)",
                              (name, created_by, t.get(parent), kind, color)).lastrowid
    for doc, tag in [("a_arzt", "Arzt"), ("k_arzt", "Arzt"), ("k_psych", "Psychotherapie"), ("a_strom", "Strom"),
                     ("k_strom", "Strom"), ("k_anwalt", "Anwalt"), ("a_mia", "Mia"), ("s_mia", "Mia"),
                     ("a_notfall", "Notfallmappe"), ("k_trash", "Arzt")]:
        con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?,?,'user')", (docs[doc], t[tag]))
    con.execute("UPDATE documents SET deleted_at=datetime('now') WHERE id=?", (docs["k_trash"],))
    con.execute("INSERT INTO persons(tag_id, user_id) VALUES (?,?), (?,?)", (t["Mia"], A, t["Mia"], S))
    con.execute("INSERT INTO retention(tag_id, years) VALUES (?, 10)", (t["Arzt"],))
    con.execute("INSERT INTO rules(pattern, tag_id, created_by, word) VALUES ('praxis', ?, ?, 0)", (t["Arzt"], K))
    con.execute("INSERT INTO rules(pattern, tag_id) VALUES ('abschlag', ?)", (t["Strom"],))
    con.execute("INSERT INTO share_links(token, user_id, kind, target, name) VALUES ('h1', ?, 'tag', ?, 'Arzt')", (K, str(t["Arzt"])))
    con.execute("INSERT INTO share_links(token, user_id, kind, target, name) VALUES ('h2', ?, 'upload', ?, 'Strom')", (A, str(t["Strom"])))
    con.close()
    with connect() as c:
        from app.db import add_parent_tags
        add_parent_tags(c)
    return docs, t


def _names(u):
    return {x["name"] for x in u.get("/tags", params={"scope": "all"}).json()}


def _doc_tags(u, doc_id):
    return {x["name"] for x in u.get(f"/documents/{doc_id}").json()["tags"]}


def test_migration_keeps_what_everyone_sees(admin, sam, make_user):
    alex, kim = admin, make_user("kim")
    alex.put("/shares", json={"user_id": sam.id, "can_edit": True})
    sam.put("/shares", json={"user_id": alex.id, "can_edit": True})
    docs, t = _old_world(alex, sam, kim)
    with connect() as con:
        before = {k: con.execute(f"SELECT COUNT(*) FROM {k}").fetchone()[0] for k in ("rules", "persons", "share_links")}
        self_set = con.execute("SELECT COUNT(*) FROM document_tags WHERE source!='parent'").fetchone()[0]

    stats = tagmigrate.migrate(DB_PATH)
    assert stats and stats["copies"] >= 2
    assert tagmigrate.migrate(DB_PATH) is None          # nur einmal

    with connect() as con:
        assert not con.execute("PRAGMA foreign_key_check").fetchall()
        assert {k: con.execute(f"SELECT COUNT(*) FROM {k}").fetchone()[0] for k in before} == before
        assert con.execute("SELECT COUNT(*) FROM document_tags WHERE source!='parent'").fetchone()[0] == self_set
        assert con.execute("SELECT 1 FROM sqlite_master WHERE name='document_tags_parents'").fetchone()
        owner = {r["name"]: r["owner_id"] for r in con.execute("SELECT name, owner_id FROM tags WHERE id IN "
                                                               f"({','.join(map(str, t.values()))})")}
        # „Haus“ hat Dokumente darunter (über „Strom“) → gehört dem Ersteller alex; nur die Notfallmappe ist gemeinsam
        assert owner["Haus"] == alex.id and owner["Notfallmappe"] is None
        assert owner["Psychotherapie"] == kim.id and owner["Scheidung"] == kim.id and owner["Leer"] == sam.id
        assert owner["Mia"] == alex.id
        arzt = con.execute("SELECT id, owner_id, color FROM tags WHERE name='Arzt' ORDER BY id").fetchall()
        assert {r["owner_id"] for r in arzt} == {alex.id, kim.id} and all(r["color"] == "#aa0000" for r in arzt)
        kim_arzt = next(r["id"] for r in arzt if r["owner_id"] == kim.id)
        assert con.execute("SELECT years FROM retention WHERE tag_id=?", (kim_arzt,)).fetchone()[0] == 10
        assert con.execute("SELECT tag_id FROM rules WHERE pattern='praxis'").fetchone()[0] == kim_arzt
        assert con.execute("SELECT target FROM share_links WHERE token='h1'").fetchone()[0] == str(kim_arzt)
        alex_strom = con.execute("SELECT id FROM tags WHERE name='Strom' AND owner_id=?", (alex.id,)).fetchone()[0]
        assert con.execute("SELECT target FROM share_links WHERE token='h2'").fetchone()[0] == str(alex_strom)
        # Oberordner im selben Bestand: kims „Strom“ liegt in kims Kopie von „Haus“ (den durfte sie vorher schon sehen)
        for r in con.execute("SELECT s.owner_id, p.owner_id, p.name FROM tags s JOIN tags p ON p.id=s.parent_id WHERE s.name='Strom'"):
            assert r[0] == r[1] and r[2] == "Haus"
        assert con.execute("SELECT 1 FROM sqlite_master WHERE name='tags_owner_name'").fetchone()

    # Jeder sieht dieselben Namen wie mit den alten Regeln
    assert _names(alex) == {"Haus", "Strom", "Arzt", "Mia", "Notfallmappe", "Leer"}
    assert _names(sam) == {"Haus", "Strom", "Arzt", "Mia", "Notfallmappe", "Leer"}
    assert _names(kim) == {"Haus", "Strom", "Arzt", "Psychotherapie", "Scheidung", "Anwalt", "Notfallmappe"}
    # … und an jedem Dokument dieselben Tags (samt Oberordner)
    assert _doc_tags(alex, docs["a_strom"]) == {"Strom", "Haus"}
    assert _doc_tags(kim, docs["k_strom"]) == {"Strom", "Haus"}
    assert _doc_tags(kim, docs["k_anwalt"]) == {"Anwalt", "Scheidung"}
    assert _doc_tags(sam, docs["s_mia"]) == {"Mia"}
    assert _doc_tags(kim, docs["k_arzt"]) == {"Arzt"}
    # Filter per Name findet weiter die eigenen Dokumente, Zähler nur sichtbare
    assert {d["id"] for d in kim.get("/documents", params={"tag": "Arzt"}).json()} == {docs["k_arzt"]}
    counts = {x["name"]: x["count"] for x in alex.get("/tags", params={"scope": "all"}).json()}
    assert counts["Arzt"] == 1 and counts["Strom"] == 1


def test_fresh_database_is_already_migrated():
    with connect() as con:
        assert con.execute("SELECT 1 FROM settings WHERE key=?", (tagmigrate.FLAG,)).fetchone()
        assert con.execute("SELECT 1 FROM sqlite_master WHERE name='tags_owner_name'").fetchone()
    assert config.DATA_DIR.exists()


# ---------- Verhalten nach der Umstellung ----------

def _owner_of(name, owner_id=None):
    with connect() as con:
        return [r[0] for r in con.execute("SELECT owner_id FROM tags WHERE name=? ORDER BY id", (name,))]


def test_partner_tags_land_in_owners_bestand(admin, sam):
    sam.put("/shares", json={"user_id": admin.id, "can_edit": True})
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    d = sam.upload(text="Brief", title="Brief").json()["id"]
    assert admin.patch(f"/documents/{d}", json={"tags": ["Kita"]}).status_code == 200
    assert _owner_of("Kita") == [sam.id]                       # Entscheidung 2: im Bestand des Dokuments


def test_same_name_in_separate_bestaende_stays_separate(admin, make_user):
    kim = make_user("kim")
    admin.upload(text="x", title="A", tags="Arzt")
    kim.upload(text="y", title="K", tags="Arzt")
    assert sorted(_owner_of("Arzt")) == sorted([admin.id, kim.id])
    kid = next(t["id"] for t in kim.get("/tags").json() if t["name"] == "Arzt")
    aid = next(t["id"] for t in admin.get("/tags").json() if t["name"] == "Arzt")
    assert kid != aid
    # Admin benennt „seinen“ Arzt um – kims Tag bleibt unberührt
    assert admin.patch(f"/tags/{aid}", json={"name": "Hausarzt"}).status_code == 200
    assert "Arzt" in {t["name"] for t in kim.get("/tags").json()}
    assert "Hausarzt" not in {t["name"] for t in kim.get("/tags").json()}
    # Admin kann kims Tag nicht über dessen ID anfassen
    assert admin.patch(f"/tags/{kid}", json={"name": "X"}).status_code == 404
    assert admin.delete(f"/tags/{kid}").status_code == 204
    assert "Arzt" in {t["name"] for t in kim.get("/tags").json()}


def test_partners_see_one_merged_entry(admin, sam):
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    sam.put("/shares", json={"user_id": admin.id, "can_edit": False})
    admin.upload(text="x", title="A", tags="Arzt")
    sam.upload(text="y", title="S", tags="Arzt")
    arzt = [t for t in admin.get("/tags", params={"scope": "all"}).json() if t["name"] == "Arzt"]
    assert len(arzt) == 1 and arzt[0]["count"] == 2 and len(arzt[0]["ids"]) == 2
    assert len(admin.get("/documents", params={"tag": "Arzt", "scope": "all"}).json()) == 2
    # Umbenennen über den Listeneintrag trifft beide (beide sichtbar)
    assert admin.patch(f"/tags/{arzt[0]['id']}", json={"name": "Ärztin"}).status_code == 200
    assert _owner_of("Arzt") == [] and sorted(_owner_of("Ärztin")) == sorted([admin.id, sam.id])


def test_owner_change_moves_tags(admin, sam):
    sam.put("/shares", json={"user_id": admin.id, "can_edit": True})
    admin.put("/shares", json={"user_id": sam.id, "can_edit": True})
    d = admin.upload(text="x", title="A", tags="Versicherung").json()["id"]
    assert admin.post("/documents/owner", json={"document_ids": [d], "owner_id": sam.id}).status_code == 200
    assert {t["name"] for t in sam.get(f"/documents/{d}").json()["tags"]} == {"Versicherung"}
    with connect() as con:
        tid = con.execute("SELECT tag_id FROM document_tags WHERE document_id=?", (d,)).fetchone()[0]
        assert con.execute("SELECT owner_id FROM tags WHERE id=?", (tid,)).fetchone()[0] == sam.id


def test_subfolder_in_private_folder_stays_private(admin, make_user):
    kim = make_user("kim")
    admin.upload(text="x", title="A", tags="Privatsache")
    pid = next(t["id"] for t in admin.get("/tags").json() if t["name"] == "Privatsache")
    r = admin.post("/tags", json={"name": "Unterlagen", "parent_id": pid})
    assert r.status_code == 201 and r.json()["owner_id"] == admin.id
    assert not {"Privatsache", "Unterlagen"} & {t["name"] for t in kim.get("/tags").json()}
    # Ganz oben angelegt (Admin) = gemeinsame Ablagestruktur, für alle sichtbar
    admin.post("/tags", json={"name": "Versicherungen"})
    assert "Versicherungen" in {t["name"] for t in kim.get("/tags").json()}


def test_rule_tags_in_the_documents_bestand(admin, make_user):
    kim = make_user("kim")
    assert admin.post("/rules", json={"pattern": "stadtwerke", "tag": "Energie"}).status_code == 201
    d = kim.upload(text="Rechnung", title="Strom").json()["id"]
    from app import processing
    with connect() as con:
        assert processing.apply_rules(con, d, "Rechnung der Stadtwerke") == ["Energie"]
    assert kim.id in _owner_of("Energie")
    assert {t["name"] for t in kim.get(f"/documents/{d}").json()["tags"]} == {"Energie"}


def test_migration_does_not_reveal_parent_hidden_before(admin, sam, make_user):
    """Gefunden bei der Probe (29.11.2026): Admin-Ordner „Haus“ über „Strom“, das sam angelegt hat und das auch kim
    (kein Partner) benutzt. Vorher sah kim „Haus“ nicht – danach auch nicht."""
    alex, kim = admin, make_user("kim")
    ds, dk = sam.upload(text="s", title="S").json()["id"], kim.upload(text="k", title="K").json()["id"]
    con = sqlite3.connect(DB_PATH, isolation_level=None)
    con.execute("PRAGMA foreign_keys=OFF")
    # Trigger, wie ihn eine Datenbank von damals hatte (ohne Bestands-Prüfung, die kam erst 15.12.2026)
    trig = ("CREATE TRIGGER document_tags_parents AFTER INSERT ON document_tags BEGIN "
            "INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) "
            "SELECT new.document_id, parent_id, 'parent' FROM tags WHERE id = new.tag_id AND parent_id IS NOT NULL; END")
    con.execute("DROP TRIGGER document_tags_parents")
    con.execute("DELETE FROM document_tags")
    con.execute("DROP TABLE tags")
    con.execute(OLD_TAGS)
    con.execute(trig)
    con.execute("DELETE FROM settings WHERE key=?", (tagmigrate.FLAG,))
    haus = con.execute("INSERT INTO tags(name, created_by) VALUES ('Haus', ?)", (alex.id,)).lastrowid
    strom = con.execute("INSERT INTO tags(name, created_by, parent_id) VALUES ('Strom', ?, ?)", (sam.id, haus)).lastrowid
    con.execute("INSERT INTO document_tags VALUES (?,?,'user'), (?,?,'user')", (ds, strom, dk, strom))
    con.close()
    with connect() as c:
        from app.db import add_parent_tags
        add_parent_tags(c)
    tagmigrate.migrate(DB_PATH)
    assert _names(kim) == {"Strom"} and _doc_tags(kim, dk) == {"Strom"}
    assert "Haus" in _names(alex) and _doc_tags(sam, ds) == {"Strom", "Haus"}
