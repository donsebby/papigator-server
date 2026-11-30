"""Anmeldung über einen Anmelde-Dienst (OIDC, 30.11.2026) – mit einem erfundenen Anmelde-Dienst (httpx gefälscht).
Kern: nie über Namen zuordnen, nur verknüpfte Konten; state an den Browser gebunden; App nur mit Prüfwert."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app import oidc
from app.db import connect
from app.main import app

ISS = "https://idp.example"


def _jwt(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


class FakeIdp:
    def __init__(self):
        self.sub, self.nonce_override, self.iss, self.aud, self.fail = "u-123", None, ISS, "papigator", False
        self.nonces, self.posts = {}, []

    def get(self, url, **kw):
        assert url == ISS + "/.well-known/openid-configuration"
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "issuer": ISS, "authorization_endpoint": ISS + "/authorize", "token_endpoint": ISS + "/token"})

    def post(self, url, data=None, auth=None, **kw):
        self.posts.append((url, data, auth))
        if self.fail:
            return httpx.Response(400, request=httpx.Request("POST", url), json={"error": "invalid_grant"})
        nonce = self.nonce_override or self.nonces[data["code"]]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"id_token": _jwt(
            {"iss": self.iss, "aud": self.aud, "sub": self.sub, "nonce": nonce, "exp": time.time() + 300})})


@pytest.fixture
def idp(monkeypatch, admin):
    f = FakeIdp()
    monkeypatch.setattr(oidc.httpx, "get", f.get)
    monkeypatch.setattr(oidc.httpx, "post", f.post)
    r = admin.patch("/settings/oidc", json={"issuer": ISS + "/", "client_id": "papigator", "client_secret": "geheim",
                                            "label": "Pocket ID"})
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] and r.json()["has_secret"] and r.json()["redirect_uri"].endswith("/auth/oidc/callback")
    return f


def _authorize(c: TestClient, idp: FakeIdp, path: str, headers=None) -> str:
    """start aufrufen, beim Anmelde-Dienst „anmelden“ (Code ausgeben) → callback-URL."""
    r = c.get(path, follow_redirects=False, headers=headers or {})
    assert r.status_code == 302, r.text
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["scope"] == ["openid"] and q["client_id"] == ["papigator"]
    code = "code-" + q["state"][0][:8]
    idp.nonces[code] = q["nonce"][0]
    return f"/auth/oidc/callback?state={q['state'][0]}&code={code}"


def _link(admin, idp):
    c = TestClient(app)
    c.cookies.set("papigator_token", admin.token)
    r = c.get(_authorize(c, idp, "/auth/oidc/start?mode=link"), follow_redirects=False)
    assert r.headers["location"] == "/app/#settings?oidc=linked"


def test_info_off_until_configured_and_admin_only(client, admin, sam):
    assert client.get("/auth/oidc/info").json() == {"enabled": False, "label": None}
    assert client.get("/auth/oidc/start", follow_redirects=False).status_code == 404
    assert sam.get("/settings/oidc").status_code == 403
    assert sam.patch("/settings/oidc", json={"issuer": ISS}).status_code == 403
    assert admin.patch("/settings/oidc", json={"issuer": "http://idp.example"}).status_code == 400   # nur https


def test_secret_stored_encrypted(idp, admin):
    with connect() as con:
        raw = con.execute("SELECT value FROM settings WHERE key='oidc_client_secret'").fetchone()[0]
    assert "geheim" not in raw and raw.startswith("enc:")
    assert "geheim" not in json.dumps(admin.get("/settings/oidc").json())


def test_unlinked_account_cannot_log_in_even_with_same_name(idp, client, admin):
    idp.sub = "alex"   # gleicher Name wie das Papigator-Konto: zählt nicht
    c = TestClient(app)
    r = c.get(_authorize(c, idp, "/auth/oidc/start"), follow_redirects=False)
    assert r.headers["location"] == "/app/#login?oidc=unknown" and "papigator_token" not in r.cookies


def test_link_then_login_and_unlink(idp, admin):
    assert TestClient(app).get("/auth/oidc/info").json() == {"enabled": True, "label": "Pocket ID"}
    _link(admin, idp)
    assert admin.get("/auth/me").json()["oidc_linked"] is True
    assert idp.posts[-1][2] == ("papigator", "geheim") and idp.posts[-1][1]["code_verifier"]
    c = TestClient(app)
    r = c.get(_authorize(c, idp, "/auth/oidc/start"), follow_redirects=False)
    assert r.headers["location"] == "/app/" and r.cookies.get("papigator_token")
    assert c.get("/auth/me").json()["username"] == "alex"
    # Der Code ist verbraucht: noch einmal derselbe Rücksprung zählt nicht
    assert admin.delete("/auth/oidc/link").status_code == 204
    c2 = TestClient(app)
    r = c2.get(_authorize(c2, idp, "/auth/oidc/start"), follow_redirects=False)
    assert r.headers["location"] == "/app/#login?oidc=unknown"


def test_same_identity_cannot_link_two_accounts(idp, admin, sam):
    _link(admin, idp)
    c = TestClient(app)
    c.cookies.set("papigator_token", sam.token)
    r = c.get(_authorize(c, idp, "/auth/oidc/start?mode=link"), follow_redirects=False)
    assert r.headers["location"] == "/app/#settings?oidc=taken"


def test_link_needs_login_and_same_origin(idp):
    c = TestClient(app)
    assert c.get("/auth/oidc/start?mode=link", follow_redirects=False).status_code == 401
    assert c.get("/auth/oidc/start?mode=link", follow_redirects=False,
                 headers={"sec-fetch-site": "cross-site"}).status_code == 403


def test_foreign_callback_and_bad_tokens_are_rejected(idp, admin):
    _link(admin, idp)
    attacker = TestClient(app)
    url = _authorize(attacker, idp, "/auth/oidc/start")
    victim = TestClient(app)   # anderer Browser, ohne state-Cookie
    r = victim.get(url, follow_redirects=False)
    assert r.headers["location"] == "/app/#login?oidc=expired" and "papigator_token" not in r.cookies
    for attr, val in (("nonce_override", "falsch"), ("iss", "https://evil.example"), ("aud", "andere-app")):
        c = TestClient(app)
        url = _authorize(c, idp, "/auth/oidc/start")
        setattr(idp, attr, val)
        r = c.get(url, follow_redirects=False)
        assert r.headers["location"] == "/app/#login?oidc=failed", attr
        idp.nonce_override, idp.iss, idp.aud = None, ISS, "papigator"
    idp.fail = True
    c = TestClient(app)
    assert c.get(_authorize(c, idp, "/auth/oidc/start"), follow_redirects=False).headers["location"] == "/app/#login?oidc=failed"


def test_app_flow_needs_verifier(idp, admin):
    _link(admin, idp)
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    c = TestClient(app)
    r = c.get(_authorize(c, idp, f"/auth/oidc/start?mode=app&challenge={challenge}"), follow_redirects=False)
    loc = r.headers["location"]
    assert loc.startswith("papigator://oidc?code=")
    code = parse_qs(urlsplit(loc).query)["code"][0]
    assert c.post("/auth/oidc/exchange", json={"code": code, "verifier": "w" * 50}).status_code == 401
    # Falscher Prüfwert verbraucht den Code
    c = TestClient(app)
    r = c.get(_authorize(c, idp, f"/auth/oidc/start?mode=app&challenge={challenge}"), follow_redirects=False)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    r = c.post("/auth/oidc/exchange", json={"code": code, "verifier": verifier, "label": "iPhone Test"})
    assert r.status_code == 200
    token = r.json()["token"]
    assert c.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["username"] == "alex"
    assert c.post("/auth/oidc/exchange", json={"code": code, "verifier": verifier}).status_code == 401   # nur einmal
    assert TestClient(app).get("/auth/oidc/start?mode=app", follow_redirects=False).status_code == 400


def test_new_issuer_drops_links(idp, admin, monkeypatch):
    _link(admin, idp)
    monkeypatch.setattr(oidc, "discovery", lambda issuer: {"issuer": issuer})
    admin.patch("/settings/oidc", json={"issuer": "https://anderer.example"})
    assert admin.get("/auth/me").json()["oidc_linked"] is False
