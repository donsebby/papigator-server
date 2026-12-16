"""Ordnernamen-Leck über Personen in einer Teilen-Kette (gefunden und behoben 15.12.2026).

Kette:  alex (A, Admin)  --teilt mit-->  sam (B)  --teilt mit-->  kim (C)
- alex hat einen PRIVATEN Ordner "Kxq-Geheim" (owner alex) und die Person "Mia" darin (Mia.parent_id = Kxq-Geheim).
- sam sieht alex' Bestand und legt ebenfalls die Person "Mia" an -> derselbe Tag (persons: alex, sam).
- kim sieht sams Bestand, NICHT alex'. Sie kennt "Mia" (über sam), darf "Kxq-Geheim" aber nie sehen.
Der Ordnername kommt in keinem Titel/Text/Dateinamen vor, jeder Treffer ist also ein Leck.
"""
import csv
import io
import json
import zipfile

import pytest

from app import auth, folders  # noqa: E402
from app.db import connect  # noqa: E402

SECRET = "Kxq-Geheim"


def _zip(resp) -> zipfile.ZipFile:
    assert resp.status_code == 200, resp.text
    return zipfile.ZipFile(io.BytesIO(resp.content))


def _zip_text(z: zipfile.ZipFile) -> str:
    """Alle Namen plus Inhalt der Text-Dateien (CSV, JSON) – PDFs nur als Namen."""
    out = list(z.namelist())
    for n in z.namelist():
        if n.endswith((".csv", ".json", ".txt")):
            out.append(z.read(n).decode("utf-8", "replace"))
    return "\n".join(out)


@pytest.fixture
def chain(admin, make_user):
    alex = admin
    sam = make_user("sam")
    kim = make_user("kim")
    # privater Ordner in alex' Bestand (Admin-POST /tags ganz oben wäre gemeinsam -> per Upload im eigenen Bestand)
    alex.upload(text="Unterlagen", title="Ablage A", tags=SECRET)
    folder = next(t for t in alex.get("/tags").json() if t["name"] == SECRET)
    assert folder["owner_id"] == alex.id
    mia = alex.post("/persons", json={"name": "Mia"}).json()
    r = alex.patch(f"/tags/{mia['id']}", json={"name": "Mia", "parent_id": folder["id"]})
    assert r.status_code == 200 and r.json()["parent_id"] == folder["id"], r.text
    # A -> B
    assert alex.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code in (200, 204)
    d1 = sam.upload(text="Zeugnis von Mia, Klasse 3", title="Zeugnis", tags="Schule").json()["id"]
    d2 = sam.upload(text="Elternbrief für Mia", title="Elternbrief", tags="Schule").json()["id"]
    p = sam.post("/persons", json={"name": "Mia"}).json()
    assert p["id"] == mia["id"] and p["tagged"] == 2, p
    # B -> C (mit Schreibrecht, damit kim auch zusammenführen darf)
    assert sam.put("/shares", json={"user_id": kim.id, "can_edit": True}).status_code in (200, 204)
    kd = kim.upload(text="Kims eigenes Blatt", title="Kim Blatt").json()["id"]
    return dict(alex=alex, sam=sam, kim=kim, folder=folder["id"], mia=mia["id"], d1=d1, d2=d2, kd=kd)


# ---------- Kontrollen ----------

def test_control_hidden_and_tag_list(chain):
    kim = chain["kim"]
    with connect() as con:
        hidden = folders.hidden_tag_ids(con, auth.visible_owner_ids(con, auth.User(kim.id, "", "", False, False), "all"))
    assert chain["folder"] in hidden and chain["mia"] not in hidden
    tags = {t["name"]: t for t in kim.get("/tags", params={"scope": "all"}).json()}
    assert SECRET not in tags and tags["Mia"]["parent_id"] is None
    assert "Mia" in {p["name"] for p in kim.get("/persons").json()}


def test_control_document_detail_and_list(chain):
    kim = chain["kim"]
    r = kim.get(f"/documents/{chain['d1']}")
    assert r.status_code == 200
    assert {t["name"] for t in r.json()["tags"]} == {"Mia", "Schule"}
    assert SECRET not in kim.get("/documents", params={"scope": "all"}).text
    # Der fremde Oberordner hängt gar nicht erst an sams Dokument (früher die Quelle des Lecks)
    with connect() as con:
        assert con.execute("SELECT 1 FROM document_tags WHERE document_id=? AND tag_id=?",
                           (chain["d1"], chain["folder"])).fetchone() is None


