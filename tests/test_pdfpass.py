"""PDF-Passwörter (14.12.2026): verschlüsselt je Konto, beim Eingang durchprobiert, nie für Briefkasten-Uploads."""
import io

import pikepdf
import pytest

from app import security
from app.db import connect
from conftest import make_pdf


def _locked(text: str, pw: str) -> bytes:
    src = pikepdf.open(io.BytesIO(make_pdf(text)))
    out = io.BytesIO()
    src.save(out, encryption=pikepdf.Encryption(user=pw, owner=pw + "-owner"))
    return out.getvalue()


def _upload(client, data: bytes, name="lohn.pdf"):
    return client.post("/documents", files={"file": (name, data, "application/pdf")})


def test_locked_pdf_rejected_with_hint(admin):
    r = _upload(admin, _locked("Lohnabrechnung November", "01011980"))
    assert r.status_code == 422 and "Einstellungen → PDF-Passwörter" in r.json()["detail"]


def test_saved_password_unlocks_on_upload(admin):
    r = admin.post("/settings/pdf-passwords", json={"label": "Lohnabrechnung", "password": "01011980"})
    assert r.status_code == 201 and set(r.json()) == {"id", "label", "created_at"}
    admin.post("/settings/pdf-passwords", json={"label": "Anderes", "password": "falsch"})
    data = _locked("Lohnabrechnung November", "01011980")
    r = _upload(admin, data)
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    from app import processing
    with pikepdf.open(processing.doc_path(doc_id)) as pdf:          # liegt ohne Passwort ab
        assert not pdf.is_encrypted
    hist = admin.get(f"/documents/{doc_id}/history").json()
    assert any(h["field"] == "pdf_unlocked" for h in hist)
    # Dieselbe verschlüsselte Datei noch einmal: Dublette (Prüfsumme der angekommenen Datei)
    assert _upload(admin, data).status_code == 409


def test_passwords_never_shown_and_stored_encrypted(admin):
    admin.post("/settings/pdf-passwords", json={"label": "Versicherung", "password": "geheim-123"})
    listed = admin.get("/settings/pdf-passwords").json()
    assert [x["label"] for x in listed] == ["Versicherung"] and "geheim-123" not in str(listed)
    with connect() as con:
        raw = con.execute("SELECT secret FROM pdf_passwords").fetchone()[0]
    assert raw.startswith(security.PREFIX) and "geheim-123" not in raw


def test_only_owners_passwords_count(admin, sam):
    """Sams Passwort öffnet nichts, was Alex hochlädt – und Sam sieht oder löscht Alex’ Einträge nicht."""
    sam.post("/settings/pdf-passwords", json={"label": "Sam", "password": "sams-pw"})
    assert _upload(admin, _locked("Brief für Alex", "sams-pw")).status_code == 422
    mine = admin.post("/settings/pdf-passwords", json={"label": "Alex", "password": "x"}).json()
    assert [x["label"] for x in sam.get("/settings/pdf-passwords").json()] == ["Sam"]
    assert sam.delete(f"/settings/pdf-passwords/{mine['id']}").status_code == 404
    assert admin.delete(f"/settings/pdf-passwords/{mine['id']}").status_code == 204


def test_mailbox_upload_never_tries_passwords(admin):
    """Briefkasten-Link: Angenommen/abgelehnt verriete sonst, ob ein geratenes Passwort stimmt."""
    admin.post("/settings/pdf-passwords", json={"label": "Lohn", "password": "01011980"})
    from app.main import import_pdf
    from app import inbox
    from fastapi import HTTPException
    p = inbox.temp_path(".pdf")
    p.write_bytes(_locked("Von außen", "01011980"))
    with connect() as con:
        uid = con.execute("SELECT id FROM users WHERE username='alex'").fetchone()[0]
    with pytest.raises(HTTPException) as e:
        import_pdf(p, uid, "x.pdf", ext_link_id=1)
    assert e.value.status_code == 422


def test_limits_and_validation(admin):
    assert admin.post("/settings/pdf-passwords", json={"label": " ", "password": "x"}).status_code == 400
    assert admin.post("/settings/pdf-passwords", json={"label": "a", "password": "enc:v1:abc"}).status_code == 400
    for i in range(20):
        assert admin.post("/settings/pdf-passwords", json={"label": f"L{i}", "password": "p"}).status_code == 201
    assert admin.post("/settings/pdf-passwords", json={"label": "zu viel", "password": "p"}).status_code == 400


def test_restriction_only_pdf_still_fine(admin):
    """Nur Rechte gesperrt (Drucken verboten, leeres Benutzerpasswort) – geht wie bisher ohne Passwort."""
    src = pikepdf.open(io.BytesIO(make_pdf("Kontoauszug")))
    out = io.BytesIO()
    src.save(out, encryption=pikepdf.Encryption(user="", owner="bank", allow=pikepdf.Permissions(print_highres=False)))
    assert _upload(admin, out.getvalue()).status_code == 201
