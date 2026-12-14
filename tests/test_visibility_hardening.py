"""Rechte zwischen Familienmitgliedern – Funde der Sicherheits-Durchsicht vom 14.12.2026."""
import io

from conftest import make_pdf


def test_history_hides_people_i_do_not_know(make_user):
    """Anna teilt lesend mit Ben und schreibend mit Carl; Ben kennt Carl nicht – im Verlauf steht Carl nicht namentlich."""
    anna, ben, carl = make_user("anna"), make_user("ben"), make_user("carl")
    anna.put("/shares", json={"user_id": ben.user["id"], "can_edit": False})
    anna.put("/shares", json={"user_id": carl.user["id"], "can_edit": True})
    d = anna.upload("x", "Brief").json()
    carl.patch(f"/documents/{d['id']}", json={"title": "Geändert", "due_date": "2027-01-01", "due_assignee": carl.user["id"]})
    h = ben.get(f"/documents/{d['id']}/history").json()
    assert h and not any("carl" in str(e.get(k) or "").lower() for e in h for k in ("who", "old", "new"))
    assert any("carl" in str(e.get("who") or "").lower() for e in anna.get(f"/documents/{d['id']}/history").json())


def test_read_only_partner_cannot_create_tags_in_foreign_pot(make_user):
    anna, ben = make_user("anna"), make_user("ben")
    anna.put("/shares", json={"user_id": ben.user["id"], "can_edit": False})
    t = anna.post("/tags", json={"name": "Haus"}).json()
    assert ben.post("/tags", json={"name": "Ben war hier", "parent_id": t["id"]}).status_code == 403
    anna.put("/shares", json={"user_id": ben.user["id"], "can_edit": True})
    assert ben.post("/tags", json={"name": "Ben darf", "parent_id": t["id"]}).status_code == 201


def test_read_only_partner_cannot_restore_trash_by_reupload(make_user):
    """Ben (nur lesend) lädt Annas Dokument aus dem Papierkorb erneut hoch: Annas bleibt im Papierkorb, Ben bekommt
    ein eigenes."""
    anna, ben = make_user("anna"), make_user("ben")
    anna.put("/shares", json={"user_id": ben.user["id"], "can_edit": False})
    pdf = make_pdf("papierkorb-test")
    d = anna.upload("x", "X", content=pdf).json()
    assert anna.delete(f"/documents/{d['id']}").status_code == 204
    r = ben.upload(content=pdf, title="X")
    assert r.status_code in (200, 201) and r.json()["id"] != d["id"]
    assert anna.get(f"/documents/{d['id']}").json()["deleted_at"]
    # wer schreiben darf, holt es wie bisher zurück
    assert anna.upload(content=pdf, title="X").json()["id"] == d["id"]


def test_person_photo_only_with_write_access_to_its_pot(make_user):
    import PIL.Image
    anna, ben = make_user("anna"), make_user("ben")
    anna.put("/shares", json={"user_id": ben.user["id"], "can_edit": False})
    p = anna.post("/persons", json={"name": "Mia"}).json()
    buf = io.BytesIO()
    PIL.Image.new("RGB", (10, 10), "red").save(buf, "PNG")
    assert anna.put(f"/persons/{p['id']}/avatar", files={"file": ("a.png", buf.getvalue(), "image/png")}).status_code == 200
    assert ben.post("/persons", json={"name": "Mia"}).json()["id"] == p["id"]      # Ben führt sie mit
    assert ben.delete(f"/persons/{p['id']}/avatar").status_code == 403
    assert anna.get(f"/persons/{p['id']}/avatar").status_code == 200


def test_admin_cannot_delete_person_rule_of_invisible_pot(admin, make_user):
    from app.db import connect
    sam = make_user("sam")
    sam.post("/persons", json={"name": "Lotta"})
    with connect() as con:
        rid = con.execute("SELECT id FROM rules WHERE pattern='Lotta'").fetchone()[0]
    assert admin.delete(f"/rules/{rid}").status_code == 404
    with connect() as con:
        assert con.execute("SELECT COUNT(*) FROM rules WHERE pattern='Lotta'").fetchone()[0] == 1