# ---------- früher Lecks ----------
# Jeder Test prüft genau eine Ausgabe, damit ein erster Fehlschlag keine weiteren verdeckt.

def test_leak_merge_response(chain):
    """POST /documents/merge (main.py merge) kopiert alle Tags mit source='user' – auch den versteckten Oberordner."""
    r = chain["kim"].post("/documents/merge", json={"document_ids": [chain["d1"], chain["d2"]], "title": "Schule gesamt"})
    assert r.status_code == 201, r.text
    assert SECRET not in {t["name"] for t in r.json()["tags"]}


def test_leak_merge_then_list(chain):
    kim = chain["kim"]
    assert kim.post("/documents/merge", json={"document_ids": [chain["d1"], chain["d2"]]}).status_code == 201
    r = kim.get("/documents", params={"scope": "all"})
    assert r.status_code == 200
    assert SECRET not in r.text


def test_leak_merge_by_owner_then_third_party_reads(chain):
    """Auch wenn sam (der den Ordner sehen darf) zusammenführt, sieht kim danach den Namen."""
    sam, kim = chain["sam"], chain["kim"]
    r = sam.post("/documents/merge", json={"document_ids": [chain["d1"], chain["d2"]]})
    assert r.status_code == 201
    assert SECRET not in {t["name"] for t in kim.get(f"/documents/{r.json()['id']}").json()["tags"]}


def _kim_doc_with_person(chain):
    kim = chain["kim"]
    r = kim.post(f"/documents/{chain['kd']}/person", json={"tag_id": chain["mia"]})
    assert r.status_code == 200, r.text
    assert SECRET not in {t["name"] for t in r.json()["tags"]}       # Detail filtert (source=parent)
    return kim


def test_leak_export_zip_folder_paths(chain):
    """kim hängt die (ihr bekannte) Person an ihr EIGENES Dokument -> Trigger hängt den fremden Oberordner an.
    /export.zip?layout=folders (scope=mine, jeder Nutzer) -> Pfad über folders.export_path/path_of."""
    z = _zip(_kim_doc_with_person(chain).get("/export.zip", params={"layout": "folders"}))
    assert not any(SECRET in n for n in z.namelist()), z.namelist()


def test_leak_export_zip_metadata(chain):
    z = _zip(_kim_doc_with_person(chain).get("/export.zip"))
    meta = json.loads(z.read("metadata.json"))
    assert all(SECRET not in m["tags"] for m in meta), meta


def test_leak_export_package(chain):
    """/export/package.zip (Steuer-/Unterlagen-Paket) listet alle Tag-Namen in CSV/Index (extras.build_package)."""
    z = _zip(chain["kim"].get("/export/package.zip", params={"scope": "all", "tags": "Schule"}))
    assert SECRET not in _zip_text(z)


def test_leak_export_tag_zip_other_tags(chain):
    """/export/tag.zip?tag=Schule: Unterordner aus den „übrigen Tags“ (extras.build_tag_export, others)."""
    z = _zip(chain["kim"].get("/export/tag.zip", params={"tag": "Schule", "scope": "all"}))
    assert SECRET not in _zip_text(z), z.namelist()


def test_leak_tag_filter_list(chain):
    """?tag=<geratener Name> findet Dokumente über den versteckten Oberordner (_doc_filter) – Existenz-Orakel."""
    r = chain["kim"].get("/documents", params={"scope": "all", "tag": SECRET})
    assert r.status_code == 200
    assert r.json() == [], [d["id"] for d in r.json()]


def test_leak_tag_filter_saved_view_count(chain):
    r = chain["kim"].post("/views", json={"name": "x", "params": {"tag": SECRET, "scope": "all"}})
    assert r.status_code == 201, r.text
    assert r.json()["count"] == 0


def test_leak_package_tag_filter(chain):
    """Gleiches Orakel im Paket: tags=<geheimer Name> liefert ein ZIP statt 404."""
    r = chain["kim"].get("/export/package.zip", params={"scope": "all", "tags": SECRET})
    assert r.status_code == 404, r.status_code


