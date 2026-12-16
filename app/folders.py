"""Ordner: Tags können in anderen Tags liegen (tags.parent_id).

Die Dokumente bleiben flach getaggt – „Strom“ liegt im Ordner „Haus“, weil der Tag „Strom“ dort
einsortiert ist, nicht weil das Dokument „Haus/Strom“ heißt. Umsortieren ist damit eine einzige
Änderung am Tag, und die KI muss weiterhin nur einfache Tags vorschlagen.
"""
import re


def hidden_tag_ids(con, visible_owners: list[int]) -> set[int]:
    """Tags, die ein Nutzer nicht sehen soll. Seit „Tags je Bestand“ (29.11.2026) einfach: Tags von Beständen, die er
    nicht sehen darf. Gemeinsame Tags (owner_id NULL) sieht jeder. Personen (ein Tag für mehrere Nutzer) sieht, wer
    einen der Nutzer sehen darf, die die Person führen.
    `visible_owners` = alle Bestände, die der Nutzer sehen darf (auth.visible_owner_ids(..., "all"))."""
    marks = ",".join("?" * len(visible_owners)) or "NULL"
    return {r[0] for r in con.execute(
        f"SELECT t.id FROM tags t WHERE t.owner_id IS NOT NULL AND t.owner_id NOT IN ({marks}) "
        f"AND NOT EXISTS (SELECT 1 FROM persons p WHERE p.tag_id=t.id AND p.user_id IN ({marks}))", visible_owners * 2)}


def tag_tree(con) -> dict[int, tuple[str, int | None]]:
    """id -> (name, parent_id)"""
    return {r["id"]: (r["name"], r["parent_id"]) for r in con.execute("SELECT id, name, parent_id FROM tags")}


def visible_tree(tree: dict[int, tuple[str, int | None]], hidden: set[int]) -> dict[int, tuple[str, int | None]]:
    """Baum ohne die Tags, die der Nutzer nicht sehen darf; ein verborgener Oberordner wird abgeschnitten (der Ordner
    steht dann oben – wie in GET /tags). Für Exporte, Aufräumen und alles, was Pfade oder Namen ausgibt (15.12.2026)."""
    return {i: (n, None if p in hidden else p) for i, (n, p) in tree.items() if i not in hidden}


def path_of(tree: dict[int, tuple[str, int | None]], tag_id: int) -> list[str]:
    """Namen von der Wurzel bis zum Tag; bricht Kreise sicherheitshalber ab."""
    out, seen = [], set()
    while tag_id is not None and tag_id in tree and tag_id not in seen:
        seen.add(tag_id)
        name, parent = tree[tag_id]
        out.append(name)
        tag_id = parent
    return out[::-1]


def would_cycle(con, tag_id: int, new_parent: int | None) -> bool:
    """True, wenn new_parent der Tag selbst oder einer seiner Unterordner ist."""
    tree = tag_tree(con)
    p, seen = new_parent, set()
    while p is not None and p not in seen:
        if p == tag_id:
            return True
        seen.add(p)
        p = tree.get(p, (None, None))[1]
    return False


def ensure_path(con, parts: list[str], owner_id: int | None) -> str | None:
    """Für einen Scanner-Unterordner wie Haus/Strom: Tags im Bestand `owner_id` anlegen, wo sie fehlen, und neue Tags
    im darüberliegenden einsortieren. Vorhandene Tags (eigene oder gemeinsame) behalten ihren Ordner. Gibt den letzten
    Tag-Namen zurück."""
    from . import tagstore
    parent_id, name = None, None
    for raw in parts:
        name = re.sub(r"\s+", " ", raw).strip()
        if not name:
            continue
        found = tagstore.find(con, owner_id, name)
        parent_id = found if found is not None else tagstore.resolve(con, owner_id, name, parent_id=parent_id)
    return name


def _safe(s: str) -> str:
    out = "".join(c if c.isalnum() or c in " -_.,()&" else "_" for c in (s or "")).strip()[:80]
    return "_" if not out.strip(". ") else out  # „..“ oder „.“ wären im ZIP ein Weg nach oben


def export_path(tree, doc_tag_ids: list[int], date: str | None, title: str | None, doc_id: int) -> str:
    """Pfad im Ordner-Export: tiefster Tag (bei Gleichstand alphabetisch) / Jahr / Datum Titel.pdf."""
    best = None
    for tid in doc_tag_ids:
        p = path_of(tree, tid)
        if p and (best is None or (len(p), [x.lower() for x in best]) > (len(best), [x.lower() for x in p])):
            best = p
    folders = [_safe(x) for x in (best or ["Ohne Ordner"])]
    year = (date or "")[:4] if (date or "")[:4].isdigit() else "ohne Datum"
    name = " ".join(filter(None, [(date or "")[:10], _safe(title or f"Dokument {doc_id}")]))
    return "/".join([*folders, year, f"{name}.pdf"])
