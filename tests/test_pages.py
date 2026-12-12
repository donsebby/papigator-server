"""Seiten bearbeiten (08.12.2026): drehen, löschen, umsortieren, teilen; leere Seiten beim Eingang entfernen."""
import io

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from app import processing, worker
from app.db import connect, set_setting
from conftest import make_pdf


def pdf_pages(*markers: str) -> bytes:
    w = PdfWriter()
    for m in markers:
        w.add_page(PdfReader(io.BytesIO(make_pdf(m))).pages[0])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def no_poppler(monkeypatch):
    """pdftoppm gibt es nur im Image/auf dem Server – hier Vorschaubild und Seitenbild ersetzen."""
    monkeypatch.setattr(processing, "make_thumbnail", lambda pdf, thumb: thumb.write_bytes(b"jpg"))
    monkeypatch.setattr(processing, "render_page", lambda pdf, page, width=300: b"page%d" % page)


def ready(api, *markers, title="Stapel"):
    doc = api.upload(content=pdf_pages(*markers), title=title, text="Text vom Gerät").json()
    with connect() as con:
        con.execute("UPDATE documents SET status='done', page_count=? WHERE id=?", (len(markers), doc["id"]))
    return doc


def reader(doc_id):
    return PdfReader(str(processing.doc_path(doc_id)))


def marker(page) -> str:
    """Die Test-PDFs haben keine Schrift-Ressource (kein extrahierbarer Text) – den Inhalt direkt lesen."""
    return page.get_contents().get_data().decode("latin-1")


def test_rotate_delete_reorder_in_place(admin):
    doc = ready(admin, "Seite-A", "Seite-B", "Seite-C")
    with connect() as con:
        sha = con.execute("SELECT sha256 FROM documents WHERE id=?", (doc["id"],)).fetchone()[0]
    r = admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 3, "rotate": 90}, {"page": 1}]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] == doc["id"] and d["page_count"] == 2 and d["updated_at"] >= doc["updated_at"]
    pdf = reader(doc["id"])
    assert len(pdf.pages) == 2 and pdf.pages[0].rotation == 90
    assert "Seite-C" in marker(pdf.pages[0]) and "Seite-A" in marker(pdf.pages[1])
    with connect() as con:
        row = con.execute("SELECT text, sha256 FROM documents WHERE id=?", (doc["id"],)).fetchone()
    assert row["text"] is None               # PDF ohne Textebene: Text wird neu gelesen (gelöschte Seite fällt raus)
    assert row["sha256"] == sha            # die Original-Datei bleibt als Doppel erkennbar
    fields = [e["field"] for e in admin.get(f"/documents/{doc['id']}/history").json()]
    assert "pages" in fields and "pages_edited" in fields


def test_unchanged_does_nothing(admin):
    doc = ready(admin, "Eins", "Zwei")
    r = admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 1}, {"page": 2}]})
    assert r.status_code == 200
    assert [e["field"] for e in admin.get(f"/documents/{doc['id']}/history").json()].count("pages") == 0


def test_split_creates_new_documents_and_trashes_original(admin):
    doc = ready(admin, "Brief-1", "Brief-1b", "Brief-2", title="Post")
    r = admin.post(f"/documents/{doc['id']}/pages",
                   json={"pages": [{"page": 1}, {"page": 2}, {"page": 3, "split": True, "rotate": 180}]})
    assert r.status_code == 200, r.text
    parts = r.json()["documents"]
    assert [p["title"] for p in parts] == ["Post (1/2)", "Post (2/2)"]
    assert [len(reader(p["id"]).pages) for p in parts] == [2, 1]
    assert reader(parts[1]["id"]).pages[0].rotation == 180
    assert all(p["status"] == "pending" for p in parts)            # werden frisch erkannt
    assert admin.get(f"/documents/{doc['id']}").json()["deleted_at"] is not None
    assert admin.post(f"/documents/{doc['id']}/restore").status_code == 200   # zurückholbar


