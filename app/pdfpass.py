"""PDF-Passwörter (14.12.2026): Lohnabrechnungen, Versicherungs- und Bank-PDFs kommen oft mit Passwort.

Jedes Konto hinterlegt seine bekannten Passwörter (Einstellungen → PDF-Passwörter). Beim Eingang probiert
`main.import_pdf` sie der Reihe nach durch und legt eine **entsperrte Kopie** ab – Suche, Vorschau, KI und Export
funktionieren dann wie bei jedem anderen PDF. Regeln:

- Nur die Passwörter des **Besitzers** (Lohnabrechnung = eigenes Geburtsdatum), nie die anderer Konten.
- Gespeichert nur verschlüsselt (`security.encrypt`), nie zurückgegeben, nie im Log; höchstens `MAX_PER_USER`.
- **Nie für Briefkasten-Uploads** von außen: Angenommen/abgelehnt verriete sonst, ob ein geratenes Passwort stimmt.
- In der öffentlichen Demo gesperrt (gemeinsames Konto).
"""
import logging
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import security
from .auth import User, current_user
from .db import connect

log = logging.getLogger("papigator.pdfpass")
router = APIRouter()
MAX_PER_USER = 20
LOCKED = ("Das PDF ist mit einem Passwort geschützt – hinterlege das Passwort unter Einstellungen → PDF-Passwörter "
          "oder speichere es ohne Passwort.")



class PasswordIn(BaseModel):
    label: str = Field(..., max_length=60)
    password: str = Field(..., max_length=200)


def _needs_password(pdf: Path) -> bool:
    """True, wenn sich die Datei nur mit Passwort öffnen lässt (reine Rechte-Sperren wie „Drucken verboten“ zählen nicht)."""
    import pikepdf
    try:
        with pikepdf.open(pdf):
            return False
    except pikepdf.PasswordError:
        return True
    except Exception:
        return False          # kaputt o. Ä. – meldet pdf_problem


def unlock(pdf: Path, owner_id: int) -> bool:
    """Mit einem hinterlegten Passwort des Besitzers öffnen und die Datei durch eine entsperrte Kopie ersetzen.
    True = entsperrt. Die Passwörter tauchen nirgends auf (auch nicht in Fehlern)."""
    if not owner_id or not _needs_password(pdf):
        return False
    import pikepdf
    with connect() as con:
        secrets_ = [security.decrypt(r["secret"]) for r in
                    con.execute("SELECT secret FROM pdf_passwords WHERE user_id=? ORDER BY id", (owner_id,))]
    for pw in secrets_:
        if not pw:
            continue
        try:
            with pikepdf.open(pdf, password=pw) as doc:
                tmp = pdf.with_name(pdf.name + ".unlocked")
                doc.save(tmp)              # ohne encryption=… gespeichert = ohne Passwort
        except pikepdf.PasswordError:
            continue
        except Exception:
            log.warning("Entsperrtes PDF ließ sich nicht schreiben")
            return False
        shutil.move(str(tmp), str(pdf))
        log.info("PDF mit hinterlegtem Passwort geöffnet")
        return True
    return False


@router.get("/settings/pdf-passwords")
def list_passwords(user: User = Depends(current_user)):
    with connect() as con:
        rows = con.execute("SELECT id, label, created_at FROM pdf_passwords WHERE user_id=? ORDER BY label COLLATE NOCASE, id",
                           (user.id,)).fetchall()
    return [{"id": r["id"], "label": r["label"], "created_at": r["created_at"]} for r in rows]


@router.post("/settings/pdf-passwords", status_code=201)
def add_password(body: PasswordIn, user: User = Depends(current_user)):
    label, pw = body.label.strip(), body.password
    if user.id == 0:
        raise HTTPException(400, "Erst einen Nutzer anlegen (POST /users)")
    if not label or not pw.strip():
        raise HTTPException(400, "Bitte Bezeichnung und Passwort angeben")
    if pw.startswith(security.PREFIX):
        raise HTTPException(400, "Dieses Passwort lässt sich nicht speichern")
    with connect() as con:
        n = con.execute("SELECT COUNT(*) FROM pdf_passwords WHERE user_id=?", (user.id,)).fetchone()[0]
        if n >= MAX_PER_USER:
            raise HTTPException(400, f"Höchstens {MAX_PER_USER} PDF-Passwörter")
        cur = con.execute("INSERT INTO pdf_passwords(user_id, label, secret) VALUES (?, ?, ?)",
                          (user.id, label, security.encrypt(pw)))
        r = con.execute("SELECT id, label, created_at FROM pdf_passwords WHERE id=?", (cur.lastrowid,)).fetchone()
    return {"id": r["id"], "label": r["label"], "created_at": r["created_at"]}


@router.delete("/settings/pdf-passwords/{pid}", status_code=204)
def delete_password(pid: int, user: User = Depends(current_user)):
    with connect() as con:
        cur = con.execute("DELETE FROM pdf_passwords WHERE id=? AND user_id=?", (pid, user.id))
    if not cur.rowcount:
        raise HTTPException(404, "Nicht gefunden")
