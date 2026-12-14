"""Anmeldung über einen eigenen Anmelde-Dienst per OpenID Connect (30.11.2026): Authentik, Authelia, Pocket ID, Keycloak …

Gedacht für Selbsthoster, die so einen Dienst schon betreiben. Regeln:
- Aus, bis ein Admin Aussteller-Adresse, Client-ID und Client-Geheimnis einträgt (Geheimnis nur verschlüsselt).
- **Kein Anlegen und kein Zuordnen über Namen oder E-Mail**: Ein Konto meldet sich über den Dienst erst an, nachdem es
  angemeldet einmal selbst „verknüpft“ wurde (users.oidc_sub = „Aussteller|sub“). So kann niemand über einen
  gleichnamigen Nutzer beim Anmelde-Dienst ein Papigator-Konto übernehmen. Passwort-Anmeldung bleibt.
- Ablauf: Authorization Code mit PKCE (S256), state und nonce in `oidc_pending` (10 Minuten). Das ID-Token kommt direkt
  vom Token-Endpunkt über TLS – Aussteller, Empfänger, Ablauf und nonce werden geprüft (OIDC Core 3.1.3.7 erlaubt dann
  TLS statt Signaturprüfung).
- App: `start?mode=app&challenge=…` → nach der Anmeldung `papigator://oidc?code=…` → `POST /auth/oidc/exchange` mit dem
  Prüfwert (eigenes PKCE zwischen App und Server, Code eine Minute gültig, nur als Prüfsumme gespeichert). So taugt ein
  abgefangener Rücksprung allein nicht zum Anmelden.
- Query-Strings (code, state) kürzt das Zugriffs-Log ohnehin (app/logredact.py). Nie Tokens ins Log.
"""
import base64
import hashlib
import json
import logging
import secrets
import time
from typing import Optional
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import auth, config, security
from .auth import User, current_user, require_admin
from .db import connect, get_setting, set_setting

log = logging.getLogger("papigator.oidc")
router = APIRouter()

APP_SCHEME = "papigator"
PENDING_MINUTES = 10
CODE_SECONDS = 60
STATE_COOKIE = "papigator_oidc_state"


# ---------- Einstellungen ----------

def settings(con) -> dict:
    return {"issuer": (get_setting(con, "oidc_issuer") or "").strip().rstrip("/"),
            "client_id": (get_setting(con, "oidc_client_id") or "").strip(),
            "secret": security.decrypt(get_setting(con, "oidc_client_secret") or "") or "",
            "label": (get_setting(con, "oidc_label") or "").strip() or "SSO"}


def enabled(s: dict) -> bool:
    return bool(s["issuer"] and s["client_id"] and s["secret"]) and not config.DEMO


def _local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _https(url: str) -> bool:
    return url.startswith("https://") or (url.startswith("http://") and _local(url))


def discovery(issuer: str) -> dict:
    """/.well-known/openid-configuration des Ausstellers; wirft HTTPException(502) mit verständlichem Grund."""
    try:
        r = httpx.get(issuer + "/.well-known/openid-configuration", timeout=10, follow_redirects=False)
        r.raise_for_status()
        d = r.json()
    except Exception as e:
        log.warning("OIDC: Anmelde-Dienst nicht erreichbar (%s)", type(e).__name__)
        raise HTTPException(502, "Der Anmelde-Dienst ist nicht erreichbar oder liefert keine OpenID-Konfiguration")
    for k in ("authorization_endpoint", "token_endpoint", "issuer"):
        if not isinstance(d.get(k), str) or not d[k]:
            raise HTTPException(502, "Die OpenID-Konfiguration des Anmelde-Dienstes ist unvollständig")
    if d["issuer"].rstrip("/") != issuer:
        raise HTTPException(502, "Der Anmelde-Dienst meldet einen anderen Aussteller als eingetragen")
    if not _https(d["token_endpoint"]) or not _https(d["authorization_endpoint"]):
        raise HTTPException(502, "Der Anmelde-Dienst muss über https erreichbar sein")
    return d


def redirect_uri(con, request: Request) -> str:
    base = (get_setting(con, "public_url") or config.PUBLIC_URL or "").rstrip("/")
    if not base:
        base = str(request.base_url).rstrip("/")
    return base + "/auth/oidc/callback"


class OidcIn(BaseModel):
    issuer: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None   # leer lassen = unverändert
    clear_secret: Optional[bool] = None
    label: Optional[str] = None


def _settings_out(con, request: Request) -> dict:
    s = settings(con)
    return {"issuer": s["issuer"], "client_id": s["client_id"], "has_secret": bool(s["secret"]),
            "label": get_setting(con, "oidc_label") or "", "redirect_uri": redirect_uri(con, request),
            "enabled": enabled(s), "linked": con.execute("SELECT COUNT(*) FROM users WHERE oidc_sub IS NOT NULL").fetchone()[0]}


