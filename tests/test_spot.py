"""Fundstelle als Bild (app/spot.py): Wörter vergleichen, beste Stelle, Ausschnitt, gemerkte Scans, Rechte.
Poppler und Tesseract sind hier Attrappen; den echten Ablauf prüft ci/spot-check.py im Container."""
import io
import json

import pytest
from PIL import Image

from app import processing, spot
from app.spot import Page, Word


def line(y, *parts, h=10.0):
    """Zeile aus (x, Text); 5 Punkte je Zeichen."""
    return [Word(t, x, y, x + 5 * len(t), y + h) for x, t in parts]


def page(*lines, number=1):
    return Page(number, 595, 842, [w for l in lines for w in l])


FILL = line(780, (50, "Muster"), (90, "Bank"), (130, "IBAN"), (170, "Seite"), (210, "eins"))


def best(q, *lines):
    return spot._best([page(*lines)], spot.terms(q))


@pytest.mark.parametrize("q,word", [
    ("kundigung", "Kündigung"), ("kuendigung", "Kündigung"), ("strasse", "Hauptstraße"), ("Steuerbescheid", "Einkommensteuerbescheid"),
    ("handy", "Mobilfunkvertrag"), ("kenn", "Kennzeichen:"), ("3.105", "3.105")])
def test_words_match_like_the_search_index(q, word):
    assert spot._match(word, spot.terms(q)[0])


@pytest.mark.parametrize("q,word", [("auto", "Kasse"), ("vhs", "Lvhsx"), ("12", "512")])
def test_short_words_and_numbers_match_only_at_the_start(q, word):
    assert not spot._match(word, spot.terms(q)[0])


def test_excluded_words_are_not_searched():
    assert spot.terms("auto -rechnung") == [["auto"]]
    assert spot.terms("-rechnung") == []


def test_prefers_the_line_with_the_number():
    s = best("Kennzeichen", line(100, (50, "Kennzeichen"), (110, "bitte"), (150, "angeben")),
             line(400, (50, "Kennzeichen"), (110, "KA-AM"), (145, "512")))
    assert s.marks[0].y0 == 400


def test_prefers_all_words_together():
    s = best("Strom Abschlag", line(100, (50, "Strom"), (90, "2025")), line(300, (50, "Abschlag"), (100, "Strom"), (140, "90")))
    assert {w.y0 for w in s.marks} == {300}
    assert len(s.marks) == 2


def test_crop_reaches_an_amount_far_right():
    s = best("Gesamtbetrag", line(300, (50, "Gesamtbetrag"), (480, "824,00")))
    l, t, r, b = s.box
    assert l <= 50 and r >= 510
    assert (b - t) / (r - l) == pytest.approx(spot.RATIO)


def test_amount_keeps_its_currency():
    s = best("Gesamtbetrag", line(300, (50, "Gesamtbetrag"), (480, "139,90"), (514, "EUR")))
    assert s.box[2] >= 529


def test_long_sentence_does_not_shrink_the_text():
    parts = [(50, "Kennzeichen"), (108, "KA-AM"), (136, "512,"), (160, "FIN"), (178, "DEMO0K4XLA012345,"), (266, "Kilometerstand"), (340, "64.930")]
    l, _, r, _ = best("Kennzeichen", line(300, *parts)).box
    assert r - l <= 0.5 * 595


def test_sideways_text_is_no_cutout():
    assert spot._best([Page(1, 595, 842, [Word("Kennzeichen", 50, 100, 60, 180)])], spot.terms("Kennzeichen")) is None


@pytest.mark.parametrize("x,y", [(2, 1), (560, 830)])
def test_crop_stays_on_the_page(x, y):
    l, t, r, b = best("Ende", line(y, (x, "Ende"))).box
    assert 0 <= l < r <= 595.01 and 0 <= t < b <= 842.01


def test_bbox_and_tsv_are_read():
    p = spot.parse_bbox('<doc><page width="595.0" height="842.0">\n<word xMin="50.0" yMin="100.5" xMax="90.0" yMax="110.0">M&amp;M</word>\n'
                        '</page><page width="842.0" height="595.0"></page></doc>')
    assert [(q.number, q.width, len(q.words)) for q in p] == [(1, 595.0, 1), (2, 842.0, 0)]
    assert p[0].words[0] == Word("M&M", 50.0, 100.5, 90.0, 110.0)
    assert [(q.width, q.height) for q in spot.parse_bbox('<page width="595" height="842"></page>', frozenset({1}))] == [(842.0, 595.0)]
    row = "5\t1\t1\t1\t1\t1\t200\t100\t50\t20\t{}\t{}"
    w = spot.parse_tsv("\n".join(["level…", row.format("91.5", "Kennzeichen"), row.format("12", "~~"), row.format("-1", " ")]), 0.5)
    assert w == [Word("Kennzeichen", 100.0, 50.0, 125.0, 60.0)]


