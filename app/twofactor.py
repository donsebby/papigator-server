"""Zwei-Faktor-Anmeldung (14.12.2026): zusätzlich zum Passwort ein Code aus einer Authentifizierungs-App (TOTP).

Ablauf: Einstellungen → Zwei-Faktor-Anmeldung → Passwort bestätigen → QR-Code in der Authentifizierungs-App
(Passwörter-App auf dem iPhone, 1Password, Google Authenticator …) scannen → angezeigten Code eingeben →
einmalig zehn Wiederherstellungscodes notieren. Regeln:

- Geheimnis nur verschlüsselt (`security.encrypt`), Wiederherstellungscodes nur als Prüfsumme; nichts davon im Log.
- Ein Code gilt nur einmal (`totp_last`: zuletzt benutzter 30-Sekunden-Schritt) – abgefangene Codes taugen nichts.
- Falsche Codes zählen wie falsche Passwörter (`login_attempts`, wachsende Wartezeit je IP und Konto, dazu höchstens
  50 Fehlversuche je Konto und Tag von fremden IPs – `auth.login_locked`).
- Ausschalten nur mit Passwort **und** Code (oder Wiederherstellungscode). Admins können es für andere Konten
  zurücksetzen (Handy verloren, Codes weg).
- Gilt für die Anmeldung mit Passwort (Web und App). Wer über den Anmelde-Dienst (OIDC) kommt, hat dort schon
  bestätigt; Einladungen legen ein neues Konto an, das noch keine Zwei-Faktor-Anmeldung hat.
- In der öffentlichen Demo gesperrt (gemeinsames Konto).
"""
import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import security
from .auth import User, current_user, require_admin, verify_password
from .db import connect

log = logging.getLogger("papigator.twofactor")
router = APIRouter()

STEP = 30
DIGITS = 6
WINDOW = 1                  # ein Schritt davor/danach: Uhren von Handy und Server gehen selten ganz gleich
RECOVERY_COUNT = 10
ISSUER = "Papigator"
_B32 = "abcdefghijklmnopqrstuvwxyz234567"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    num = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(num % 10 ** DIGITS).zfill(DIGITS)


def match_step(secret: str, code: str, last_step: int = 0, now: float | None = None) -> int | None:
    """Schritt, zu dem der Code passt – nur neuer als der zuletzt benutzte (kein zweites Mal derselbe Code)."""
    code = "".join(c for c in code if c.isdigit())
    if len(code) != DIGITS:
        return None
    cur = int((time.time() if now is None else now) // STEP)
    for step in range(cur - WINDOW, cur + WINDOW + 1):
        if step > (last_step or 0) and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, username: str) -> str:
    label = f"{ISSUER}:{quote(username, safe='')}"
    return f"otpauth://totp/{label}?secret={secret}&issuer={ISSUER}&digits={DIGITS}&period={STEP}"


def qr_svg(text: str) -> str:
    import zxingcpp
    return zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode, ec_level="M").to_svg()


def _new_recovery(con, user_id: int) -> list[str]:
    con.execute("DELETE FROM totp_recovery WHERE user_id=?", (user_id,))
    codes = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(_B32) for _ in range(16))           # 80 Bit
        code = "-".join(raw[i:i + 4] for i in range(0, 16, 4))
        con.execute("INSERT INTO totp_recovery(user_id, code_hash) VALUES (?,?)", (user_id, security.token_hash(raw)))
        codes.append(code)
    return codes


def _use_recovery(con, user_id: int, code: str) -> bool:
    raw = "".join(c for c in code.lower() if c in _B32)
    if len(raw) != 16:
        return False
    cur = con.execute("UPDATE totp_recovery SET used_at=datetime('now') WHERE user_id=? AND code_hash=? "
                      "AND used_at IS NULL", (user_id, security.token_hash(raw)))
    return cur.rowcount == 1