@router.get("/settings/oidc")
def oidc_settings_get(request: Request, admin: User = Depends(require_admin)):
    with connect() as con:
        return _settings_out(con, request)


@router.patch("/settings/oidc")
def oidc_settings_patch(body: OidcIn, request: Request, admin: User = Depends(require_admin)):
    if config.DEMO:
        raise HTTPException(403, "In der Demo nicht verfügbar")
    data = body.model_dump(exclude_unset=True)
    for k in ("issuer", "client_id", "label"):
        if k in data and data[k] is not None:
            data[k] = data[k].strip()
            if any(c in data[k] for c in "\r\n") or len(data[k]) > 300:
                raise HTTPException(400, "Ungültige Angabe")
    if data.get("issuer"):
        data["issuer"] = data["issuer"].rstrip("/")
        if not _https(data["issuer"]):
            raise HTTPException(400, "Die Adresse des Anmelde-Dienstes muss mit https:// beginnen")
        discovery(data["issuer"])   # gleich prüfen: Tippfehler fallen beim Speichern auf, nicht beim ersten Anmelden
    if data.get("label") and len(data["label"]) > 40:
        raise HTTPException(400, "Name des Knopfs: höchstens 40 Zeichen")
    with connect() as con:
        old_issuer = settings(con)["issuer"]
        if data.pop("clear_secret", None):
            set_setting(con, "oidc_client_secret", "")
        if data.get("client_secret"):
            set_setting(con, "oidc_client_secret", security.encrypt(data["client_secret"]))
        data.pop("client_secret", None)
        for k, v in data.items():
            set_setting(con, f"oidc_{k}", v or "")
        if "issuer" in data and data["issuer"] != old_issuer:
            # Anderer Anmelde-Dienst: alte Verknüpfungen gelten nicht mehr
            con.execute("UPDATE users SET oidc_sub=NULL")
        return _settings_out(con, request)


# ---------- Ablauf ----------

@router.get("/auth/oidc/info")
def oidc_info():
    """Für die Anmeldeseite (ohne Anmeldung): gibt es den Knopf und wie heißt er."""
    with connect() as con:
        s = settings(con)
        return {"enabled": enabled(s), "label": s["label"] if enabled(s) else None}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


@router.get("/auth/oidc/start")
def oidc_start(request: Request, mode: str = "login", challenge: Optional[str] = None):
    """Zum Anmelde-Dienst weiterleiten. mode: login (Web), link (Konto verknüpfen, nur angemeldet), app (iPhone-App,
    mit challenge = base64url(sha256(Prüfwert)))."""
    if mode not in ("login", "link", "app"):
        raise HTTPException(400, "Unbekannter Modus")
    if mode == "app" and not (challenge and 40 <= len(challenge) <= 64):
        raise HTTPException(400, "Prüfwert fehlt")
    with connect() as con:
        s = settings(con)
        if not enabled(s):
            raise HTTPException(404, "Anmeldung über einen Anmelde-Dienst ist nicht eingerichtet")
        user_id = None
        if mode == "link" and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "Verknüpfen nur aus Papigator heraus")
        if mode == "link":
            token = request.cookies.get("papigator_token") or ""
            h = request.headers.get("authorization") or ""
            if h.lower().startswith("bearer "):
                token = h[7:].strip()
            u = auth.user_for_token(con, token) if token else None
            if not u or u.id == 0:
                raise HTTPException(401, "Zum Verknüpfen erst anmelden")
            user_id = u.id
        d = discovery(s["issuer"])
        state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        con.execute(f"DELETE FROM oidc_pending WHERE created_at < datetime('now', '-{PENDING_MINUTES} minutes')")
        con.execute("INSERT INTO oidc_pending(state, nonce, verifier, mode, user_id, challenge) VALUES (?,?,?,?,?,?)",
                    (state, nonce, verifier, mode, user_id, challenge if mode == "app" else None))
        params = {"response_type": "code", "client_id": s["client_id"], "redirect_uri": redirect_uri(con, request),
                  "scope": "openid", "state": state, "nonce": nonce,
                  "code_challenge": _challenge(verifier), "code_challenge_method": "S256"}
    sep = "&" if "?" in d["authorization_endpoint"] else "?"
    resp = RedirectResponse(d["authorization_endpoint"] + sep + urlencode(params), status_code=302)
    # state an diesen Browser binden: ein fremder Rücksprung (Link mit code+state eines Angreifers) zählt nicht
    resp.set_cookie(STATE_COOKIE, state, max_age=PENDING_MINUTES * 60, httponly=True, samesite="lax",
                    secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https",
                    path="/auth/oidc/")
    return resp


def _claims(id_token: str) -> dict:
    try:
        part = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        raise HTTPException(502, "Der Anmelde-Dienst hat kein lesbares ID-Token geliefert")


