"""Härtungen aus der Sicherheits-Durchsicht vom 14.12.2026 (Anmeldung, Kopfzeilen, Vergleiche, Setup-Token)."""
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import auth, clientip, config, share_app
from conftest import PASSWORD


def test_csrf_check_not_skipped_by_non_bearer_authorization(client, admin):
    """Nur ein echter Bearer-Token (App) nimmt eine Anfrage vom Herkunfts-Check aus – ein Basic-Header vom
    Reverse-Proxy samt Anmelde-Cookie nicht."""
    assert client.post("/auth/login", json={"username": "alex", "password": PASSWORD, "label": "Web"}).status_code == 200
    assert "papigator_token" in client.cookies
    h = {"Sec-Fetch-Site": "cross-site", "Authorization": "Basic eDp5"}
    assert client.patch("/auth/me", json={"display_name": "Böse"}, headers=h).status_code == 403
    assert client.patch("/auth/me", json={"display_name": "Gut"}, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_forwarded_for_uses_every_header_line(monkeypatch):
    """Hängt ein Proxy eine zweite X-Forwarded-For-Zeile an, zählt sie mit – sonst gewänne die vom Client gefälschte."""
    monkeypatch.setattr(config, "TRUSTED_PROXIES", "127.0.0.1/32,10.0.0.0/8")
    scope = {"type": "http", "client": ("127.0.0.1", 1), "headers": [
        (b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"203.0.113.9")]}
    assert clientip.client_ip(Request(scope)) == "203.0.113.9"


def test_odd_tokens_are_401_not_500(admin):
    """Nicht-ASCII im Token (Starlette liest Kopfzeilen als latin-1) ließ compare_digest mit TypeError abbrechen."""
    import pytest
    from fastapi import HTTPException
    for kw in ({"authorization": "Bearer äöü"}, {"papigator_token": "\u00e4\u00ff"}):
        with pytest.raises(HTTPException) as e:
            auth.current_user(**{"authorization": None, "papigator_token": None, **kw})
        assert e.value.status_code == 401


def test_unknown_user_costs_a_password_check(client, monkeypatch):
    """Unbekannter Name: trotzdem ein bcrypt-Vergleich – die Antwortzeit verrät nicht, welche Konten es gibt."""
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda pw, h: calls.append(h) or real(pw, h))
    r = client.post("/auth/login", json={"username": "gibtsnicht", "password": "x" * 10, "label": "t"})
    assert r.status_code == 401 and calls == [auth._DUMMY_HASH]


def test_short_setup_token_refused_during_setup(client, monkeypatch):
    """Solange es kein Konto gibt, gilt das Setup-Token nur mit mindestens 16 Zeichen (sonst erratbar)."""
    monkeypatch.setattr(config, "API_TOKEN", "1234")
    r = client.get("/auth/me", headers={"Authorization": "Bearer 1234"})
    assert r.status_code == 401 and "zu kurz" in r.json()["detail"]
    monkeypatch.setattr(config, "API_TOKEN", "lang-genug-und-zufaellig")
    assert client.get("/auth/me", headers={"Authorization": "Bearer lang-genug-und-zufaellig"}).status_code == 200


def test_share_service_sends_basic_headers():
    c = TestClient(share_app.app)
    for path in ("/s/_/ping", "/gibtsnicht"):
        h = c.get(path).headers
        assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY", path


def test_admins_need_old_password_and_cannot_strip_own_2fa(admin, make_user):
    """Eine fremde, offene Admin-Sitzung darf weder das eigene Passwort ohne das alte ändern noch die eigene
    Zwei-Faktor-Anmeldung ohne Code abschalten – sonst sperrt sie den Besitzer aus."""
    r = admin.patch("/auth/me", json={"password": "neues-passwort-1"})
    assert r.status_code == 403
    assert admin.patch("/auth/me", json={"password": "neues-passwort-1", "current_password": PASSWORD}).status_code == 200
    assert admin.patch(f"/users/{admin.user['id']}", json={"password": "noch-eins-123"}).status_code == 400
    assert admin.delete(f"/users/{admin.user['id']}/2fa").status_code == 400
    sam = make_user("sam")
    assert admin.patch(f"/users/{sam.user['id']}", json={"password": PASSWORD + "-neu"}).status_code == 200


def test_cli_turns_off_2fa(make_user, capsys):
    from app import twofactor
    from app.db import connect
    sam = make_user("sam")
    with connect() as con:
        con.execute("UPDATE users SET totp_secret='enc:v1:x' WHERE id=?", (sam.user["id"],))
    assert twofactor._cli(["off", "sam"]) == 0
    with connect() as con:
        assert con.execute("SELECT totp_secret FROM users WHERE id=?", (sam.user["id"],)).fetchone()[0] is None
    assert twofactor._cli(["off", "gibtsnicht"]) == 1 and twofactor._cli([]) == 2


def test_new_usernames_are_normalised_and_unique_ignoring_case(admin):
    """„KAI“ mit Kelvin-Zeichen (sieht aus wie kai) oder Steuerzeichen: abgelehnt – sonst bekäme der neue Name den
    Scanner-Ordner eines anderen bzw. hielte den Eingang an. Umlaute bleiben erlaubt."""
    pw = "geheim-12345"
    assert admin.post("/users", json={"username": "kai", "password": pw}).status_code in (200, 201)
    assert admin.post("/users", json={"username": "KAI", "password": pw}).status_code == 400
    assert admin.post("/users", json={"username": "KAI", "password": pw}).status_code == 409
    assert admin.post("/users", json={"username": "x\u0000y", "password": pw}).status_code == 400
    assert admin.post("/users", json={"username": "a\\b", "password": pw}).status_code == 400
    assert admin.post("/users", json={"username": "jörg", "password": pw}).status_code in (200, 201)
    assert admin.post("/users", json={"username": "JÖRG", "password": pw}).status_code == 409


def test_inbox_folder_goes_to_the_older_account():
    from app import inbox
    from app.db import connect
    with connect() as con:
        con.execute("INSERT INTO users(id, username, display_name, password_hash) VALUES (50, 'jörg', 'Jörg', 'x')")
        con.execute("INSERT INTO users(id, username, display_name, password_hash) VALUES (51, 'JÖRG', 'Neu', 'x')")
        assert inbox._users(con)["jörg"] == 50


def test_cli_sets_password_for_a_locked_out_admin(client, make_user):
    """Einziger Admin hat das Passwort vergessen: auf dem Server `python -m app.auth password <name>`."""
    from app import auth
    sam = make_user("sam")
    assert auth._cli(["password", "sam"], read=lambda _: "kurz") == 2
    answers = iter(["neues-passwort-1", "anders-passwort"])
    assert auth._cli(["password", "sam"], read=lambda _: next(answers)) == 2
    assert auth._cli(["password", "sam"], read=lambda _: "neues-passwort-1") == 0
    assert sam.get("/auth/me").status_code == 401                     # alte Geräte abgemeldet
    r = client.post("/auth/login", json={"username": "sam", "password": "neues-passwort-1"})
    assert r.status_code == 200 and r.json()["token"]
    assert auth._cli(["password", "gibtsnicht"], read=lambda _: "x") == 1 and auth._cli([]) == 2
