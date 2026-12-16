"""Nutzer, Sessions, Partner-Freigaben."""
import secrets
from dataclasses import dataclass
from typing import Optional

import bcrypt
from fastapi import Cookie, Depends, Header, HTTPException

from . import config, security
from .db import connect

# Anmeldungen, die so lange nicht benutzt wurden, verfallen (verlorenes Gerät, alter Browser)
SESSION_IDLE_DAYS = 90


@dataclass
class User:
    id: int
    username: str
    display_name: str
    is_admin: bool
    show_partner_in_overview: bool

    @classmethod
    def from_row(cls, r) -> "User":
        return cls(r["id"], r["username"], r["display_name"], bool(r["is_admin"]),
                   bool(r["show_partner_in_overview"]))


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), h.encode())
    except ValueError:
        return False


MIN_PASSWORD = 8
MIN_SETUP_TOKEN = 16   # Bootstrap-Token (PAPIGATOR_TOKEN): gilt nur, bis das erste Konto existiert
_DUMMY_HASH = bcrypt.hashpw(b"papigator-dummy", bcrypt.gensalt()).decode()


def check_new_user(con, username: str, password: str) -> None:
    """Gleiche Regeln für „Nutzer anlegen“ (Admin) und „Einladung einlösen“: 400 bzw. 409."""
    if len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"Das Passwort braucht mindestens {MIN_PASSWORD} Zeichen")
    import unicodedata
    name = username.strip()
    # Neue Namen (14.12.2026): keine Steuerzeichen, keine Pfadzeichen, Unicode in Normalform – sonst sieht „KAI“
    # (Kelvin-Zeichen) aus wie „kai“ und bekäme dessen Scanner-Ordner. Bestehende Namen bleiben, wie sie sind.
    if (not name or "/" in name or "\\" in name or name.startswith(".")
            or any(unicodedata.category(c)[0] == "C" for c in name) or unicodedata.normalize("NFKC", name) != name):
        raise HTTPException(400, "Ungültiger Benutzername")
    folded = name.casefold()
    if any(r[0].casefold() == folded for r in con.execute("SELECT username FROM users")):
        raise HTTPException(409, "Benutzername existiert bereits")


def create_user(con, username: str, display_name: str, password: str, is_admin: bool = False) -> User:
    cur = con.execute(
        "INSERT INTO users(username, display_name, password_hash, is_admin) VALUES (?,?,?,?)",
        (username.strip(), display_name.strip() or username.strip(), hash_password(password), int(is_admin)),
    )
    return User.from_row(con.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone())


# Anmeldesperre (15.12.2026, app/attempts.py): früher fünf Fehlversuche je IP *oder* Benutzername → zehn Minuten Sperre –
# damit konnte jeder im Heimnetz ein fremdes Konto aussperren. Jetzt:
# - je IP und Name: wachsende Wartezeit (5 frei, dann 1, 2, 4 … Minuten, höchstens eine Stunde) – das eigentliche Limit,
#   gilt für jeden, auch hinter einem Proxy, der alle Besucher mit einer IP zeigt;
# - je IP über alle Namen: höchstens LOGIN_IP_LIMIT in zehn Minuten (Namen durchprobieren);
# - je Name über alle IPs: nach LOGIN_USER_LIMIT Fehlversuchen in 24 Stunden ebenfalls wachsende Wartezeit (verteiltes
#   Raten, auch von Zwei-Faktor-Codes) – aber nur für IPs, von denen das Konto gerade angemeldet ist: die eigenen
#   Geräte kommen weiter hinein. Passwort ändern oder zurücksetzen setzt die Zähler des Kontos zurück.
# Die IP kommt aus clientip (vertraute Proxys, Standard: private Netze – siehe README „Reverse proxy“).
LOGIN_IP_LIMIT = 20
LOGIN_IP_WINDOW_MIN = 10
LOGIN_USER_LIMIT = 50


def _attempt_keys(ip: str, username: str) -> tuple[str, str, str]:
    name, ip = username.strip().lower()[:100], (ip or "")[:64]
    return f"pair:{ip}|{name}", f"ip:{ip}", f"user:{name}"