def test_leak_cleanup_label(chain):
    """Aufbewahrungsfrist am versteckten Ordner (alex: 5 Jahre) schlägt die sichtbare an „Mia“ (2 Jahre):
    kims Aufräum-Gruppe heißt wie der versteckte Ordner (cleanup._ancestors/_rule_for_tag auf dem ganzen Baum).
    Nach einem Fix bleibt das Dokument über die sichtbare Mia-Frist in der Liste."""
    alex, kim = chain["alex"], chain["kim"]
    assert alex.put("/cleanup/rules", json={"tag": SECRET, "years": 5}).status_code == 200
    assert alex.put("/cleanup/rules", json={"tag": "Mia", "years": 2}).status_code == 200
    _kim_doc_with_person(chain)
    assert kim.patch(f"/documents/{chain['kd']}", json={"document_date": "2015-06-01"}).status_code == 200
    out = kim.get("/cleanup").json()
    assert out["count"] >= 1, out
    assert SECRET not in json.dumps(out), [g["label"] for g in out["groups"]]


def _resave_all_names(api, doc_id, extra=()):
    """Wie Web-Detail (app.js renderMetaTags(d.tags.map(name)) -> saveTags) und iOS (DocumentFields names):
    die ganze angezeigte Namensliste zurückschicken, inkl. automatisch gesetzter Oberordner."""
    names = [t["name"] for t in api.get(f"/documents/{doc_id}").json()["tags"]]
    r = api.patch(f"/documents/{doc_id}", json={"tags": names + list(extra)})
    assert r.status_code == 200, r.text
    return names


def test_leak_resave_parent_names_detail(chain):
    """sam sieht den Oberordner (er sieht alex' Bestand) und speichert die Tags neu -> tagstore.resolve legt den
    Namen als NEUEN Tag in sams Bestand an (source=user) -> kim sieht ihn am Dokument. Ganz ohne Zusammenführen."""
    sam, kim = chain["sam"], chain["kim"]
    _resave_all_names(sam, chain["d1"], ["Neu"])   # früher kam der Oberordner hier mit zurück
    assert SECRET not in {t["name"] for t in kim.get(f"/documents/{chain['d1']}").json()["tags"]}


def test_leak_resave_parent_names_tag_list(chain):
    sam, kim = chain["sam"], chain["kim"]
    _resave_all_names(sam, chain["d1"], ["Neu"])
    assert SECRET not in {t["name"] for t in kim.get("/tags", params={"scope": "all"}).json()}


def test_leak_history_after_merge_and_resave(chain):
    """Verlauf speichert Tag-Namen als Text (history.tag_names ohne source='parent'); nach Merge (source=user)
    und einem Speichern steht der Name dauerhaft im Verlauf, den kim lesen darf."""
    sam, kim = chain["sam"], chain["kim"]
    new = sam.post("/documents/merge", json={"document_ids": [chain["d1"], chain["d2"]]}).json()["id"]
    _resave_all_names(sam, new, ["Neu"])
    r = kim.get(f"/documents/{new}/history")
    assert r.status_code == 200
    assert SECRET not in r.text, r.json()


def test_leak_admin_tag_merge_person_into_private_folder(chain):
    """POST /tags/merge: Quelle ist eine Person (sams „Ben“) -> Ziel wird body.target_id unverändert, auch ein
    privater Ordner des Admins. Sams Dokumente tragen danach alex' privaten Ordner mit source='rule'."""
    alex, sam, kim = chain["alex"], chain["sam"], chain["kim"]
    d = sam.upload(text="Ben hat Geburtstag", title="Einladung").json()["id"]
    ben = sam.post("/persons", json={"name": "Ben"}).json()
    assert sam.put("/shares", json={"user_id": alex.id, "can_edit": True}).status_code in (200, 204)
    target = next(t for t in alex.get("/tags").json() if t["name"] == SECRET)
    r = alex.post("/tags/merge", json={"source_ids": [ben["id"]], "target_id": target["id"]})
    assert r.status_code == 400, r.text      # Person nicht in einen privaten Ordner eines anderen Bestands
    assert SECRET not in {t["name"] for t in kim.get(f"/documents/{d}").json()["tags"]}


