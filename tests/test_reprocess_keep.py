"""„Neu erkennen“ mit „Meine Änderungen behalten“ und die Fundstelle der Frist (30.12.2026)."""
import pytest

from app import processing
from app.db import connect

TEXT = "Stadtwerke Musterstadt\nRechnungsdatum 14.05.2025\nBetrag 40,00 €\nZahlbar bis spätestens 28.05.2025 ohne Abzug"
AI = {"title": "Stromrechnung Mai", "sender": "Stadtwerke Musterstadt", "document_date": "2025-05-14", "amount": 40.0,
      "summary": "Abschlag", "due_date": "2025-05-28", "due_note": "Zahlungsziel", "tags": ["Strom", "Haus"]}


def _doc(admin, **extra):
    i = admin.upload(text=extra.get("text", TEXT), title="scan_0001").json()["id"]
    with connect() as con:
        processing.apply_llm(con, i, dict(AI))
        con.execute("UPDATE documents SET status='done', llm_status='done' WHERE id=?", (i,))
    return i


def _again(i):
    with connect() as con:
        processing.apply_llm(con, i, dict(AI))
        con.execute("UPDATE documents SET status='done', llm_status='done' WHERE id=?", (i,))


def _tags(admin, i):
    return sorted(t["name"] for t in admin.get(f"/documents/{i}").json()["tags"])


def test_keep_hand_keeps_fields_and_tags(admin):
    i = _doc(admin)
    d = admin.get(f"/documents/{i}").json()
    assert d["has_hand_edits"] is False
    d = admin.patch(f"/documents/{i}", json={"title": "Mein Titel", "due_date": "", "tags": ["Strom"]}).json()
    assert d["has_hand_edits"] is True
    assert admin.post(f"/documents/{i}/reprocess", params={"keep_hand": "true"}).status_code == 200
    with connect() as con:
        r = con.execute("SELECT status, llm_status FROM documents WHERE id=?", (i,)).fetchone()
        assert r["status"] in ("pending", "processing", "tagging") or r["llm_status"] != "done"
        assert {"title", "due_date", "tags"} <= processing.hand_fields(con, i)
    _again(i)
    d = admin.get(f"/documents/{i}").json()
    assert d["title"] == "Mein Titel" and d["due_date"] is None and d["summary"] == "Abschlag"
    assert _tags(admin, i) == ["Strom"]           # „Haus“ war von Hand entfernt und bleibt weg


def test_without_keep_everything_is_replaced(admin):
    i = _doc(admin)
    admin.patch(f"/documents/{i}", json={"title": "Mein Titel", "tags": ["Strom"]})
    admin.post(f"/documents/{i}/reprocess")
    _again(i)
    assert admin.get(f"/documents/{i}").json()["title"] == "Stromrechnung Mai"
    assert _tags(admin, i) == ["Haus", "Strom"]


def test_keep_hand_only_tags_untouched_when_nobody_changed_them(admin):
    i = _doc(admin)
    admin.patch(f"/documents/{i}", json={"title": "Mein Titel"})
    admin.post(f"/documents/{i}/reprocess", params={"keep_hand": "true"})
    with connect() as con:
        assert processing.hand_fields(con, i) == {"title"}


def test_due_source_in_detail_only(admin):
    i = _doc(admin)
    assert admin.get(f"/documents/{i}").json()["due_source"] == "Zahlbar bis spätestens 28.05.2025 ohne Abzug"
    assert all("due_source" not in d for d in admin.get("/documents").json())
    # von Hand auf einen Tag gesetzt, der nicht im Brief steht: keine Fundstelle
    assert admin.patch(f"/documents/{i}", json={"due_date": "2025-06-03"}).json()["due_source"] is None


@pytest.mark.parametrize("text,due,date,want", [
    ("Bitte zahlen Sie bis\n14. Dezember 2026.", "2026-12-14", "2026-12-01", "14. Dezember 2026."),
    ("Rechnung vom 01.12.2026\nZahlbar innerhalb von 14 Tagen.", "2026-12-15", "2026-12-01", "Zahlbar innerhalb von 14 Tagen."),
    ("Zahlbar innerhalb von\n14 Tagen ohne Abzug", "2026-12-15", "2026-12-01", "Zahlbar innerhalb von 14 Tagen ohne Abzug"),
    # Tabelle mit demselben Datum zuerst: die Zeile mit der Frist gewinnt
    ("Termin 14.12.2026\nFällig am 14.12.2026", "2026-12-14", "2026-12-01", "Fällig am 14.12.2026"),
    # Frist = Briefdatum: der Briefkopf ist keine Fundstelle
    ("Musterstadt, 01.12.2026\nGuten Tag", "2026-12-01", "2026-12-01", None),
    ("Nichts davon", "2026-12-14", "2026-12-01", None),
    ("", "2026-12-14", None, None),
    ("Zahlbar bis 14.12.2026", None, None, None),
])
def test_due_source(text, due, date, want):
    assert processing.due_source(text, due, date) == want


def test_due_source_clips_long_lines():
    long = "Lorem ipsum dolor " * 40 + "zahlbar bis 14.12.2026 auf unser Konto " + "sit amet " * 40
    s = processing.due_source(long, "2026-12-14", "2026-12-01")
    assert "14.12.2026" in s and "zahlbar bis" in s and len(s) <= 130 and s.startswith("…") and s.endswith("…")


def test_keep_hand_without_ai(admin):
    """Ohne KI (Absender aus dem eigenen Bestand): von Hand geleerter Absender und entfernte Tags kommen nicht zurück."""
    for n in range(2):
        j = admin.upload(text=f"Stadtwerke Musterstadt\nSchreiben {n}", title=f"Brief {n}").json()["id"]
        admin.patch(f"/documents/{j}", json={"sender": "Stadtwerke Musterstadt", "tags": ["Strom"]})
    i = admin.upload(text="Stadtwerke Musterstadt\nNoch ein Schreiben", title="scan_0002").json()["id"]
    with connect() as con:
        con.execute("UPDATE documents SET sender='Stadtwerke Musterstadt' WHERE id=?", (i,))
    admin.patch(f"/documents/{i}", json={"sender": "", "tags": ["Haus"]})
    admin.patch(f"/documents/{i}", json={"tags": []})
    admin.post(f"/documents/{i}/reprocess", params={"keep_hand": "true"})
    with connect() as con:
        processing.sender_title_without_ai(con, i)
        assert processing.tags_from_sender(con, i) == 0
    d = admin.get(f"/documents/{i}").json()
    assert not d["sender"] and d["tags"] == []