def test_rights_and_validation(admin, sam):
    doc = ready(admin, "X1", "X2")
    url = f"/documents/{doc['id']}/pages"
    assert sam.post(url, json={"pages": [{"page": 1}]}).status_code == 404
    assert sam.get(f"/documents/{doc['id']}/pages/1").status_code == 404
    assert admin.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code == 200
    assert sam.get(f"/documents/{doc['id']}/pages/1").status_code == 200
    assert sam.post(url, json={"pages": [{"page": 1}]}).status_code == 403
    for bad in ([], [{"page": 0}], [{"page": 3}], [{"page": 1}, {"page": 1}], [{"page": 1, "rotate": 45}]):
        assert admin.post(url, json={"pages": bad}).status_code == 400, bad
    assert admin.get(f"/documents/{doc['id']}/pages/3").status_code == 404
    assert admin.get(f"/documents/{doc['id']}/pages/2").content == b"page2"
    with connect() as con:
        con.execute("UPDATE documents SET status='processing' WHERE id=?", (doc["id"],))
    assert admin.post(url, json={"pages": [{"page": 1}]}).status_code == 409
    with connect() as con:
        con.execute("UPDATE documents SET status='done', deleted_at=datetime('now') WHERE id=?", (doc["id"],))
    assert admin.post(url, json={"pages": [{"page": 1}]}).status_code == 400


# ---------- leere Seiten ----------

def a4(dpi=processing.BLANK_DPI):
    return Image.new("L", (int(8.27 * dpi), int(11.69 * dpi)), 255)


def test_ink_ratio_blank_vs_short_line():
    page = a4()
    d = ImageDraw.Draw(page)
    for x, y in ((120, 200), (300, 400), (50, 50)):           # Staubkörner
        d.point((x, y), fill=0)
    d.rectangle((0, 0, page.width, 8), fill=0)                 # Scannerkante – liegt im Rand
    assert processing.ink_ratio(page) < processing.BLANK_INK
    line = a4()
    ImageDraw.Draw(line).text((150, 500), "Seite 2 von 2", fill=0)
    assert processing.ink_ratio(line) > processing.BLANK_INK


def test_remove_blank_pages_rewrites_and_records(admin, monkeypatch):
    doc = ready(admin, "Vorne", "Rueckseite", "Hinten")
    monkeypatch.setattr(processing, "blank_pages", lambda pdf: [1])
    assert worker.remove_blank_pages(doc["id"], processing.doc_path(doc["id"])) == 1
    assert len(reader(doc["id"]).pages) == 2
    h = admin.get(f"/documents/{doc['id']}/history").json()
    assert any(e["field"] == "blank_removed" and e["new"] == "1" for e in h)


def _run_ocr_one(monkeypatch, doc_id):
    called = []
    monkeypatch.setattr(worker, "remove_blank_pages", lambda i, pdf: called.append(i) or 0)
    monkeypatch.setattr(processing, "run_ocr", lambda pdf: "")
    worker.ocr_one(doc_id)
    return called


def test_blank_removal_only_when_on_and_first_time(admin, monkeypatch):
    doc = admin.upload(content=pdf_pages("A", "B"), title="Scan").json()
    assert _run_ocr_one(monkeypatch, doc["id"]) == []                      # Einstellung aus
    with connect() as con:
        set_setting(con, "blank_pages", "1")
        con.execute("UPDATE documents SET page_count=0, text=NULL WHERE id=?", (doc["id"],))
    assert _run_ocr_one(monkeypatch, doc["id"]) == [doc["id"]]             # neu und an
    assert _run_ocr_one(monkeypatch, doc["id"]) == []                      # zweiter Durchlauf (Neu erkennen)
    with_text = admin.upload(content=pdf_pages("C", "D"), title="App", text="Text vom Gerät").json()
    assert _run_ocr_one(monkeypatch, with_text["id"]) == []                # Text vom Gerät: nie


def test_blank_pages_setting(admin):
    assert admin.get("/settings").json()["blank_pages"] is False
    assert admin.patch("/settings", json={"blank_pages": True}).json()["blank_pages"] is True


# ---------- Sicherheitsnetz: Original aufheben, Text neu lesen, Briefkasten ----------