def check_code(con, row, code: str) -> bool:
    """Code (aus der App oder ein Wiederherstellungscode) für ein Konto mit eingeschalteter Zwei-Faktor-Anmeldung.
    Ein passender Code wird verbraucht."""
    code = (code or "").strip()
    if not code or not row["totp_secret"]:
        return False
    # Passt der Hauptschlüssel nicht (Sicherung auf neuem Server ohne PAPIGATOR_SECRET_KEY), ist das Geheimnis
    # nicht lesbar – dann helfen noch die Wiederherstellungscodes (nur Prüfsummen, ohne Schlüssel prüfbar).
    secret = security.decrypt(row["totp_secret"])
    step = match_step(secret, code, row["totp_last"] or 0) if secret else None
    if step is not None:
        con.execute("UPDATE users SET totp_last=? WHERE id=?", (step, row["id"]))
        return True
    if _use_recovery(con, row["id"], code):
        log.info("Nutzer %s: mit Wiederherstellungscode angemeldet", row["id"])
        return True
    return False


def _row(con, user_id: int):
    return con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def _own_row(con, user: User):
    """Eigenes Konto – die Ersteinrichtung (Bootstrap-Token, kein Konto) hat keins."""
    row = _row(con, user.id)
    if not row:
        raise HTTPException(400, "Erst ein Konto anlegen")
    return row


def _recovery_left(con, user_id: int) -> int:
    return con.execute("SELECT COUNT(*) FROM totp_recovery WHERE user_id=? AND used_at IS NULL",
                       (user_id,)).fetchone()[0]


class PasswordIn(BaseModel):
    password: str = Field(max_length=500)


class CodeIn(BaseModel):
    code: str = Field(max_length=40)


class DisableIn(BaseModel):
    password: str = Field(max_length=500)
    code: str = Field(max_length=40)


def _need_password(row, password: str) -> None:
    if not verify_password(password, row["password_hash"]):
        raise HTTPException(403, "Passwort falsch")


@router.get("/auth/2fa")
def status(user: User = Depends(current_user)):
    with connect() as con:
        row = _own_row(con, user)
        on = bool(row["totp_secret"])
        return {"enabled": on, "recovery_left": _recovery_left(con, user.id) if on else 0}


@router.post("/auth/2fa/setup")
def setup(body: PasswordIn, user: User = Depends(current_user)):
    """Schritt 1: neues Geheimnis (noch nicht aktiv) – QR-Code und Schlüssel zum Abtippen."""
    with connect() as con:
        row = _own_row(con, user)
        if row["totp_secret"]:
            raise HTTPException(409, "Zwei-Faktor-Anmeldung ist schon eingeschaltet")
        _need_password(row, body.password)
        secret = new_secret()
        con.execute("UPDATE users SET totp_pending=? WHERE id=?", (security.encrypt(secret), user.id))
    uri = otpauth_uri(secret, row["username"])
    svg = base64.b64encode(qr_svg(uri).encode()).decode()
    return {"secret": secret, "uri": uri, "qr": f"data:image/svg+xml;base64,{svg}"}


@router.post("/auth/2fa/enable")
def enable(body: CodeIn, request: Request, user: User = Depends(current_user)):
    """Schritt 2: Code aus der App bestätigt das Geheimnis – ab jetzt gilt es. Wiederherstellungscodes nur jetzt.
    Andere Geräte werden abgemeldet (27.12.2026): sie hatten sich ohne Code angemeldet – gerade die Sitzung eines
    Angreifers, gegen den man den Schutz einschaltet, bliebe sonst bestehen. Dieses Gerät bleibt angemeldet."""
    with connect() as con:
        row = _own_row(con, user)
        if row["totp_secret"]:
            raise HTTPException(409, "Zwei-Faktor-Anmeldung ist schon eingeschaltet")
        if not row["totp_pending"]:
            raise HTTPException(400, "Bitte zuerst den QR-Code abrufen")
        secret = security.decrypt(row["totp_pending"])
        step = match_step(secret, body.code)
        if step is None:
            raise HTTPException(400, "Code falsch oder abgelaufen")
        con.execute("UPDATE users SET totp_secret=?, totp_last=?, totp_pending=NULL WHERE id=?",
                    (row["totp_pending"], step, user.id))
        codes = _new_recovery(con, user.id)
        con.execute("DELETE FROM sessions WHERE user_id=? AND token<>?",
                    (user.id, security.token_hash(_request_token(request))))
    log.info("Nutzer %s: Zwei-Faktor-Anmeldung eingeschaltet, andere Geräte abgemeldet", user.id)
    return {"enabled": True, "recovery_codes": codes}


