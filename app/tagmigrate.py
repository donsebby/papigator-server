"""Einmalige Umstellung „Tags je Bestand“ (tags_owner_v1, 29.11.2026; Regeln in infra/konzept-tags-je-bestand.md).

Vorher war `tags.name` serverweit eindeutig. Danach gehört jeder Tag einem Bestand (`owner_id`, NULL = gemeinsam) und
eindeutig ist (Bestand, Name). Die Tabelle wird dafür neu aufgebaut – die einzige Stelle, an der Daten verloren gehen
könnten: Mit eingeschalteten Fremdschlüsseln würde `DROP TABLE tags` document_tags, rules, persons und retention
mitlöschen. Deshalb eigene Verbindung, foreign_keys nachweislich aus, alles in einer Transaktion, am Ende
`foreign_key_check` und ein Abgleich der Zeilenzahlen – bei jeder Abweichung Rollback.
"""
import logging
import sqlite3

log = logging.getLogger("papigator")

FLAG = "tags_owner_v1"
UNIQUE_INDEX = "CREATE UNIQUE INDEX IF NOT EXISTS tags_owner_name ON tags(COALESCE(owner_id, 0), name COLLATE NOCASE)"
NEW_TABLE = """CREATE TABLE tags_new (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL COLLATE NOCASE,
    color      TEXT,
    parent_id  INTEGER REFERENCES tags(id) ON DELETE SET NULL,
    created_by INTEGER,
    kind       TEXT,
    owner_id   INTEGER
)"""


def _old_hidden(con, visible_owners: list[int]) -> set[int]:
    # Die Sichtbarkeitsregel bis 28.11.2026 (folders.hidden_tag_ids), unverändert übernommen: Die Umstellung hängt
    # einen Oberordner nur dort an, wo ihn der Besitzer vorher auch sehen durfte.
    """Tags, deren Namen ein Nutzer nicht erfahren soll („Psychotherapie“ eines anderen): sie hängen nur an Dokumenten
    anderer und wurden nicht von ihm (oder einem Partner) angelegt. Oberordner eines sichtbaren Tags bleiben sichtbar.
    Personen (Familie) sind auch ohne Dokument privat: ein Personen-Tag anderer bleibt verborgen, solange keiner der
    sichtbaren Nutzer die Person angelegt hat und kein sichtbares Dokument sie trägt.
    `visible_owners` = alle Bestände, die der Nutzer sehen darf (auth.visible_owner_ids(..., "all"))."""
    marks = ",".join("?" * len(visible_owners)) or "NULL"
    foreign = {r[0] for r in con.execute(
        "SELECT t.id FROM tags t WHERE (EXISTS (SELECT 1 FROM document_tags dt WHERE dt.tag_id=t.id) "
        "OR EXISTS (SELECT 1 FROM persons p WHERE p.tag_id=t.id)) "
        f"AND (t.created_by IS NULL OR t.created_by NOT IN ({marks})) "
        f"AND NOT EXISTS (SELECT 1 FROM persons p WHERE p.tag_id=t.id AND p.user_id IN ({marks})) "
        # nur selbst gesetzte Tags zählen als „sichtbar“ – ein automatisch mitgehängter Oberordner (source='parent') nicht,
        # sonst reichte es, einen fremden Unterordner-Namen zu erraten und anzuhängen (27.11.2026)
        "AND NOT EXISTS (SELECT 1 FROM document_tags dt JOIN documents d ON d.id=dt.document_id "
        f"WHERE dt.tag_id=t.id AND dt.source != 'parent' AND d.owner_id IN ({marks}))", visible_owners * 3)}
    # Leere Tags anderer Nutzer (letztes Dokument endgültig gelöscht) bleiben verborgen (27.11.2026) – vorher waren sie
    # dann für alle sichtbar. Leere Ordner von Admins (Ablage-Struktur für alle) und ohne Ersteller (alt) bleiben sichtbar.
    foreign |= {r[0] for r in con.execute(
        "SELECT t.id FROM tags t JOIN users u ON u.id=t.created_by WHERE u.is_admin=0 "
        f"AND t.created_by NOT IN ({marks}) AND COALESCE(t.kind, '') != 'emergency' "
        "AND NOT EXISTS (SELECT 1 FROM document_tags dt WHERE dt.tag_id=t.id) "
        "AND NOT EXISTS (SELECT 1 FROM persons p WHERE p.tag_id=t.id)", visible_owners)}
    if not foreign:
        return set()
    tree = {r["id"]: (r["name"], r["parent_id"]) for r in con.execute("SELECT id, name, parent_id FROM tags")}
    # Nur Tags an sichtbaren Dokumenten lassen ihre Oberordner sichtbar (27.11.2026): ein leerer, selbst angelegter
    # Unterordner unter einem fremden verborgenen Ordner verriet sonst dessen Namen
    # … und nur, wenn der Unterordner selbst „unverdächtig“ ist: ohne Ersteller (alt), von einem Admin, von mir oder
    # einem Partner. Ein fremder, nur angehängter Unterordner („Anwalt“ aus Sams „Scheidung“) verrät seinen Oberordner nicht.
    on_visible = {r[0] for r in con.execute(
        "SELECT DISTINCT dt.tag_id FROM document_tags dt JOIN documents d ON d.id=dt.document_id "
        "JOIN tags c ON c.id=dt.tag_id LEFT JOIN users u ON u.id=c.created_by "
        f"WHERE d.owner_id IN ({marks}) AND (c.created_by IS NULL OR u.is_admin=1 OR c.created_by IN ({marks}))",
        visible_owners * 2)}
    keep: set[int] = set()
    for tid in tree:
        if tid in foreign or tid not in on_visible:
            continue
        p, seen = tree[tid][1], 0
        while p and p in tree and seen < 50:
            keep.add(p); p = tree[p][1]; seen += 1
    return foreign - keep


