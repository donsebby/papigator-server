"""Änderungsverlauf je Dokument (30.11.2026): wer hat wann was geändert – von Hand, von der KI oder vom System.

Gespeichert wird nur, was sich wirklich geändert hat (alter und neuer Wert als Text). Sichtbar für alle, die das Dokument
sehen (`GET /documents/{id}/history`), nie in Freigabe-Links, Exporten oder im Log. Den ersten Eintrag „Abgelegt“ baut
die Abfrage aus `documents.created_at` – dafür muss kein Upload-Weg etwas aufschreiben.
"""
from fastapi import APIRouter, Depends

from .auth import User, current_user
from .db import connect

router = APIRouter()

# Felder, deren Änderung im Verlauf steht (Spalten in documents). Technisches (ext_pending, date_check, llm_status,
# hand_fields, warranty_until …) nicht.
TRACKED = ("title", "document_date", "sender", "amount", "currency", "due_date", "due_note", "due_done", "due_assignee",
           "due_repeat", "direction", "doc_kind", "recipient", "refund_state", "no_date", "warranty_months",
           "expires_on", "service_next", "owner_id")
# Werte, die Nutzer-IDs sind – die Abfrage zeigt den Namen
USER_FIELDS = ("due_assignee", "owner_id")
MAX_PER_DOC = 300


def _text(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float) and v.is_integer():
        return str(int(v)) if abs(v) >= 1e6 else f"{v:.2f}"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def add(con, doc_id: int, user_id: int | None, field: str, old=None, new=None, actor: str = "user") -> None:
    """Einen Eintrag schreiben. actor: user | ai | system."""
    con.execute("INSERT INTO document_history(document_id, user_id, actor, field, old, new) VALUES (?,?,?,?,?,?)",
                (doc_id, user_id or None, actor, field, _text(old), _text(new)))
    # Nicht endlos wachsen lassen: die ältesten fallen weg
    con.execute("DELETE FROM document_history WHERE document_id=? AND id NOT IN "
                "(SELECT id FROM document_history WHERE document_id=? ORDER BY id DESC LIMIT ?)",
                (doc_id, doc_id, MAX_PER_DOC))


def record_fields(con, doc_id: int, user_id: int | None, before, after: dict, actor: str = "user") -> None:
    """Geänderte Felder (before: Zeile vor dem Speichern, after: neue Werte) aufschreiben."""
    for k in TRACKED:
        if k in after and k in before.keys() and _text(before[k]) != _text(after[k]):
            add(con, doc_id, user_id, k, before[k], after[k], actor)


def tag_names(con, doc_id: int) -> list[str]:
    """Selbst gesetzte Tags (ohne automatisch mitgehängte Oberordner), sortiert – nur gemeinsame, aus dem Bestand des
    Dokuments und Personen (15.12.2026, Ordnernamen-Leck: der Verlauf speichert Namen als Text, ein fremder Ordner stand
    sonst dauerhaft darin). Personen, die ein Leser nicht kennt, filtert das Lesen (`_hidden_only_names`)."""
    return sorted({r[0] for r in con.execute(
        "SELECT t.name FROM document_tags dt JOIN tags t ON t.id=dt.tag_id JOIN documents d ON d.id=dt.document_id "
        f"WHERE dt.document_id=? AND dt.source != 'parent' AND {RECORDABLE}", (doc_id,))}, key=str.lower)


# Tags, deren Namen im Verlauf stehen dürfen (t = Tag, d = Dokument)
RECORDABLE = "(t.owner_id IS NULL OR t.owner_id = d.owner_id OR t.kind = 'person')"


def scrub_tag_history(con) -> int:
    """Einmalig (15.12.2026): aus älteren Verlaufseinträgen Namen entfernen, die nach `RECORDABLE` nie hätten dort stehen
    dürfen – z. B. ein fremder privater Ordner nach einem Zusammenführen. Auch Namen, die es als Tag nicht mehr gibt
    (sonst käme ein umbenannter oder gelöschter Ordner wieder zum Vorschein). Gibt die Zahl geänderter Einträge zurück."""
    allowed: dict[int, set[str]] = {}
    changed = 0
    for h in con.execute("SELECT h.id, h.old, h.new, d.owner_id FROM document_history h JOIN documents d ON d.id=h.document_id "
                         "WHERE h.field='tags'").fetchall():
        o = h["owner_id"]
        if o not in allowed:
            allowed[o] = {r[0].lower() for r in con.execute(
                "SELECT t.name FROM tags t, (SELECT ? AS owner_id) d WHERE " + RECORDABLE, (o,))}
        old, new = (", ".join(n for n in (v or "").split(", ") if n and n.lower() in allowed[o]) for v in (h["old"], h["new"]))
        if (old, new) != (h["old"] or "", h["new"] or ""):
            changed += 1
            if old == new:
                con.execute("DELETE FROM document_history WHERE id=?", (h["id"],))
            else:
                con.execute("UPDATE document_history SET old=?, new=? WHERE id=?", (old, new, h["id"]))
    return changed


def _hidden_only_names(con, user: User) -> set[str]:
    """Namen, die es für diesen Nutzer nur als verborgene Tags gibt (kleingeschrieben) – für ältere Verlaufseinträge."""
    from . import auth, folders
    if not user.id:
        return set()
    hidden = folders.hidden_tag_ids(con, auth.visible_owner_ids(con, user, "all"))
    if not hidden:
        return set()
    names: dict[str, bool] = {}
    for r in con.execute("SELECT id, name FROM tags"):
        k = r["name"].lower()
        names[k] = names.get(k, False) or r["id"] not in hidden
    return {k for k, visible in names.items() if not visible}


def record_tags(con, doc_id: int, user_id: int | None, before: list[str], actor: str = "user") -> None:
    after = tag_names(con, doc_id)
    if [n.lower() for n in before] != [n.lower() for n in after]:
        add(con, doc_id, user_id, "tags", ", ".join(before), ", ".join(after), actor)


@router.get("/documents/{doc_id}/history")
def document_history(doc_id: int, user: User = Depends(current_user)):
    """Verlauf, neueste zuerst. Rechte wie beim Öffnen (sonst 404)."""
    from .main import get_doc   # späte Bindung: main bindet diesen Router ein
    with connect() as con:
        row = get_doc(con, doc_id, user)
        from . import due
        known = due.known_user_ids(con, user)   # wie bei Notizen/Zuständigen: fremde Mitleser bleiben ungenannt
        names = {r["id"]: r["display_name"] for r in con.execute("SELECT id, display_name FROM users")
                 if known is None or r["id"] in known}
        out = []
        secret = None
        for r in con.execute("SELECT * FROM document_history WHERE document_id=? ORDER BY id DESC", (doc_id,)):
            old, new = r["old"], r["new"]
            if r["field"] in USER_FIELDS:
                old = names.get(int(old)) if old and old.isdigit() else old
                new = names.get(int(new)) if new and new.isdigit() else new
            if r["field"] == "tags":
                if secret is None:
                    secret = _hidden_only_names(con, user)
                if secret:
                    old, new = (", ".join(n for n in (v or "").split(", ") if n and n.lower() not in secret)
                                for v in (old, new))
                    if old == new:
                        continue
            out.append({"at": r["at"], "who": names.get(r["user_id"]) if r["user_id"] else None, "actor": r["actor"],
                        "field": r["field"], "old": old, "new": new})
        out.append({"at": row["created_at"], "who": None, "actor": "system", "field": "created", "old": None, "new": None})
        return out
