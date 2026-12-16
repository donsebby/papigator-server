"""Anmeldesperre ohne Aussperren (15.12.2026, app/attempts.py, auth.login_locked): wachsende Wartezeit je IP und Konto,
Grenze je IP über alle Namen, Grenze je Konto über alle IPs nur für unbekannte IPs. Alle Daten erfunden."""
from fastapi.testclient import TestClient

from app import attempts, auth
from app.db import connect
from app.main import app
from conftest import PASSWORD


def _client(ip):
    return TestClient(app, client=(ip, 40000))


def _login(c, user="alex", pw="falsch"):
    return c.post("/auth/login", json={"username": user, "password": pw})


def _age(seconds, prefix=""):
    """Alle Fehlversuche (mit Schlüssel-Anfang `prefix`) um `seconds` in die Vergangenheit schieben."""
    with connect() as con:
        con.execute("UPDATE login_attempts SET at = datetime(at, ?) WHERE key LIKE ?", (f"-{seconds} seconds", prefix + "%"))


def test_delay_grows_and_is_capped():
    assert [attempts.delay_for(n) for n in range(4)] == [0, 0, 0, 0]
    assert [attempts.delay_for(n) for n in (5, 6, 7, 8)] == [60, 120, 240, 480]
    assert attempts.delay_for(11) == 3600 and attempts.delay_for(500) == 3600


def test_backoff_per_ip_and_account(admin):
    a = _client("192.0.2.10")
    for _ in range(5):
        assert _login(a).status_code == 401
    r = _login(a, pw=PASSWORD)
    assert r.status_code == 429 and "1 Minute" in r.json()["detail"]
    _age(61)
    assert _login(a).status_code == 401          # nach einer Minute ein weiterer Versuch …
    r = _login(a, pw=PASSWORD)
    assert r.status_code == 429 and "2 Minute" in r.json()["detail"]   # … dann zwei Minuten
    _age(121)
    assert _login(a, pw=PASSWORD).status_code == 200


def test_stranger_cannot_lock_out_owner(admin):
    """Fünf Fehlversuche einer fremden IP sperren nur diese IP – vorher war das Konto zehn Minuten für alle gesperrt."""
    attacker = _client("192.0.2.66")
    for _ in range(8):
        _login(attacker)
    assert _login(attacker, pw=PASSWORD).status_code == 429
    assert _login(_client("192.0.2.20"), pw=PASSWORD).status_code == 200


def test_distributed_guessing_capped_but_known_devices_get_in(admin):
    """Verteiltes Raten (auch Zwei-Faktor-Codes): höchstens LOGIN_USER_LIMIT Fehlversuche je Konto und Tag von IPs,
    die das Konto nicht kennen. Eine IP mit früherer Anmeldung (Sitzung) kommt weiter hinein."""
    home = _client("192.0.2.30")
    assert _login(home, pw=PASSWORD).status_code == 200      # Sitzung von dieser IP
    for i in range(auth.LOGIN_USER_LIMIT):
        _login(_client(f"198.51.100.{i + 1}"))
    assert _login(_client("203.0.113.200"), pw=PASSWORD).status_code == 429
    assert _login(home, pw=PASSWORD).status_code == 200
    _age(24 * 3600 + 60)
    assert _login(_client("203.0.113.200"), pw=PASSWORD).status_code == 200


def test_trying_many_names_from_one_ip_is_limited(admin, sam):
    spray = _client("192.0.2.77")
    for i in range(auth.LOGIN_IP_LIMIT):
        _login(spray, user=f"name{i}")
    assert _login(spray, user="sam", pw=PASSWORD).status_code == 429
    assert _login(_client("192.0.2.78"), user="sam", pw=PASSWORD).status_code == 200
    _age(auth.LOGIN_IP_WINDOW_MIN * 60 + 5)
    assert _login(spray, user="sam", pw=PASSWORD).status_code == 200


def test_success_resets_only_own_counter(admin, sam):
    c = _client("192.0.2.40")
    for _ in range(3):
        _login(c, user="sam")
    for _ in range(3):
        _login(c, user="alex")
    assert _login(c, user="alex", pw=PASSWORD).status_code == 200
    with connect() as con:
        keys = [r["key"] for r in con.execute("SELECT key FROM login_attempts")]
    assert "pair:192.0.2.40|alex" not in keys
    assert keys.count("pair:192.0.2.40|sam") == 3 and keys.count("ip:192.0.2.40") == 6


def test_share_unlock_no_longer_erases_login_history(client, admin):
    """Früher löschte jeder Passwort-Link-Versuch alle Zähler älter als 15 Minuten – auch die der Anmeldung."""
    for _ in range(6):
        _login(_client("192.0.2.50"))
    _age(20 * 60)
    doc = admin.upload("Text", "Zähler").json()
    link = admin.post("/links", json={"kind": "doc", "target": doc["id"], "password": "richtig123"}).json()
    client.post("/s/" + link["url"].split("/s/")[1] + "/unlock", data={"password": "falsch"})
    with connect() as con:
        n = con.execute("SELECT COUNT(*) FROM login_attempts WHERE key='pair:192.0.2.50|alex'").fetchone()[0]
    assert n == 5            # der sechste kam schon nicht mehr durch (Wartezeit) und zählt nicht


def test_password_reset_clears_account_counters(admin):
    for i in range(4):
        _login(_client(f"192.0.2.{90 + i}"))
    with connect() as con:
        auth.clear_user_attempts(con, "Alex")
        left = [r["key"] for r in con.execute("SELECT key FROM login_attempts")]
    assert all(not k.startswith(("pair:", "user:")) for k in left) and left.count("ip:192.0.2.90") == 1


def test_wrong_two_factor_codes_count_towards_account_limit(admin):
    """Falsche Codes zählen wie falsche Passwörter – also auch für die Grenze je Konto über alle IPs."""
    with connect() as con:
        attempts.add(con, *[f"user:alex"] * auth.LOGIN_USER_LIMIT)
    assert _login(_client("203.0.113.9"), pw=PASSWORD).status_code == 429


def test_admin_reset_and_own_password_change_clear_counters(admin, sam):
    """Prüf-Agent 15.12.2026: Nach einem Passwort-Reset durch den Admin bekam sam von seinem Gerät 429 – das Raten
    von vorher zählte weiter, und die frühere Sitzung (bekannte IP) war mit dem Reset gelöscht."""
    for i in range(auth.LOGIN_USER_LIMIT):
        _login(_client(f"198.51.100.{i + 1}"), user="sam")
    assert _login(_client("192.0.2.140"), user="sam", pw=PASSWORD).status_code == 429
    assert admin.patch(f"/users/{sam.id}", json={"password": "ganz-neues-pw-1"}).status_code == 200
    assert _login(_client("192.0.2.140"), user="sam", pw="ganz-neues-pw-1").status_code == 200


def test_long_usernames_rejected_and_wait_text():
    from app.main import app as _app
    c = TestClient(_app)
    assert c.post("/auth/login", json={"username": "x" * 5000, "password": "y"}).status_code == 422
    assert attempts.wait_text(30) == "1 Minute(n)" and attempts.wait_text(3600) == "60 Minute(n)"
    assert attempts.wait_text(24 * 3600) == "24 Stunde(n)"