def needed(con) -> bool:
    return not con.execute("SELECT 1 FROM settings WHERE key=?", (FLAG,)).fetchone()


def migrate(db_path) -> dict | None:
    """Führt die Umstellung aus, wenn sie noch fehlt. Gibt Zahlen zurück (für Log und Tests) oder None."""
    con = sqlite3.connect(db_path, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        if not needed(con):
            return None
        con.execute("PRAGMA foreign_keys=OFF")
        if con.execute("PRAGMA foreign_keys").fetchone()[0] != 0:
            raise RuntimeError("tags_owner_v1: foreign_keys ließ sich nicht abschalten – nichts geändert")
        con.execute("PRAGMA recursive_triggers=ON")
        con.execute("BEGIN IMMEDIATE")
        try:
            if not needed(con):          # ein zweiter Prozess war schneller
                con.execute("ROLLBACK")
                return None
            stats = _run(con)
            bad = con.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                raise RuntimeError(f"tags_owner_v1: {len(bad)} verwaiste Verweise nach der Umstellung")
            if not con.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='document_tags_parents'").fetchone():
                raise RuntimeError("tags_owner_v1: Trigger document_tags_parents fehlt")
            con.execute("INSERT INTO settings(key, value) VALUES (?, ?)", (FLAG, str(stats["copies"])))
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        log.info("Tags je Bestand: %d Tags, %d Kopien für weitere Bestände, %d gemeinsam",
                 stats["tags"], stats["copies"], stats["shared"])
        return stats
    finally:
        con.execute("PRAGMA foreign_keys=ON")
        con.close()


def _counts(con) -> dict:
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("document_tags", "rules", "persons", "retention", "share_links")}