def test_admin_rule_from_private_folder_does_not_copy_folder(chain, make_user):
    """Admin-Regeln gelten serverweit (jeder Admin sieht sie, sie taggen jeden Bestand). Liegt ihr Tag in einem privaten
    Ordner, kommt beim Kopieren in einen fremden Bestand nur der Tag mit, nicht der Ordner."""
    alex = chain["alex"]
    assert alex.post("/rules", json={"pattern": "Zahnspange", "tag": "Kxq-Privatregel"}).status_code == 201
    tag = next(t for t in alex.get("/tags").json() if t["name"] == "Kxq-Privatregel")
    assert alex.patch(f"/tags/{tag['id']}", json={"name": "Kxq-Privatregel", "parent_id": chain["folder"]}).status_code == 200
    bob = make_user("bob", is_admin=True)
    assert "Zahnspange" in {r["pattern"] for r in bob.get("/rules").json()}
    d = bob.upload(text="Rechnung Zahnspange", title="KFO").json()["id"]
    from app import processing
    with connect() as con:
        processing.apply_rules(con, d, "Rechnung Zahnspange")
    names = {t["name"] for t in bob.get(f"/documents/{d}").json()["tags"]}
    assert "Kxq-Privatregel" in names and SECRET not in names, names
    assert SECRET not in {t["name"] for t in bob.get("/tags", params={"scope": "all"}).json()}


def test_old_history_scrubbed_once(chain):
    """Einträge von vor dem Fix: die einmalige Bereinigung entfernt den fremden Namen – auch nach Umbenennen/Löschen."""
    from app import db
    d = chain["d1"]
    with connect() as con:
        con.execute("INSERT INTO document_history(document_id, user_id, field, old, new, actor) VALUES (?,?,?,?,?,?)",
                    (d, chain["sam"].id, "tags", "Mia, Schule", f"Mia, {SECRET}, Schule", "user"))
        con.execute("INSERT INTO document_history(document_id, user_id, field, old, new, actor) VALUES (?,?,?,?,?,?)",
                    (d, chain["sam"].id, "tags", "Mia, Schule", f"{SECRET}, Mia, Schule", "user"))
        con.execute("DELETE FROM settings WHERE key='history_tags_scrub_v1'")
    db.init_db()
    assert chain["alex"].delete(f"/tags/{chain['folder']}").status_code == 204
    for who in ("kim", "sam", "alex"):
        assert SECRET not in chain[who].get(f"/documents/{d}/history").text
    with connect() as con:
        rows = con.execute("SELECT old, new FROM document_history WHERE document_id=? AND field='tags'", (d,)).fetchall()
    assert all(SECRET not in (r["old"] or "") + (r["new"] or "") and r["old"] != r["new"] for r in rows), \
        [tuple(r) for r in rows]      # Einträge, die danach nichts mehr ändern, sind weg


# ---------- Neben-Befunde (gleiche Wurzel) ----------

def test_side_orphaned_person_name(chain):
    """Früher uneinheitlich: sam nimmt seine Personen-Markierung weg, die Tags bleiben an seinen Dokumenten. Eine danach
    neu hinzukommende Leserin (lea) bekommt „Mia“ (alex' Person) im Dokument-Detail, /tags verbirgt ihn
    (serialize filtert nur source='parent')."""
    from conftest import PASSWORD, login
    sam = chain["sam"]
    assert chain["alex"].post("/users", json={"username": "lea", "password": PASSWORD}).status_code == 201
    lea = login(chain["alex"].client, "lea")
    assert sam.delete(f"/persons/{chain['mia']}").status_code == 204
    assert sam.put("/shares", json={"user_id": lea.id, "can_edit": False}).status_code in (200, 204)
    with connect() as con:
        hidden = folders.hidden_tag_ids(con, auth.visible_owner_ids(con, auth.User(lea.id, "", "", False, False), "all"))
    assert chain["mia"] in hidden
    assert "Mia" not in {t["name"] for t in lea.get("/tags", params={"scope": "all"}).json()}   # Liste: verborgen
    assert "Mia" not in {t["name"] for t in lea.get(f"/documents/{chain['d1']}").json()["tags"]}  # Detail: sichtbar


