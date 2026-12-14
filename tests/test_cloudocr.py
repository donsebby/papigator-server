"""Cloud-OCR (14.12.2026): optional, Standard aus; mit Attrappe statt des echten Mistral-Dienstes geprüft."""
import json

import httpx
import pytest

from app import cloudocr, processing, worker
from app.db import connect, get_setting

SECRET = "sk-test-0000"


@pytest.fixture
def mistral(monkeypatch):
    calls = []
    answer = {"status": 200, "json": {"pages": [
        {"index": 1, "markdown": "Seite zwei mit Tabelle | 12,00 €"},
        {"index": 0, "markdown": "# Rechnung Nr. 4711\n![img-0.jpeg](img-0.jpeg)\nHandschriftlicher Vermerk"}],
        "model": "mistral-ocr-latest", "usage_info": {"pages_processed": 2}}}

    def handler(req: httpx.Request):
        calls.append({"url": str(req.url), "auth": req.headers.get("authorization"), "body": json.loads(req.content)})
        if isinstance(answer["json"], Exception):
            raise answer["json"]
        return httpx.Response(answer["status"], json=answer["json"])
    monkeypatch.setattr(cloudocr, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(processing, "make_thumbnail", lambda pdf, thumb: thumb.write_bytes(b"jpg"))
    monkeypatch.setattr(processing, "run_ocr", lambda pdf: "lokal wenig")
    monkeypatch.setattr(processing, "separator_pages", lambda pdf: [])
    return calls, answer


def _scan(api, title="Scan"):
    doc = api.upload(title=title).json()
    worker.ocr_one(doc["id"])
    with connect() as con:
        return con.execute("SELECT text, text_source, status FROM documents WHERE id=?", (doc["id"],)).fetchone()


def _on(admin):
    r = admin.patch("/settings", json={"cloud_ocr": True, "cloud_ocr_key": SECRET})
    assert r.status_code == 200, r.text
    return r.json()


def test_off_by_default_no_request(admin, mistral):
    calls, _ = mistral
    s = admin.get("/settings").json()
    assert s["cloud_ocr"] is False and s["cloud_ocr_key_set"] is False and s["cloud_ocr_host"] == "api.eu.mistral.ai"
    row = _scan(admin)
    assert calls == [] and row["text"] == "lokal wenig" and row["text_source"] == "ocr"


def test_on_uses_mistral_text(admin, mistral):
    calls, _ = mistral
    s = _on(admin)
    assert s["cloud_ocr"] is True and s["cloud_ocr_key_set"] is True and SECRET not in json.dumps(s)
    row = _scan(admin)
    assert row["text_source"] == "ocr_cloud" and row["status"] == "tagging"
    assert row["text"] == "# Rechnung Nr. 4711\n\nHandschriftlicher Vermerk\n\nSeite zwei mit Tabelle | 12,00 €"
    (c,) = calls
    assert c["url"] == "https://api.eu.mistral.ai/v1/ocr" and c["auth"] == f"Bearer {SECRET}"
    assert c["body"]["model"] == "mistral-ocr-latest"
    assert c["body"]["document"]["type"] == "document_url"
    assert c["body"]["document"]["document_url"].startswith("data:application/pdf;base64,JVBERi")


def test_key_encrypted_and_never_returned(admin, mistral):
    _on(admin)
    with connect() as con:
        stored = get_setting(con, "cloud_ocr_key")
    assert stored.startswith("enc:v1:") and SECRET not in stored
    assert SECRET not in admin.get("/settings").text


def test_needs_key_to_turn_on(admin):
    r = admin.patch("/settings", json={"cloud_ocr": True})
    assert r.status_code == 400 and "API-Schlüssel" in r.json()["detail"]


@pytest.mark.parametrize("failure", ["status", "offline", "garbage"])
def test_failures_keep_local_text(admin, mistral, failure, caplog):
    calls, answer = mistral
    _on(admin)
    if failure == "status":
        answer.update(status=401, json={"message": "Unauthorized"})
    elif failure == "offline":
        answer["json"] = httpx.ConnectError("down")
    else:
        answer["json"] = {"pages": "kaputt"}
    row = _scan(admin, title=f"Scan {failure}")
    assert row["text"] == "lokal wenig" and row["text_source"] == "ocr" and row["status"] == "tagging"
    assert SECRET not in caplog.text


def test_turned_off_again_stops_requests(admin, mistral):
    calls, _ = mistral
    _on(admin)
    admin.patch("/settings", json={"cloud_ocr": False})
    _scan(admin)
    assert calls == []
    assert admin.get("/settings").json()["cloud_ocr_key_set"] is True       # Schlüssel bleibt für später
    admin.patch("/settings", json={"cloud_ocr_key": ""})
    assert admin.get("/settings").json()["cloud_ocr_key_set"] is False


def test_never_for_mailbox_uploads(admin, mistral):
    calls, _ = mistral
    _on(admin)
    doc = admin.upload(title="Eingeworfen").json()
    with connect() as con:
        con.execute("UPDATE documents SET ext_link_id=1, ext_pending=1 WHERE id=?", (doc["id"],))
    worker.ocr_one(doc["id"])
    assert calls == []


def test_local_text_good_enough_no_cloud(admin, mistral, monkeypatch):
    calls, _ = mistral
    _on(admin)
    monkeypatch.setattr(processing, "has_enough_text", lambda text, pages: True)
    _scan(admin)
    assert calls == []


def test_settings_admin_only(sam):
    assert sam.patch("/settings", json={"cloud_ocr": True, "cloud_ocr_key": "x"}).status_code == 403


def test_reread_after_local_ocr_still_asks_cloud(admin, mistral, monkeypatch):
    """„Neu erkennen“: die PDF hat jetzt die Textebene der lokalen OCR – bleibt trotzdem ein Scan für die Cloud-OCR."""
    calls, _ = mistral
    doc = admin.upload(title="Schwer lesbar").json()
    worker.ocr_one(doc["id"])                              # Cloud-OCR noch aus: lokale OCR
    _on(admin)
    assert admin.post(f"/documents/{doc['id']}/reprocess", params={"rerun_ocr": "true"}).status_code == 200
    with connect() as con:
        assert con.execute("SELECT text, text_source FROM documents WHERE id=?", (doc["id"],)).fetchone()[:] == (None, "ocr")
    monkeypatch.setattr(processing, "extract_text", lambda pdf: "Textebene von ocrmypdf")
    monkeypatch.setattr(processing, "has_enough_text", lambda text, pages: True)
    worker.ocr_one(doc["id"])
    with connect() as con:
        row = con.execute("SELECT text_source FROM documents WHERE id=?", (doc["id"],)).fetchone()
    assert len(calls) == 1 and row["text_source"] == "ocr_cloud"


def test_born_digital_pdf_never_goes_to_cloud(admin, mistral, monkeypatch):
    calls, _ = mistral
    _on(admin)
    monkeypatch.setattr(processing, "extract_text", lambda pdf: "Digitale Rechnung " * 30)
    row = _scan(admin, title="Digital")
    assert calls == [] and row["text_source"] == "pdf"


def test_unreadable_key_falls_back_to_local(admin, mistral, monkeypatch):
    calls, _ = mistral
    _on(admin)
    monkeypatch.setattr(cloudocr, "active_key", lambda con: (_ for _ in ()).throw(RuntimeError("kaputt")))
    row = _scan(admin, title="Kaputter Schlüssel")
    assert calls == [] and row["text"] == "lokal wenig" and row["status"] == "tagging"


def test_encrypted_looking_key_rejected(admin):
    r = admin.patch("/settings", json={"cloud_ocr": True, "cloud_ocr_key": "enc:v1:abc"})
    assert r.status_code == 400
