"""Fehlversuche und Zähler (Tabelle `login_attempts`, 15.12.2026) – Anmeldung, Passwort-Links und Briefkasten zählen
hierüber (Einladungen räumen nur ihre eigenen Schlüssel selbst auf).

Vorher räumte jede Stelle selbst auf, die Freigabe-Seite sogar alle Zeilen älter als 15 Minuten – auch fremde. Jetzt:
- `prune` löscht nur, was älter als KEEP_HOURS ist (das längste Fenster); gezählt wird immer mit eigenem Zeitfenster.
- `backoff`: wachsende Wartezeit statt harter Sperre. Die ersten FREE Fehlversuche (in KEEP_HOURS) kosten nichts,
  danach 1, 2, 4 … Minuten ab dem letzten Fehlversuch, höchstens eine Stunde. So kann niemand ein Konto oder einen Link
  dauerhaft sperren, und Raten bleibt sehr langsam (nach einem Tag Dauerraten ~ 30 Versuche pro Tag).
"""
KEEP_HOURS = 24
FREE = 5
BASE_SECONDS = 60
CAP_SECONDS = 3600


def prune(con) -> None:
    con.execute("DELETE FROM login_attempts WHERE at < datetime('now', ?)", (f"-{KEEP_HOURS} hours",))


def add(con, *keys: str) -> None:
    con.executemany("INSERT INTO login_attempts(key) VALUES (?)", [(k,) for k in keys])


def clear(con, *keys: str) -> None:
    con.executemany("DELETE FROM login_attempts WHERE key=?", [(k,) for k in keys])


def count(con, key: str, minutes: float) -> int:
    return con.execute("SELECT COUNT(*) FROM login_attempts WHERE key=? AND at >= datetime('now', ?)",
                       (key, f"-{int(minutes * 60)} seconds")).fetchone()[0]


def _since_last(con, key: str) -> tuple[int, int]:
    """(Fehlversuche in KEEP_HOURS, Sekunden seit dem letzten)."""
    row = con.execute("SELECT COUNT(*) AS n, CAST((julianday('now') - julianday(MAX(at))) * 86400 AS INT) AS ago "
                      "FROM login_attempts WHERE key=? AND at >= datetime('now', ?)",
                      (key, f"-{KEEP_HOURS} hours")).fetchone()
    return row["n"], int(row["ago"] or 0)


def delay_for(fails: int, free: int = FREE) -> int:
    """Wartezeit in Sekunden nach `fails` Fehlversuchen (die ersten `free` kosten nichts)."""
    if fails < free:
        return 0
    return min(CAP_SECONDS, BASE_SECONDS * 2 ** min(fails - free, 12))


def backoff(con, key: str, free: int = FREE) -> int:
    """Sekunden, die noch zu warten sind (0 = darf versuchen)."""
    n, ago = _since_last(con, key)
    return max(0, delay_for(n, free) - ago)


def wait_text(seconds: int) -> str:
    """„3 Minute(n)“ bzw. „2 Stunde(n)“ – für die Meldung bei 429."""
    minutes = max(1, (seconds + 59) // 60)
    return f"{minutes} Minute(n)" if minutes <= 90 else f"{(minutes + 59) // 60} Stunde(n)"


def window_wait(con, key: str, limit: int, minutes: float) -> int:
    """Harte Grenze im gleitenden Fenster: Sekunden, bis der älteste zählende Versuch herausfällt (0 = frei)."""
    if count(con, key, minutes) < limit:
        return 0
    row = con.execute("SELECT CAST((julianday(MIN(at)) + ?/1440.0 - julianday('now')) * 86400 AS INT) AS s FROM "
                      "(SELECT at FROM login_attempts WHERE key=? AND at >= datetime('now', ?) ORDER BY at DESC LIMIT ?)",
                      (minutes, key, f"-{int(minutes * 60)} seconds", limit)).fetchone()
    return max(int(row["s"] or 0), 1)