def _sub_from_code(con, request: Request, s: dict, code: str, pending) -> str:
    d = discovery(s["issuer"])
    try:
        r = httpx.post(d["token_endpoint"], timeout=15, auth=(s["client_id"], s["secret"]), data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(con, request),
            "code_verifier": pending["verifier"], "client_id": s["client_id"]})
        r.raise_for_status()
        tok = r.json()
    except Exception as e:
        log.warning("OIDC: Token-Abruf fehlgeschlagen (%s)", type(e).__name__)
        raise HTTPException(502, "Der Anmelde-Dienst hat die Anmeldung nicht bestätigt")
    c = _claims(tok.get("id_token") or "")
    aud = c.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if (str(c.get("iss", "")).rstrip("/") != d["issuer"].rstrip("/") or s["client_id"] not in auds
            or not isinstance(c.get("exp"), (int, float)) or c["exp"] < time.time() - 60
            or c.get("nonce") != pending["nonce"] or not c.get("sub")):
        log.warning("OIDC: ID-Token abgelehnt (Aussteller, Empfänger, Ablauf oder nonce passen nicht)")
        raise HTTPException(502, "Die Antwort des Anmelde-Dienstes passt nicht zu dieser Anmeldung")
    return f"{d['issuer'].rstrip('/')}|{c['sub']}"


def _back(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=302)


@router.get("/auth/oidc/callback")
def oidc_callback(request: Request, state: str = "", code: str = "", error: Optional[str] = None):
    with connect() as con:
        bound = bool(state) and secrets.compare_digest(request.cookies.get(STATE_COOKIE, "").encode(), state.encode())
        pending = con.execute(f"SELECT * FROM oidc_pending WHERE state=? AND created_at >= datetime('now', "
                              f"'-{PENDING_MINUTES} minutes')", (state,)).fetchone() if bound else None
        if pending:
            con.execute("DELETE FROM oidc_pending WHERE state=?", (state,))   # nur einmal benutzbar
        mode = pending["mode"] if pending else "login"
        fail = (f"{APP_SCHEME}://oidc?error=" if mode == "app" else
                "/app/#settings?oidc=" if mode == "link" else "/app/#login?oidc=")
        if not pending:
            return _back(fail + "expired")
        if error or not code:
            return _back(fail + "cancelled")
        s = settings(con)
        if not enabled(s):
            return _back(fail + "off")
        try:
            sub = _sub_from_code(con, request, s, code, pending)
        except HTTPException:
            return _back(fail + "failed")
        if mode == "link":
            other = con.execute("SELECT id FROM users WHERE oidc_sub=? AND id<>?", (sub, pending["user_id"])).fetchone()
            if other:
                return _back(fail + "taken")
            con.execute("UPDATE users SET oidc_sub=? WHERE id=?", (sub, pending["user_id"]))
            return _back("/app/#settings?oidc=linked")
        row = con.execute("SELECT id FROM users WHERE oidc_sub=?", (sub,)).fetchone()
        if not row:
            return _back(fail + "unknown")
        if mode == "app":
            one = secrets.token_urlsafe(32)
            con.execute(f"DELETE FROM oidc_codes WHERE created_at < datetime('now', '-{CODE_SECONDS} seconds')")
            con.execute("INSERT INTO oidc_codes(code, user_id, challenge) VALUES (?,?,?)",
                        (security.token_hash(one), row["id"], pending["challenge"]))
            return _back(f"{APP_SCHEME}://oidc?code={one}")
        from .main import client_ip, is_https   # späte Bindung: main bindet diesen Router ein
        token = auth.new_session(con, row["id"], "Web (Anmelde-Dienst)", client_ip(request))
    resp = _back("/app/")
    resp.set_cookie("papigator_token", token, max_age=365 * 86400, httponly=True, samesite="lax", secure=is_https(request))
    return resp


class ExchangeIn(BaseModel):
    code: str
    verifier: str
    label: Optional[str] = "iPhone"


@router.post("/auth/oidc/exchange")
def oidc_exchange(body: ExchangeIn, request: Request):
    """App: Einmal-Code aus dem Rücksprung + Prüfwert → Token (wie /auth/login)."""
    with connect() as con:
        row = con.execute(f"SELECT * FROM oidc_codes WHERE code=? AND created_at >= datetime('now', "
                          f"'-{CODE_SECONDS} seconds')", (security.token_hash(body.code),)).fetchone()
        con.execute("DELETE FROM oidc_codes WHERE code=?", (security.token_hash(body.code),))
        if not row or not secrets.compare_digest(row["challenge"].encode(), _challenge(body.verifier).encode()):
            raise HTTPException(401, "Anmeldung abgelaufen – bitte noch einmal")
        from .main import client_ip
        token = auth.new_session(con, row["user_id"], (body.label or "iPhone")[:60], client_ip(request))
    return {"token": token}


@router.delete("/auth/oidc/link", status_code=204)
def oidc_unlink(user: User = Depends(current_user)):
    with connect() as con:
        con.execute("UPDATE users SET oidc_sub=NULL WHERE id=?", (user.id,))