def _run(con) -> dict:
    before = _counts(con)
    before_selfset = con.execute("SELECT COUNT(*) FROM document_tags WHERE source != 'parent'").fetchone()[0]
    cols = {r[1] for r in con.execute("PRAGMA table_info(tags)")}
    sel = ", ".join(c if c in cols else "NULL" for c in ("id", "name", "color", "parent_id", "created_by", "kind"))

    # 1. Tabelle ohne UNIQUE(name) neu aufbauen, IDs bleiben gleich. Trigger, die tags lesen, verhindern das Umbenennen
    #    („no such table: main.tags“) – vorher sichern und danach unverändert wieder anlegen.
    triggers = con.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND sql LIKE '%tags%' "
                           "AND tbl_name != 'tags'").fetchall()
    for t in triggers:
        con.execute(f'DROP TRIGGER "{t["name"]}"')
    con.execute("DROP TABLE IF EXISTS tags_new")
    con.execute(NEW_TABLE)
    con.execute(f"INSERT INTO tags_new(id, name, color, parent_id, created_by, kind) SELECT {sel} FROM tags")
    con.execute("DROP TABLE tags")
    con.execute("ALTER TABLE tags_new RENAME TO tags")
    for t in triggers:
        con.execute(t["sql"])

    # Vorher sichtbar? Je Bestand einmal mit der alten Regel rechnen (vor jeder Änderung an Besitz und Ordnern)
    def visible_of(uid):
        return [uid, *[r[0] for r in con.execute("SELECT from_user FROM partner_shares WHERE to_user=?", (uid,))]]
    old_hidden = {u: _old_hidden(con, visible_of(u)) for (u,) in con.execute("SELECT id FROM users").fetchall()}

    admins = {r[0] for r in con.execute("SELECT id FROM users WHERE is_admin=1")}
    users = {r[0] for r in con.execute("SELECT id FROM users")}
    tags = {r["id"]: dict(r) for r in con.execute("SELECT * FROM tags")}
    # Bestände je Tag: Besitzer der Dokumente, an denen er selbst gesetzt hängt (auch Papierkorb)
    owners: dict[int, set[int]] = {}
    for r in con.execute("SELECT dt.tag_id, d.owner_id FROM document_tags dt JOIN documents d ON d.id=dt.document_id "
                         "WHERE dt.source != 'parent' AND d.owner_id IS NOT NULL"):
        owners.setdefault(r[0], set()).add(r[1])
    # Ordner ohne eigene Dokumente gehören dorthin, wo die Dokumente darunter liegen (Unterordner mitgezählt) – sonst
    # würde ein Admin-Ordner nur mit privaten Unterordnern („Scheidung“/„Anwalt“) für alle sichtbar
    children: dict[int, list[int]] = {}
    for i, t in tags.items():
        if t["parent_id"] is not None:
            children.setdefault(t["parent_id"], []).append(i)

    def subtree_owners(i, seen=None):
        seen = seen if seen is not None else set()
        if i in seen:
            return set()
        seen.add(i)
        out = set(owners.get(i, set()))
        for c in children.get(i, []):
            if tags[c]["kind"] != "person":
                out |= subtree_owners(c, seen)
        return out
    person_users: dict[int, set[int]] = {}
    for r in con.execute("SELECT tag_id, user_id FROM persons"):
        person_users.setdefault(r[0], set()).add(r[1])

    # 2. Besitzer festlegen; Tags in mehreren Beständen: der Ersteller (sonst kleinste ID) behält den Tag, die
    #    anderen bekommen eine Kopie
    home: dict[tuple, int] = {}          # (owner, name.lower()) -> tag id
    copies_of: dict[int, dict] = {}      # Original-ID -> {owner: Kopie-ID}
    shared = n_copies = 0
    for tid, t in sorted(tags.items()):
        own = owners.get(tid, set())
        if t["kind"] == "emergency":
            owner = None
        elif t["kind"] == "person":
            pu = person_users.get(tid, set())
            owner = t["created_by"] if t["created_by"] in pu else (min(pu) if pu else t["created_by"])
            own = set()                  # Personen werden nicht geteilt
        elif not own and not subtree_owners(tid):
            cb = t["created_by"]          # ganz leer: Admin-Ordner gemeinsam (wie bisher für alle sichtbar), sonst Ersteller
            owner = None if (cb is None or cb in admins or cb not in users) else cb
        else:
            pool = own or subtree_owners(tid)
            owner = t["created_by"] if t["created_by"] in pool else min(pool)
        if owner is not None and owner not in users:
            owner = None
        con.execute("UPDATE tags SET owner_id=? WHERE id=?", (owner, tid))
        t["owner_id"] = owner
        shared += owner is None
        home[(owner, t["name"].lower())] = tid
        # Wer einen Tag angelegt hat, sah ihn bisher immer – auch ohne eigene Dokumente darin: er bekommt eine leere Kopie
        extra = set()
        cb = t["created_by"]
        if t["kind"] is None and owner is not None and cb in users and cb != owner and cb not in own:
            extra.add(cb)
        for other in sorted((own | extra) - {owner}):
            new = con.execute("INSERT INTO tags(name, color, parent_id, created_by, kind, owner_id) VALUES (?,?,?,?,NULL,?)",
                              (t["name"], t["color"], t["parent_id"], other, other)).lastrowid
            n_copies += 1
            copies_of.setdefault(tid, {})[other] = new
            home[(other, t["name"].lower())] = new
            con.execute("UPDATE document_tags SET tag_id=? WHERE tag_id=? AND source != 'parent' AND document_id IN "
                        "(SELECT id FROM documents WHERE owner_id=?)", (new, tid, other))
            # Aufbewahrungsfrist gilt für die Kopie genauso
            con.execute("INSERT OR IGNORE INTO retention(tag_id, years) SELECT ?, years FROM retention WHERE tag_id=?", (new, tid))

    # 3. Oberordner: nur im selben Bestand oder gemeinsam – sonst eine Kopie des Oberordners im Bestand anlegen
    def counterpart(owner, pid, depth=0):
        p = con.execute("SELECT id, name, color, parent_id, owner_id, kind FROM tags WHERE id=?", (pid,)).fetchone()
        if not p:
            return None
        if p["owner_id"] is None or p["owner_id"] == owner or p["kind"] == "person" or depth > 50:
            return p["id"]
        key = (owner, p["name"].lower())
        if key in home:
            return home[key]
        nonlocal n_copies
        new = con.execute("INSERT INTO tags(name, color, parent_id, created_by, owner_id) VALUES (?,?,NULL,?,?)",
                          (p["name"], p["color"], owner, owner)).lastrowid
        n_copies += 1
        home[key] = new
        if p["parent_id"] is not None:
            con.execute("UPDATE tags SET parent_id=? WHERE id=?", (counterpart(owner, p["parent_id"], depth + 1), new))
        return new

    for r in con.execute("SELECT id, parent_id, owner_id FROM tags WHERE parent_id IS NOT NULL").fetchall():
        if r["owner_id"] is None:
            continue                     # gemeinsame Ordner dürfen überall liegen (Altbestand)
        if r["parent_id"] in old_hidden.get(r["owner_id"], set()):
            # Den Oberordner durfte der Besitzer bisher nicht sehen („Haus“ eines anderen über einem eigenen „Strom“):
            # dann liegt sein Tag jetzt oben, statt den Namen über eine Kopie preiszugeben
            con.execute("UPDATE tags SET parent_id=NULL WHERE id=?", (r["id"],))
            continue
        new_parent = counterpart(r["owner_id"], r["parent_id"])
        if new_parent != r["parent_id"]:
            con.execute("UPDATE tags SET parent_id=? WHERE id=?", (new_parent, r["id"]))

    # 4. Regeln auf die Kopie im Bestand ihres Erstellers, Ordner-/Briefkasten-Links auf die des Link-Erstellers
    for r in con.execute("SELECT id, tag_id, created_by FROM rules WHERE created_by IS NOT NULL").fetchall():
        c = copies_of.get(r["tag_id"], {}).get(r["created_by"])
        if c:
            con.execute("UPDATE rules SET tag_id=? WHERE id=?", (c, r["id"]))
    for r in con.execute("SELECT id, user_id, target FROM share_links WHERE kind IN ('tag','upload') AND target != ''").fetchall():
        if str(r["target"]).isdigit():
            c = copies_of.get(int(r["target"]), {}).get(r["user_id"])
            if c:
                con.execute("UPDATE share_links SET target=? WHERE id=?", (str(c), r["id"]))

    # 5. Automatisch gesetzte Oberordner neu rechnen, Eindeutigkeit je Bestand
    con.execute("DELETE FROM document_tags WHERE source='parent'")
    con.execute(
        "WITH RECURSIVE anc(doc, id, depth) AS ("
        " SELECT dt.document_id, t.parent_id, 1 FROM document_tags dt JOIN tags t ON t.id = dt.tag_id WHERE t.parent_id IS NOT NULL"
        " UNION SELECT anc.doc, t.parent_id, anc.depth + 1 FROM anc JOIN tags t ON t.id = anc.id"
        " WHERE t.parent_id IS NOT NULL AND anc.depth < 50) "
        "INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) SELECT doc, id, 'parent' FROM anc")
    con.execute(UNIQUE_INDEX)

    after = _counts(con)
    after_selfset = con.execute("SELECT COUNT(*) FROM document_tags WHERE source != 'parent'").fetchone()[0]
    for k in ("rules", "persons", "share_links"):
        if before[k] != after[k]:
            raise RuntimeError(f"tags_owner_v1: Zeilen in {k} {before[k]} → {after[k]}")
    if after_selfset != before_selfset:
        raise RuntimeError(f"tags_owner_v1: selbst gesetzte Tags {before_selfset} → {after_selfset}")
    if after["retention"] < before["retention"]:
        raise RuntimeError("tags_owner_v1: Aufbewahrungsfristen verloren")
    return {"tags": len(tags), "copies": n_copies, "shared": shared}