def test_side_resave_drops_cross_pot_person(chain):
    """Früher: Wiederspeichern der Tags eines Dokuments von sam ersetzte die Person „Mia“ (alex' Tag) durch einen
    neuen, normalen Tag „Mia“ in sams Bestand – die Person ging am Dokument verloren (jetzt main.replace_tags)."""
    sam = chain["sam"]
    assert sam.patch(f"/documents/{chain['d1']}", json={"tags": ["Mia", "Schule"]}).status_code == 200
    mia = next(t for t in sam.get(f"/documents/{chain['d1']}").json()["tags"] if t["name"] == "Mia")
    assert mia["id"] == chain["mia"] and mia["kind"] == "person", mia


# ---------- Altbestand: schon durchgesickerte Tags (z. B. aus einem früheren Zusammenführen, source='user') ----------

@pytest.fixture
def leaked(chain):
    """Wie nach einem Zusammenführen vor dem 15.12.2026: der fremde Ordner hängt als selbst gesetzter Tag an sams Dokument."""
    with connect() as con:
        con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?, ?, 'user')",
                    (chain["d1"], chain["folder"]))
    return chain


def test_old_leak_hidden_everywhere(leaked):
    kim = leaked["kim"]
    assert SECRET not in {t["name"] for t in kim.get(f"/documents/{leaked['d1']}").json()["tags"]}
    assert SECRET not in kim.get("/documents", params={"scope": "all"}).text
    assert kim.get("/documents", params={"scope": "all", "tag": SECRET}).json() == []
    assert kim.get("/export/package.zip", params={"scope": "all", "tags": SECRET}).status_code == 404
    assert SECRET not in _zip_text(_zip(kim.get("/export/package.zip", params={"scope": "all", "tags": "Schule"})))
    assert SECRET not in _zip_text(_zip(kim.get("/export/tag.zip", params={"tag": "Schule", "scope": "all"})))


def test_old_leak_survives_resave_by_reader_who_cannot_see_it(leaked):
    """kim (darf bearbeiten, sieht den Ordner nicht) speichert die Tags – der Tag bleibt, sam sieht ihn weiter."""
    kim, sam = leaked["kim"], leaked["sam"]
    _resave_all_names(kim, leaked["d1"], ["Neu"])
    with connect() as con:
        assert con.execute("SELECT 1 FROM document_tags WHERE document_id=? AND tag_id=?",
                           (leaked["d1"], leaked["folder"])).fetchone()
    assert SECRET in {t["name"] for t in sam.get(f"/documents/{leaked['d1']}").json()["tags"]}
    assert {"Neu", "Mia", "Schule"} <= {t["name"] for t in kim.get(f"/documents/{leaked['d1']}").json()["tags"]}


def test_resave_keeps_person_and_drops_removed(chain):
    sam = chain["sam"]
    assert sam.patch(f"/documents/{chain['d1']}", json={"tags": ["Mia"]}).status_code == 200
    tags = {t["name"]: t for t in sam.get(f"/documents/{chain['d1']}").json()["tags"]}
    assert set(tags) == {"Mia"} and tags["Mia"]["id"] == chain["mia"]


def test_own_parent_folder_still_tagged(chain):
    """Im eigenen Bestand hängt der Oberordner weiter automatisch mit (alex' Dokument mit Mia bekommt „Kxq-Geheim“)."""
    alex = chain["alex"]
    d = alex.upload(text="Mia beim Arzt", title="Arzt").json()["id"]
    assert alex.post(f"/documents/{d}/person", json={"tag_id": chain["mia"]}).status_code == 200
    tags = {t["name"]: t["source"] for t in alex.get(f"/documents/{d}").json()["tags"]}
    assert tags.get(SECRET) == "parent", tags


def test_migration_removes_cross_pot_parents(chain):
    """Alte Datenbank: Trigger ohne Bestands-Prüfung, fremder Oberordner an sams Dokument -> init_db räumt auf."""
    from app import db
    with connect() as con:
        con.execute("DROP TRIGGER document_tags_parents")
        con.execute("CREATE TRIGGER document_tags_parents AFTER INSERT ON document_tags BEGIN "
                    "INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) "
                    "SELECT new.document_id, parent_id, 'parent' FROM tags WHERE id = new.tag_id AND parent_id IS NOT NULL; END")
        con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?, ?, 'parent')",
                    (chain["d2"], chain["folder"]))
        con.execute("DELETE FROM settings WHERE key='parents_same_pot_v1'")
    db.init_db()
    with connect() as con:
        assert "owner_id" in con.execute("SELECT sql FROM sqlite_master WHERE name='document_tags_parents'").fetchone()[0]
        assert con.execute("SELECT 1 FROM document_tags WHERE document_id=? AND tag_id=?",
                           (chain["d2"], chain["folder"])).fetchone() is None