def _known_ip(con, ip: str, username: str) -> bool:
    return bool(ip) and con.execute("SELECT 1 FROM sessions s JOIN users u ON u.id = s.user_id "
                                    "WHERE u.username = ? AND s.ip = ? LIMIT 1", (username.strip(), ip)).fetchone() is not None


def login_locked(con, ip: str, username: str) -> int:
    """Sekunden bis zum nächsten erlaubten Versuch, 0 wenn frei."""
    from . import attempts
    attempts.prune(con)
    pair, ip_key, user_key = _attempt_keys(ip, username)
    wait = max(attempts.backoff(con, pair), attempts.window_wait(con, ip_key, LOGIN_IP_LIMIT, LOGIN_IP_WINDOW_MIN))
    # In der öffentlichen Demo teilen sich alle ein Konto – dort nie über den Namen bremsen
    if not config.DEMO and not _known_ip(con, ip, username):
        wait = max(wait, attempts.backoff(con, user_key, free=LOGIN_USER_LIMIT))
    return wait


def clear_user_attempts(con, username: str) -> None:
    """Nach einem Passwort-Reset: Zähler des Kontos (alle IPs) zurücksetzen."""
    name = username.strip().lower()[:100]
    con.execute("DELETE FROM login_attempts WHERE key = ? OR key LIKE ? ESCAPE '\\'",
                (f"user:{name}", "pair:%|" + name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")))


# Zwei-Faktor-Anmeldung (14.12.2026, app/twofactor.py): Passwort stimmt, aber der Code fehlt bzw. ist falsch
NEED_CODE = object()
BAD_CODE = object()


def login(con, username: str, password: str, label: str, ip: str = "", code: Optional[str] = None):
    """Token, None (Name/Passwort falsch), NEED_CODE oder BAD_CODE. Falsche Codes zählen wie falsche Passwörter."""
    row = con.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()
    # Unbekannter Name: trotzdem einmal bcrypt rechnen – sonst ist die Antwort messbar schneller (Namen erraten)
    if not verify_password(password, row["password_hash"] if row else _DUMMY_HASH) or not row:
        con.executemany("INSERT INTO login_attempts(key) VALUES (?)", [(k,) for k in _attempt_keys(ip, username)])
        return None
    if row["totp_secret"]:
        from . import twofactor
        if not (code or "").strip():
            return NEED_CODE
        if not twofactor.check_code(con, row, code):
            con.executemany("INSERT INTO login_attempts(key) VALUES (?)", [(k,) for k in _attempt_keys(ip, username)])
            return BAD_CODE
    # Nur den Zähler dieser IP für dieses Konto – IP- und Namens-Zähler laufen weiter (sonst setzte eine erfolgreiche
    # Anmeldung mit dem eigenen Konto das Durchprobieren fremder Namen bzw. verteiltes Raten zurück)
    con.execute("DELETE FROM login_attempts WHERE key = ?", (_attempt_keys(ip, username)[0],))
    return new_session(con, row["id"], label, ip)


def new_session(con, user_id: int, label: str, ip: str = "") -> str:
    """Neue Anmeldung anlegen; zurück kommt der Token (nur der Client hat ihn)."""
    token = secrets.token_urlsafe(32)
    # In der Datenbank liegt nur die Prüfsumme – eine kopierte DB taugt nicht zum Anmelden
    con.execute("INSERT INTO sessions(token, user_id, label, ip, last_used) VALUES (?,?,?,?,datetime('now'))",
                (security.token_hash(token), user_id, label, ip))
    return token


def user_for_token(con, token: str) -> Optional[User]:
    h = security.token_hash(token)
    con.execute("DELETE FROM sessions WHERE COALESCE(last_used, created_at) < datetime('now', ?)",
                (f"-{SESSION_IDLE_DAYS} days",))
    row = con.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?", (h,)
    ).fetchone()
    if row:
        con.execute("UPDATE sessions SET last_used=datetime('now') WHERE token=?", (h,))
        return User.from_row(row)
    return None


def _bootstrap_user(con) -> Optional[User]:
    """Solange es keine Nutzer gibt, gilt der statische PAPIGATOR_TOKEN als Admin-Bootstrap."""
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        return User(0, "bootstrap", "Bootstrap", True, False)
    return None


def current_user(authorization: Optional[str] = Header(None),
                 papigator_token: Optional[str] = Cookie(None)) -> User:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    elif papigator_token:
        token = papigator_token
    if not token:
        raise HTTPException(401, "Nicht angemeldet")
    with connect() as con:
        if config.API_TOKEN and secrets.compare_digest(token.encode(), config.API_TOKEN.encode()):   # zeitkonstant
            u = _bootstrap_user(con)
            if u:
                if len(config.API_TOKEN) < MIN_SETUP_TOKEN:   # erratbar, solange es noch kein Konto gibt
                    raise HTTPException(401, "Das Setup-Token ist zu kurz – bitte mindestens 16 zufällige Zeichen "
                                             "eintragen und neu starten")   # = MIN_SETUP_TOKEN
                return u
            raise HTTPException(401, "Bootstrap-Token ist nach dem ersten Nutzer deaktiviert")
        u = user_for_token(con, token)
    if not u:
        raise HTTPException(401, "Ungültiger Token")
    return u


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Nur für Admins")
    return user


# ---------- Sichtbarkeit ----------

def partner_ids(con, user_id: int) -> dict[int, bool]:
    """Nutzer, die ihren Pot für user_id freigegeben haben -> can_edit."""
    return {r["from_user"]: bool(r["can_edit"])
            for r in con.execute("SELECT from_user, can_edit FROM partner_shares WHERE to_user=?", (user_id,))}


def visible_owner_ids(con, user: User, scope: str) -> list[int]:
    """scope: mine | partner | all"""
    partners = list(partner_ids(con, user.id).keys())
    if scope == "mine":
        return [user.id]
    if scope == "partner":
        return partners
    return [user.id, *partners]


def editable_owner_ids(con, user: User, owners: list[int]) -> list[int]:
    """Aus `owners` nur die Bestände, in denen user bearbeiten darf (eigener, Partner mit Schreibrecht).
    Für „Zu prüfen“ (29.11.2026): dort steht nur, was man auch reparieren kann."""
    if user.id == 0:
        return list(owners)
    partners = partner_ids(con, user.id)
    return [o for o in owners if o == user.id or partners.get(o, False)]


def can_view(con, user: User, owner_id: Optional[int]) -> bool:
    if user.id == 0:  # Bootstrap
        return True
    return owner_id == user.id or owner_id in partner_ids(con, user.id)


def can_edit(con, user: User, owner_id: Optional[int]) -> bool:
    if user.id == 0:
        return True
    if owner_id == user.id:
        return True
    return partner_ids(con, user.id).get(owner_id, False)


def _cli(argv: list[str], read=None) -> int:
    """Notfall auf dem Server (einziger Admin hat sein Passwort vergessen):
        python -m app.auth password <benutzername>
    Fragt das neue Passwort zweimal ab, meldet alle Geräte des Kontos ab und hebt eine Anmeldesperre auf. Braucht
    Zugriff auf den Datenordner – also nur, wer den Server selbst betreibt."""
    if len(argv) != 2 or argv[0] != "password":
        print("Aufruf: python -m app.auth password <benutzername>")
        return 2
    import getpass
    from .db import connect, init_db
    read = read or getpass.getpass
    init_db()
    with connect() as con:
        row = con.execute("SELECT id, username FROM users WHERE username=?", (argv[1],)).fetchone()
        if not row:
            print("Kein Konto mit diesem Namen")
            return 1
        pw = read("Neues Passwort: ")
        if len(pw) < MIN_PASSWORD:
            print(f"Das Passwort braucht mindestens {MIN_PASSWORD} Zeichen")
            return 2
        if read("Noch einmal: ") != pw:
            print("Die beiden Eingaben sind verschieden")
            return 2
        con.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(pw), row["id"]))
        con.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
        clear_user_attempts(con, row["username"])
    print("Passwort geändert – alle Geräte dieses Kontos sind abgemeldet")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
