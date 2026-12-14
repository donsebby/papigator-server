"""Trennblatt (14.12.2026): ein Stapel in einem Scan wird beim Eingang an den Papigator-QR-Blättern geteilt."""
import io

import pytest
from pypdf import PdfReader

from app import processing, worker
from app.db import connect, set_setting
from test_pages import marker, pdf_pages


@pytest.fixture(autouse=True)
def no_poppler(monkeypatch):
    monkeypatch.setattr(processing, "make_thumbnail", lambda pdf, thumb: thumb.write_bytes(b"jpg"))
    monkeypatch.setattr(processing, "run_ocr", lambda pdf: "")


def _stack(api, seps, blank=(), tags=None, **kw):
    doc = api.upload(content=pdf_pages("A", "B", "SEP", "leer", "C", "D"), title="Stapel", tags=tags, **kw).json()
    return doc, seps, list(blank)


def _ocr(monkeypatch, doc_id, seps, blank=()):
    monkeypatch.setattr(processing, "separator_pages", lambda pdf: list(seps))
    monkeypatch.setattr(processing, "blank_pages", lambda pdf: list(blank))
    worker.ocr_one(doc_id)


def _pages(doc_id) -> list[str]:
    return [marker(p).split("(")[1].split(")")[0] for p in PdfReader(str(processing.doc_path(doc_id))).pages]


def test_parts_rules():
    assert processing.separator_parts(7, [2, 4], [3, 6]) == [[0, 1], [5, 6]]   # leere Rückseite direkt dahinter fällt weg
    assert processing.separator_parts(4, [0, 3], [1]) == [[2]]                 # Blatt vorn/hinten: keine leeren Teile
    assert processing.separator_parts(3, [1, 2], []) == [[0]]                  # zwei hintereinander
    assert processing.separator_parts(2, [0, 1], []) == []


def test_stack_is_split_with_tags_and_history(admin, monkeypatch):
    doc, *_ = _stack(admin, [2], tags="Strom")
    _ocr(monkeypatch, doc["id"], [2], blank=[3])
    with connect() as con:
        orig = con.execute("SELECT deleted_at, status FROM documents WHERE id=?", (doc["id"],)).fetchone()
        parts = con.execute("SELECT id, title, status, owner_id FROM documents WHERE id > ? ORDER BY id", (doc["id"],)).fetchall()
    assert orig["deleted_at"] and orig["status"] == "done"
    assert [p["title"] for p in parts] == ["Stapel (1/2)", "Stapel (2/2)"] and {p["status"] for p in parts} == {"pending"}
    assert [_pages(p["id"]) for p in parts] == [["A", "B"], ["C", "D"]]
    for p in parts:
        d = admin.get(f"/documents/{p['id']}").json()
        assert [t["name"] for t in d["tags"]] == ["Strom"]                       # Tag vom Eingang bleibt
        assert any(h["field"] == "split_from" for h in admin.get(f"/documents/{p['id']}/history").json())
    hist = admin.get(f"/documents/{doc['id']}/history").json()
    assert any(h["field"] == "separated" and h["new"] == "2" for h in hist)


def test_single_part_only_removes_sheet(admin, monkeypatch):
    doc = admin.upload(content=pdf_pages("A", "B", "SEP"), title="Brief").json()
    _ocr(monkeypatch, doc["id"], [2])
    d = admin.get(f"/documents/{doc['id']}").json()
    assert d["page_count"] == 2 and _pages(doc["id"]) == ["A", "B"] and not d.get("deleted_at")
    assert processing.original_path(doc["id"]).exists()                         # zurückholbar


def test_not_when_off_or_text_from_device(admin, monkeypatch):
    with connect() as con:
        set_setting(con, "separator_pages", "0")
    doc = admin.upload(content=pdf_pages("A", "SEP", "C"), title="Aus").json()
    _ocr(monkeypatch, doc["id"], [1])
    assert admin.get(f"/documents/{doc['id']}").json()["page_count"] == 3
    with connect() as con:
        set_setting(con, "separator_pages", "1")
    app_scan = admin.upload(content=pdf_pages("A2", "SEP2", "C2"), title="App", text="Text vom Gerät").json()
    _ocr(monkeypatch, app_scan["id"], [1])
    assert admin.get(f"/documents/{app_scan['id']}").json()["page_count"] == 3


def test_mailbox_parts_stay_locked(admin, monkeypatch):
    doc = admin.upload(content=pdf_pages("A", "SEP", "C"), title="Eingeworfen").json()
    with connect() as con:
        con.execute("UPDATE documents SET ext_pending=1, ext_from='Nachbar' WHERE id=?", (doc["id"],))
    _ocr(monkeypatch, doc["id"], [1])
    with connect() as con:
        rows = con.execute("SELECT ext_pending, ext_from, owner_id FROM documents WHERE id > ?", (doc["id"],)).fetchall()
    assert [tuple(r)[:2] for r in rows] == [(1, "Nachbar"), (1, "Nachbar")]


def test_setting_default_on_and_sheet_download(admin):
    assert admin.get("/settings").json()["separator_pages"] is True
    assert admin.patch("/settings", json={"separator_pages": False}).json()["separator_pages"] is False
    r = admin.get("/separator.pdf", params={"lang": "en"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "Papigator-Separator.pdf" in r.headers["content-disposition"]
    assert len(PdfReader(io.BytesIO(r.content)).pages) == 1


def test_sheet_qr_decodes():
    """Der QR-Code auf dem Blatt trägt genau den erwarteten Inhalt (Rastern mit pdftoppm prüft ci/installer-check.sh)."""
    import zxingcpp
    from PIL import Image
    code = zxingcpp.create_barcode(processing.SEPARATOR_CODE, zxingcpp.BarcodeFormat.QRCode, ec_level="H").to_image(scale=4)
    img = Image.frombytes("L", (code.shape[1], code.shape[0]), bytes(memoryview(code)))
    assert [c.text for c in zxingcpp.read_barcodes(img)] == [processing.SEPARATOR_CODE]


def test_sheet_needs_login(client):
    assert client.get("/separator.pdf").status_code == 401