def test_deleting_keeps_original_and_restore_brings_it_back(admin):
    doc = ready(admin, "P1", "P2", "P3")
    assert admin.get(f"/documents/{doc['id']}").json()["pages_restorable"] is False
    admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 1}]})
    with connect() as con:
        con.execute("UPDATE documents SET status='done' WHERE id=?", (doc["id"],))   # Text neu gelesen
    assert admin.get(f"/documents/{doc['id']}").json()["pages_restorable"] is True
    r = admin.post(f"/documents/{doc['id']}/pages/restore")
    assert r.status_code == 200, r.text
    assert len(reader(doc["id"]).pages) == 3 and r.json()["page_count"] == 3
    assert not processing.original_path(doc["id"]).exists()
    with connect() as con:
        con.execute("UPDATE documents SET status='done' WHERE id=?", (doc["id"],))
    assert admin.post(f"/documents/{doc['id']}/pages/restore").status_code == 404
    assert any(e["field"] == "pages_restored" for e in admin.get(f"/documents/{doc['id']}/history").json())


def test_rotation_only_keeps_no_original(admin):
    doc = ready(admin, "R1", "R2")
    admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 1, "rotate": 90}, {"page": 2}]})
    assert not processing.original_path(doc["id"]).exists()


def test_restore_rights(admin, sam):
    doc = ready(admin, "S1", "S2")
    admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 2}]})
    assert sam.post(f"/documents/{doc['id']}/pages/restore").status_code == 404
    assert admin.put("/shares", json={"user_id": sam.id, "can_edit": False}).status_code == 200
    assert sam.post(f"/documents/{doc['id']}/pages/restore").status_code == 403


def test_deleted_page_text_is_read_again_without_ai(admin, monkeypatch):
    """App-Scan ohne Textebene: der mitgeschickte Text enthielte die gelöschte Seite weiter – neu lesen, KI bleibt."""
    doc = ready(admin, "T1", "T2")
    with connect() as con:
        con.execute("UPDATE documents SET llm_status='done' WHERE id=?", (doc["id"],))
    d = admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 1}]}).json()
    assert d["status"] == "pending"
    with connect() as con:
        row = con.execute("SELECT text, llm_status, page_count FROM documents WHERE id=?", (doc["id"],)).fetchone()
    assert row["text"] is None and row["llm_status"] == "keep" and row["page_count"] == 1
    monkeypatch.setattr(processing, "run_ocr", lambda pdf: "Neu gelesener Text der ersten Seite")
    worker.ocr_one(doc["id"])
    with connect() as con:
        row = con.execute("SELECT status, llm_status, text FROM documents WHERE id=?", (doc["id"],)).fetchone()
    assert (row["status"], row["llm_status"]) == ("done", "done") and "ersten Seite" in row["text"]


def test_reread_while_ai_still_pending_keeps_ai(admin):
    doc = ready(admin, "U1", "U2")
    with connect() as con:
        con.execute("UPDATE documents SET status='tagging', llm_status='pending' WHERE id=?", (doc["id"],))
    admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 2}]})
    with connect() as con:
        assert con.execute("SELECT llm_status FROM documents WHERE id=?", (doc["id"],)).fetchone()[0] == "pending"


def test_split_keeps_mailbox_lock(admin):
    doc = ready(admin, "Brief A", "Brief B")
    with connect() as con:
        con.execute("UPDATE documents SET ext_pending=1, ext_from='Nachbar' WHERE id=?", (doc["id"],))
    parts = admin.post(f"/documents/{doc['id']}/pages",
                       json={"pages": [{"page": 1}, {"page": 2, "split": True}]}).json()["documents"]
    with connect() as con:
        rows = con.execute(f"SELECT ext_pending, ext_from FROM documents WHERE id IN ({parts[0]['id']}, {parts[1]['id']})").fetchall()
    assert [tuple(r) for r in rows] == [(1, "Nachbar"), (1, "Nachbar")]


def test_blank_removal_keeps_original(admin, monkeypatch):
    doc = ready(admin, "V1", "leer", "V3")
    monkeypatch.setattr(processing, "blank_pages", lambda pdf: [1])
    worker.remove_blank_pages(doc["id"], processing.doc_path(doc["id"]))
    assert len(PdfReader(str(processing.original_path(doc["id"]))).pages) == 3


def test_permanent_delete_removes_original(admin):
    doc = ready(admin, "W1", "W2")
    admin.post(f"/documents/{doc['id']}/pages", json={"pages": [{"page": 1}]})
    assert processing.original_path(doc["id"]).exists()
    assert admin.delete(f"/documents/{doc['id']}", params={"permanent": "true"}).status_code in (200, 204)
    assert not processing.original_path(doc["id"]).exists()
