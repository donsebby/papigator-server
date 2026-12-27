"""Zwei-Faktor-Anmeldung (14.12.2026): TOTP aus einer Authentifizierungs-App, Wiederherstellungscodes, Admin-Reset."""
import time

import pytest

from app import twofactor
from app.db import connect
from conftest import PASSWORD, login


def _login(client, code=None, username="sam", password=PASSWORD):
    body = {"username": username, "password": password, "label": "Test"}
    if code is not None:
        body["code"] = code
    r = client.post("/auth/login", json=body)
    client.cookies.clear()
    return r


def _enable(api):
    r = api.post("/auth/2fa/setup", json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    setup = r.json()
    assert setup["uri"].startswith("otpauth://totp/Papigator:sam?secret=") and setup["qr"].startswith("data:image/svg+xml")
    code = twofactor.code_at(setup["secret"], int(time.time() // 30))
    r = api.post("/auth/2fa/enable", json={"code": code})
    assert r.status_code == 200, r.text
    return setup["secret"], r.json()["recovery_codes"]


def _step_code(secret, offset=0):
    return twofactor.code_at(secret, int(time.time() // 30) + offset)


def test_rfc6238_reference_vector():
    """RFC 6238, Anhang B (SHA-1, Zeit 59 s): 94287082 – die letzten sechs Stellen."""
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()   # Testgeheimnis aus RFC 6238
    assert twofactor.code_at(secret, 59 // 30) == "287082"
    assert twofactor.match_step(secret, "287 082", now=59) == 1
    assert twofactor.match_step(secret, "287082", last_step=1, now=59) is None        # schon benutzt


def test_enable_then_login_needs_code(client, sam):
    assert sam.get("/auth/2fa").json() == {"enabled": False, "recovery_left": 0}
    secret, codes = _enable(sam)
    assert len(codes) == 10 and len(set(codes)) == 10
    assert sam.get("/auth/2fa").json() == {"enabled": True, "recovery_left": 10}
    assert sam.get("/auth/me").json()["two_factor"] is True
    r = _login(client)
    assert r.status_code == 403 and r.headers["x-papigator-2fa"] == "required" and "1.0.4" in r.json()["detail"]
    r = _login(client, "000000" if _step_code(secret) != "000000" else "111111")
    assert r.status_code == 403 and r.json()["detail"] == "Code falsch oder abgelaufen"
    assert _login(client, password="falsch", code=_step_code(secret)).status_code == 401
    code = _step_code(secret)
    with connect() as con:                                       # nach dem Einschalten benutzter Schritt: frei machen
        con.execute("UPDATE users SET totp_last=0 WHERE username='sam'")
    r = _login(client, code)
    assert r.status_code == 200 and r.json()["token"]
    assert _login(client, code).status_code == 403                # derselbe Code gilt nur einmal


def test_secret_stored_encrypted_and_never_returned(sam):
    secret, codes = _enable(sam)
    with connect() as con:
        row = con.execute("SELECT totp_secret, totp_pending FROM users WHERE username='sam'").fetchone()
        hashes = [r[0] for r in con.execute("SELECT code_hash FROM totp_recovery")]
    assert row["totp_secret"].startswith("enc:v1:") and secret not in row["totp_secret"] and row["totp_pending"] is None
    assert not any(c.replace("-", "") in h for c in codes for h in hashes)
    assert secret not in sam.get("/auth/2fa").text and secret not in sam.get("/auth/me").text


def test_recovery_code_works_once(client, sam):
    _, codes = _enable(sam)
    assert _login(client, codes[0].upper()).status_code == 200    # Groß/klein und Bindestriche egal
    assert _login(client, codes[0]).status_code == 403
    assert sam.get("/auth/2fa").json()["recovery_left"] == 9
    new = sam.post("/auth/2fa/recovery", json={"password": PASSWORD}).json()["recovery_codes"]
    assert _login(client, codes[1]).status_code == 403            # alte gelten nicht mehr
    assert _login(client, new[0]).status_code == 200


def test_wrong_codes_lock_like_wrong_passwords(client, sam):
    secret, _ = _enable(sam)
    bad = next(c for c in ("000000", "111111", "222222") if c not in {_step_code(secret, o) for o in (-1, 0, 1)})
    for _ in range(5):
        assert _login(client, bad).status_code == 403
    assert _login(client, _step_code(secret)).status_code == 429


def test_setup_needs_password_and_enable_needs_valid_code(sam):
    assert sam.post("/auth/2fa/setup", json={"password": "falsch"}).status_code == 403
    assert sam.post("/auth/2fa/enable", json={"code": "123456"}).status_code == 400   # noch kein QR-Code
    sam.post("/auth/2fa/setup", json={"password": PASSWORD})
    assert sam.post("/auth/2fa/enable", json={"code": "12"}).status_code == 400
    assert sam.get("/auth/2fa").json()["enabled"] is False
    _enable(sam)
    assert sam.post("/auth/2fa/setup", json={"password": PASSWORD}).status_code == 409


def test_disable_needs_password_and_code(client, sam):
    secret, codes = _enable(sam)
    assert sam.post("/auth/2fa/disable", json={"password": "falsch", "code": codes[0]}).status_code == 403
    assert sam.post("/auth/2fa/disable", json={"password": PASSWORD, "code": "000000x"}).status_code == 400
    assert sam.post("/auth/2fa/disable", json={"password": PASSWORD, "code": codes[0]}).json() == {"enabled": False}
    assert _login(client).status_code == 200
    with connect() as con:
        assert con.execute("SELECT COUNT(*) FROM totp_recovery").fetchone()[0] == 0


def test_admin_reset(client, admin, sam):
    _enable(sam)
    sam_id = sam.user["id"]
    assert [u["two_factor"] for u in admin.get("/users").json() if u["id"] == sam_id] == [True]
    assert all(u["two_factor"] is False for u in sam.get("/users").json())      # Nicht-Admins sehen es nicht
    assert admin.delete(f"/users/{sam_id}/2fa").status_code == 204
    assert _login(client).status_code == 200
    assert admin.delete("/users/999/2fa").status_code == 404


def test_other_users_unaffected(client, admin, sam):
    _enable(sam)
    r = client.post("/auth/login", json={"username": "alex", "password": PASSWORD})
    assert r.status_code == 200


@pytest.mark.parametrize("path,body", [("/auth/2fa/setup", {"password": PASSWORD}), ("/auth/2fa/enable", {"code": "1"}),
                                       ("/auth/2fa/disable", {"password": PASSWORD, "code": "1"}),
                                       ("/auth/2fa/recovery", {"password": PASSWORD})])
def test_needs_login(client, path, body):
    client.cookies.clear()
    assert client.post(path, json=body).status_code == 401


def test_bootstrap_token_has_no_account(client):
    h = {"Authorization": "Bearer boot-token-for-tests"}
    assert client.get("/auth/2fa", headers=h).status_code == 400
    assert client.post("/auth/2fa/setup", json={"password": "x"}, headers=h).status_code == 400


def test_unreadable_secret_still_allows_recovery_codes(client, sam):
    """Sicherung auf einem neuen Server mit anderem Hauptschlüssel: das TOTP-Geheimnis ist nicht mehr lesbar. Kein
    Absturz (500), ein App-Code passt nicht mehr, ein Wiederherstellungscode schon."""
    secret, codes = _enable(sam)
    with connect() as con:
        con.execute("UPDATE users SET totp_secret='enc:v1:kaputt' WHERE username='sam'")
    assert _login(client, _step_code(secret)).status_code == 403
    assert _login(client, codes[0]).status_code == 200


def test_basic_security_headers(client):
    """Grundschutz auf der Web-App und der API (14.12.2026); Freigabe-Seiten behalten ihre strengeren Werte."""
    for path in ("/app/", "/app/app.js", "/ping"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff", path
        assert h["x-frame-options"] == "SAMEORIGIN", path
        assert h["referrer-policy"] == "same-origin", path
    assert client.get("/app/mascot.png").headers["content-type"] == "image/png"


def test_enable_logs_out_other_devices(client, sam, admin):
    """Einschalten meldet andere Geräte ab (die ohne Code angemeldet waren) – dieses bleibt, andere Konten auch."""
    other = login(client, "sam")
    assert other.get("/auth/me").status_code == 200
    _enable(sam)
    assert other.get("/auth/me").status_code == 401
    assert sam.get("/auth/me").status_code == 200
    assert admin.get("/auth/me").status_code == 200
