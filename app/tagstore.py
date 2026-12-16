"""Tags je Bestand (29.11.2026, infra/konzept-tags-je-bestand.md): die eine Stelle, die einen Tag-Namen für einen
Besitzer auflöst. Alles, was Tags per Name sucht oder anlegt (Bearbeiten, KI, Regeln, Scanner-Unterordner,
Paperless-Import, Briefkasten, Personen, Besitzerwechsel), geht hierüber – damit die Regel nur an einer Stelle steht:

    Name N für ein Dokument von Besitzer O = O's eigener Tag N, sonst ein gemeinsamer Tag N (owner_id NULL),
    sonst neu in O's Bestand.
"""


def doc_owner(con, doc_id: int) -> int | None:
    row = con.execute("SELECT owner_id FROM documents WHERE id=?", (doc_id,)).fetchone()
    return row["owner_id"] if row else None


def clean(name) -> str:
    return " ".join(str(name or "").split())


def find(con, owner_id: int | None, name: str) -> int | None:
    """Tag mit diesem Namen für den Bestand `owner_id`: eigener vor gemeinsamem. None = keiner."""
    name = clean(name)
    if not name:
        return None
    row = con.execute(
        "SELECT id FROM tags WHERE name=? COLLATE NOCASE AND (owner_id IS ? OR owner_id IS NULL) "
        "ORDER BY owner_id IS NULL, id LIMIT 1", (name, owner_id)).fetchone()
    return row["id"] if row else None


def resolve(con, owner_id: int | None, name: str, *, color: str | None = None, parent_id: int | None = None,
            kind: str | None = None, created_by: int | None = None) -> int | None:
    """Wie `find`, legt den Tag aber im Bestand `owner_id` an, wenn es ihn nicht gibt (owner_id None = gemeinsam).
    `parent_id` muss im selben Bestand liegen oder gemeinsam sein (`counterpart` sorgt dafür)."""
    name = clean(name)
    if not name:
        return None
    tid = find(con, owner_id, name)
    if tid is not None:
        return tid
    if parent_id is not None and owner_id is not None and _parent_hidden_for(con, owner_id, parent_id):
        # Oberordner aus einem Bestand, den der neue Besitzer nicht sieht (z. B. Admin-Regel aus einem privaten Ordner):
        # nicht mitkopieren, der Tag steht dann oben (15.12.2026, Ordnernamen-Leck; so auch tagmigrate)
        parent_id = None
    if parent_id is not None:
        parent_id = counterpart(con, owner_id, parent_id)
    return con.execute(
        "INSERT INTO tags(name, color, parent_id, kind, owner_id, created_by) VALUES (?,?,?,?,?,?)",
        (name, color, parent_id, kind, owner_id, created_by if created_by is not None else owner_id)).lastrowid


def _parent_hidden_for(con, owner_id: int, parent_id: int) -> bool:
    """True, wenn irgendein Ordner auf dem Weg nach oben für den Bestand `owner_id` verborgen ist."""
    from . import auth, folders
    hidden = folders.hidden_tag_ids(con, auth.visible_owner_ids(con, auth.User(owner_id, "", "", False, False), "all"))
    seen = set()
    while parent_id is not None and parent_id not in seen:
        if parent_id in hidden:
            return True
        seen.add(parent_id)
        row = con.execute("SELECT parent_id FROM tags WHERE id=?", (parent_id,)).fetchone()
        parent_id = row["parent_id"] if row else None
    return False


def counterpart(con, owner_id: int | None, tag_id: int | None) -> int | None:
    """Der Tag im Bestand `owner_id` (oder ein gemeinsamer), der `tag_id` entspricht – bei Bedarf als Kopie angelegt
    (Name, Farbe, Oberordner ebenso). Für Oberordner und das Umhängen in einen anderen Bestand."""
    if tag_id is None:
        return None
    t = con.execute("SELECT id, name, color, parent_id, kind, owner_id FROM tags WHERE id=?", (tag_id,)).fetchone()
    if not t:
        return None
    if t["owner_id"] is None or t["owner_id"] == owner_id or t["kind"] == "person":
        return t["id"]
    return resolve(con, owner_id, t["name"], color=t["color"], parent_id=t["parent_id"])


def attach(con, doc_id: int, tag_id: int, source: str = "user") -> None:
    con.execute("INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) VALUES (?,?,?)", (doc_id, tag_id, source))
    if source != "parent":
        # War der Tag schon als Oberordner automatisch da, gilt er jetzt als selbst gesetzt
        con.execute("UPDATE document_tags SET source=? WHERE document_id=? AND tag_id=? AND source='parent'",
                    (source, doc_id, tag_id))


def tag_doc(con, doc_id: int, name: str, source: str = "user") -> int | None:
    """Name an ein Dokument hängen – im Bestand des Dokuments aufgelöst."""
    tid = resolve(con, doc_owner(con, doc_id), name)
    if tid is not None:
        attach(con, doc_id, tid, source)
    return tid


def group_ids(con, tag_id: int, visible_owners: list[int] | None) -> list[int]:
    """Alle Tags gleichen Namens, die jemand mit diesen sichtbaren Beständen sieht (None = alle, z. B. Einrichtung).
    So wirkt eine Admin-Änderung an einem zusammengefassten Listeneintrag auf die ganze Gruppe – nie auf fremde,
    unsichtbare Bestände."""
    t = con.execute("SELECT name FROM tags WHERE id=?", (tag_id,)).fetchone()
    if not t:
        return []
    rows = [r["id"] for r in con.execute("SELECT id FROM tags WHERE name=? COLLATE NOCASE ORDER BY id", (t["name"],))]
    if visible_owners is None:
        return rows
    from .folders import hidden_tag_ids
    hidden = hidden_tag_ids(con, visible_owners)
    return [i for i in rows if i not in hidden]


def move_doc(con, doc_id: int, new_owner: int | None) -> None:
    """Besitzerwechsel: die selbst gesetzten Tags des Dokuments in den neuen Bestand übertragen (gleicher Name),
    Oberordner neu rechnen. Personen und gemeinsame Tags bleiben, wie sie sind."""
    rows = con.execute("SELECT dt.tag_id, dt.source FROM document_tags dt WHERE dt.document_id=? AND dt.source != 'parent'",
                       (doc_id,)).fetchall()
    con.execute("DELETE FROM document_tags WHERE document_id=? AND source='parent'", (doc_id,))
    for r in rows:
        new = counterpart(con, new_owner, r["tag_id"])
        if new != r["tag_id"]:
            con.execute("DELETE FROM document_tags WHERE document_id=? AND tag_id=?", (doc_id, r["tag_id"]))
            attach(con, doc_id, new, r["source"])
    from .db import add_parent_tags
    add_parent_tags(con)
