"""Ein Dokument in mehrere teilen – gemeinsam für „Seiten bearbeiten“ (von Hand) und das Trennblatt (beim Eingang).

Die Teile sind neue Dokumente (frisch erkannt, ohne Prüfsumme), das alte wandert in den Papierkorb. Von außen
Eingeworfenes (Briefkasten) bleibt auch in den Teilen gesperrt, bis jemand übernimmt. Beim Trennblatt behalten die Teile
die Tags vom Eingang (z. B. aus dem Scanner-Unterordner); beim Teilen von Hand nicht (dort entscheidet der Nutzer neu).
"""
from . import history, processing


def split_document(con, row, parts: list[list[tuple[int, int]]], user_id: int | None,
                   copy_tags: bool = False, actor: str = "user") -> list[int]:
    """parts: je Teil die Seiten (ab 0) mit Drehung. Gibt die neuen IDs zurück; das alte Dokument liegt danach im Papierkorb."""
    src = processing.doc_path(row["id"])
    tags = con.execute("SELECT tag_id, source FROM document_tags WHERE document_id=?", (row["id"],)).fetchall() \
        if copy_tags else []
    new_ids = []
    for n, pages in enumerate(parts, 1):
        cur = con.execute(
            "INSERT INTO documents(owner_id, title, original_name, ext_link_id, ext_from, ext_pending) "
            "VALUES (?,?,?,?,?,?)",
            (row["owner_id"], f"{row['title']} ({n}/{len(parts)})", row["original_name"],
             row["ext_link_id"], row["ext_from"], row["ext_pending"]))
        new_id = cur.lastrowid
        processing.write_pages(src, pages, processing.doc_path(new_id))
        for t in tags:
            con.execute("INSERT OR IGNORE INTO document_tags(document_id, tag_id, source) VALUES (?,?,?)",
                        (new_id, t["tag_id"], t["source"]))
        history.add(con, new_id, user_id, "split_from", None, row["title"], actor=actor)
        new_ids.append(new_id)
    con.execute("UPDATE documents SET deleted_at=datetime('now') WHERE id=?", (row["id"],))
    history.add(con, row["id"], user_id, "trash", actor=actor)
    return new_ids