# ---------- Endpunkt ----------

@pytest.fixture
def tools(monkeypatch):
    """Attrappen; `calls` zählt die selbst gelesenen Seiten."""
    state = {"pages": [page(line(100, (50, "Kennzeichen"), (110, "KA-AM"), (145, "512")), FILL)], "ocr": {}, "calls": []}
    monkeypatch.setattr(spot, "pdf_pages", lambda pdf: state["pages"])
    monkeypatch.setattr(spot, "render_crop", lambda pdf, n, box, width: Image.new("RGB", (width, round(width * spot.RATIO)), "white"))
    monkeypatch.setattr(spot, "ocr_page", lambda pdf, n: state["calls"].append(n) or state["ocr"].get(n, []))
    return state


def test_endpoint_returns_image_and_place(admin, tools):
    doc = admin.upload("Kennzeichen KA-AM 512", title="Prüfbericht").json()
    r = admin.get(f"/documents/{doc['id']}/spot", params={"q": "kennzeichen"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "no-store" in r.headers["cache-control"]
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (spot.OUT_W, round(spot.OUT_W * spot.RATIO))
    assert im.convert("RGB").getcolors(1 << 20)[0][0] < im.width * im.height      # Markierung ist drin
    info = json.loads(r.headers["x-papigator-spot"])
    assert info["page"] == 1 and info["marks"][0][0] == pytest.approx(50 / 595, abs=0.001)
    assert admin.get(f"/documents/{doc['id']}/spot", params={"q": "Zahnarzt"}).status_code == 404
    assert admin.get(f"/documents/{doc['id']}/spot").status_code == 422


def test_strangers_get_nothing(client, admin, sam, tools):
    doc = admin.upload("Kennzeichen KA-AM 512", title="Prüfbericht").json()
    assert client.get(f"/documents/{doc['id']}/spot", params={"q": "kennzeichen"}).status_code == 401
    assert sam.get(f"/documents/{doc['id']}/spot", params={"q": "kennzeichen"}).status_code == 404


def test_scan_without_text_layer_is_read_once_and_forgotten_with_the_document(admin, tools):
    doc = admin.upload(title="Scan", text="x " * 400 + "Kennzeichen KA-AM 512").json()
    tools["pages"] = [page(number=1), page(number=2)]
    tools["ocr"] = {1: line(50, (50, "Anschreiben")), 2: line(100, (50, "Kennzeichen"), (110, "KA-AM"), (145, "512"))}
    url = f"/documents/{doc['id']}/spot"
    assert json.loads(admin.get(url, params={"q": "kennzeichen"}).headers["x-papigator-spot"])["page"] == 2
    assert tools["calls"] == [2]                        # der Text verrät die Seite: Seite 1 bleibt ungelesen
    assert admin.get(url, params={"q": "kennzeichen"}).status_code == 200
    assert tools["calls"] == [2]
    cache = spot.cache_path(doc["id"])
    assert cache.exists()
    pdf = processing.doc_path(doc["id"])
    pdf.write_bytes(pdf.read_bytes() + b"\n")           # Seiten bearbeitet: gemerkte Positionen gelten nicht mehr
    assert admin.get(url, params={"q": "kennzeichen"}).status_code == 200
    assert tools["calls"] == [2, 2]
    processing.remove_files(doc["id"])
    assert not cache.exists()


def test_busy_server_says_so(admin, tools, monkeypatch):
    doc = admin.upload(title="Scan", text="Kennzeichen").json()
    monkeypatch.setattr(spot, "find", lambda *a: (_ for _ in ()).throw(spot.Busy()))
    assert admin.get(f"/documents/{doc['id']}/spot", params={"q": "kennzeichen"}).status_code == 503


def test_broken_tool_is_no_server_error(admin, tools, monkeypatch):
    doc = admin.upload(title="Scan", text="Kennzeichen").json()
    monkeypatch.setattr(spot, "pdf_pages", lambda pdf: (_ for _ in ()).throw(FileNotFoundError("pdftotext")))
    assert admin.get(f"/documents/{doc['id']}/spot", params={"q": "kennzeichen"}).status_code == 404