@pytest.fixture
def leaked_own(chain):
    """Altbestand an kims EIGENEM Dokument (für /export.zip, das nur den eigenen Bestand nimmt)."""
    with connect() as con:
        con.execute("INSERT INTO document_tags(document_id, tag_id, source) VALUES (?, ?, 'user')",
                    (chain["kd"], chain["folder"]))
    return chain


@pytest.mark.parametrize("layout", ["flat", "folders"])
def test_old_leak_not_in_full_export(leaked_own, layout):
    z = _zip(leaked_own["kim"].get("/export.zip", params={"layout": layout}))
    assert SECRET not in _zip_text(z)


def test_old_leak_not_in_search_views_tags(leaked):
    kim = leaked["kim"]
    assert kim.get("/documents", params={"scope": "all", "q": "Kxq"}).json() == []
    assert kim.post("/views", json={"name": "y", "params": {"q": "Kxq", "scope": "all"}}).json()["count"] == 0
    assert SECRET not in kim.get("/tags", params={"scope": "all"}).text
    assert SECRET not in kim.get("/persons").text
    # sam sieht den Ordner und findet ihn weiter
    assert leaked["d1"] in {d["id"] for d in leaked["sam"].get("/documents", params={"scope": "all", "q": "Kxq"}).json()}


def test_old_leak_not_in_cleanup(leaked_own):
    alex, kim = leaked_own["alex"], leaked_own["kim"]
    assert alex.put("/cleanup/rules", json={"tag": SECRET, "years": 1}).status_code == 200
    assert kim.patch(f"/documents/{leaked_own['kd']}", json={"document_date": "2010-06-01"}).status_code == 200
    assert SECRET not in json.dumps(kim.get("/cleanup").json())
    assert SECRET not in json.dumps(kim.get("/cleanup/rules").json())


def test_history_never_records_hidden_names(leaked):
    """kim speichert neu (der versteckte Tag bleibt dran) und sam ändert danach die Tags – kims Verlauf bleibt sauber."""
    kim, sam = leaked["kim"], leaked["sam"]
    _resave_all_names(kim, leaked["d1"], ["Neu"])
    _resave_all_names(sam, leaked["d1"], ["Noch"])
    assert SECRET not in kim.get(f"/documents/{leaked['d1']}/history").text


def test_history_old_entries_filtered(chain):
    """Verlaufseinträge von vor dem Fix (Name als Text gespeichert) werden beim Lesen gefiltert."""
    from app import history
    with connect() as con:
        history.add(con, chain["d1"], chain["sam"].id, "tags", "Mia, Schule", f"Mia, {SECRET}, Schule")
    kim_hist = chain["kim"].get(f"/documents/{chain['d1']}/history").json()
    assert SECRET not in json.dumps(kim_hist)
    assert SECRET in chain["sam"].get(f"/documents/{chain['d1']}/history").text


def test_shared_parent_folder_still_crosses_pots(admin, make_user):
    """Gemeinsamer Oberordner (owner NULL) hängt weiter an Dokumenten aller Bestände."""
    sam = make_user("sam")
    top = admin.post("/tags", json={"name": "Familie-gemeinsam"}).json()
    mia = admin.post("/persons", json={"name": "Mia"}).json()
    assert admin.patch(f"/tags/{mia['id']}", json={"name": "Mia", "parent_id": top["id"]}).status_code == 200
    assert admin.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code in (200, 204)
    d = sam.upload(text="Zeugnis von Mia", title="Zeugnis").json()["id"]
    assert sam.post("/persons", json={"name": "Mia"}).status_code in (200, 201)
    tags = {t["name"]: t["source"] for t in sam.get(f"/documents/{d}").json()["tags"]}
    assert tags.get("Familie-gemeinsam") == "parent", tags
