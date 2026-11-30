"""„Zum Prüfen“ zählt nur, was ich reparieren kann (29.11.2026): eigene Dokumente und Partner-Dokumente mit Schreibrecht,
nie Partner-Dokumente, die ich nur lesen darf – in Zahl, Liste und Wochenmail."""
import datetime as dt

from app import auth, digest
from app.db import connect


def _review(api, scope="all"):
    n = api.get("/documents/review_count", params={"scope": scope}).json()["count"]
    ids = {d["id"] for d in api.get("/documents", params={"review": "true", "scope": scope}).json()}
    return n, ids


def _digest_review(api):
    with connect() as con:
        user = auth.User.from_row(con.execute("SELECT * FROM users WHERE id=?", (api.id,)).fetchone())
        return digest.build(con, user, dt.datetime.now(dt.timezone.utc))["review"]


def test_read_only_partner_documents_are_not_counted(admin, sam, make_user):
    kim = make_user("kim")
    mine = sam.upload("Sam ohne Tags", "Sam").json()["id"]
    ro = admin.upload("Alex ohne Tags", "Alex").json()["id"]       # Alex → Sam nur lesen
    rw = kim.upload("Kim ohne Tags", "Kim").json()["id"]           # Kim → Sam mit Schreibrecht
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    kim.put("/shares", json={"user_id": sam.id, "can_edit": True})

    assert _review(sam, "all") == (2, {mine, rw})
    assert _review(sam, "mine") == (1, {mine})
    assert _review(sam, "partner") == (1, {rw})
    # Das Dokument bleibt sichtbar – nur nicht unter „Zum Prüfen“
    assert ro in {d["id"] for d in sam.get("/documents", params={"scope": "all"}).json()}

    # Schreibrecht bekommen: zählt dann mit
    admin.put("/shares", json={"user_id": sam.id, "can_edit": True})
    assert _review(sam, "all") == (3, {mine, ro, rw})


def test_digest_never_counts_read_only(admin, sam):
    admin.upload("Alex ohne Tags", "Alex")
    admin.put("/shares", json={"user_id": sam.id, "can_edit": False})
    sam.patch("/auth/me", json={"show_partner_in_overview": True})
    assert _digest_review(sam) == 0
    admin.put("/shares", json={"user_id": sam.id, "can_edit": True})
    assert _digest_review(sam) == 1