@router.post("/auth/2fa/disable")
def disable(body: DisableIn, user: User = Depends(current_user)):
    with connect() as con:
        row = _own_row(con, user)
        if not row["totp_secret"]:
            return {"enabled": False}
        _need_password(row, body.password)
        if not check_code(con, row, body.code):
            raise HTTPException(400, "Code falsch oder abgelaufen")
        _clear(con, user.id)
    log.info("Nutzer %s: Zwei-Faktor-Anmeldung ausgeschaltet", user.id)
    return {"enabled": False}


@router.post("/auth/2fa/recovery")
def new_recovery(body: PasswordIn, user: User = Depends(current_user)):
    """Neue Wiederherstellungscodes (die alten gelten danach nicht mehr)."""
    with connect() as con:
        row = _own_row(con, user)
        if not row["totp_secret"]:
            raise HTTPException(400, "Zwei-Faktor-Anmeldung ist aus")
        _need_password(row, body.password)
        return {"recovery_codes": _new_recovery(con, user.id)}


def _request_token(request: Request) -> str:
    h = request.headers.get("authorization") or ""
    return h[7:].strip() if h.lower().startswith("bearer ") else (request.cookies.get("papigator_token") or "")


def _clear(con, user_id: int) -> None:
    con.execute("UPDATE users SET totp_secret=NULL, totp_pending=NULL, totp_last=NULL WHERE id=?", (user_id,))
    con.execute("DELETE FROM totp_recovery WHERE user_id=?", (user_id,))


@router.delete("/users/{user_id}/2fa", status_code=204)
def admin_reset(user_id: int, admin: User = Depends(require_admin)):
    """Admin: Zwei-Faktor-Anmeldung eines Kontos zurücksetzen (Handy verloren, Wiederherstellungscodes weg)."""
    if user_id == admin.id:
        # Das eigene Konto nur mit Passwort und Code (POST /auth/2fa/disable) – sonst schaltet eine fremde, offene
        # Sitzung den Schutz ab. Notfall ohne Handy und Codes: auf dem Server `python -m app.twofactor off <name>`.
        raise HTTPException(400, "Die eigene Zwei-Faktor-Anmeldung bitte unter Einstellungen → Konto abschalten")
    with connect() as con:
        if not _row(con, user_id):
            raise HTTPException(404, "Nutzer nicht gefunden")
        _clear(con, user_id)
    log.info("Admin %s: Zwei-Faktor-Anmeldung von Nutzer %s zurückgesetzt", admin.id, user_id)


def _cli(argv: list[str]) -> int:
    """Notfall auf dem Server (Handy und Wiederherstellungscodes weg, kein anderer Admin):
        python -m app.twofactor off <benutzername>
    Braucht Zugriff auf den Datenordner – also nur, wer den Server selbst betreibt."""
    if len(argv) != 2 or argv[0] != "off":
        print("Aufruf: python -m app.twofactor off <benutzername>")
        return 2
    from .db import init_db
    init_db()
    with connect() as con:
        row = con.execute("SELECT id FROM users WHERE username=?", (argv[1],)).fetchone()
        if not row:
            print("Kein Konto mit diesem Namen")
            return 1
        _clear(con, row["id"])
    print("Zwei-Faktor-Anmeldung abgeschaltet – Anmeldung jetzt nur mit Passwort")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
