"""Fundstelle als Bild (01.01.2027): Zu einem Suchtreffer der Ausschnitt des echten Briefs, in dem die Suchwörter stehen.

Wortpositionen kommen aus der Textebene des PDFs (`pdftotext -bbox`). Scans aus der App haben keine – die App schickt ihren
Text getrennt mit. Solche Seiten liest der Server bei der ersten Suche selbst (Tesseract) und merkt sich die Positionen
unter DATA_DIR/cache/words (nicht in der Sicherung, jederzeit neu erzeugbar, mit dem Dokument gelöscht).

Alle Maße in Punkten der angezeigten Seite, Ursprung oben links."""
import html
import io
import json
import logging
import re
import subprocess
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from . import config, db, processing

log = logging.getLogger("papigator.spot")

OUT_W = 1100            # Breite des Ausschnitts in Pixeln (3 × Kartenbreite auf dem iPhone)
RATIO = 0.2             # Höhe : Breite – die Karte in der App hat dasselbe Maß
MARK = (255, 229, 110)
MAX_PAGES = 200         # so viele Seiten einer Textebene werden durchsucht
OCR_DPI = 200
OCR_PAGES = 3           # höchstens so viele Seiten je Anfrage selbst lesen
MIN_WORDS = 5           # weniger Wörter: Die Seite hat keine brauchbare Textebene
MAX_HITS = 200          # je Seite, gegen Allerweltswörter

_render = threading.BoundedSemaphore(3)
_ocr = threading.BoundedSemaphore(1)     # Texterkennung immer nur einmal gleichzeitig


class Busy(Exception):
    """Gerade zu viele Anfragen – die App zeigt dann weiter den Textausschnitt."""


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def h(self) -> float: return self.y1 - self.y0
    @property
    def cy(self) -> float: return (self.y0 + self.y1) / 2


@dataclass
class Page:
    number: int          # ab 1
    width: float
    height: float
    words: list[Word]


@dataclass
class Spot:
    page: Page
    box: tuple[float, float, float, float]      # Ausschnitt: links, oben, rechts, unten
    marks: list[Word]
    score: tuple


# ---------- Wörter vergleichen ----------

def fold(s: str) -> str:
    """Wie der Suchindex: ohne Groß/Klein und ohne Umlautpunkte; „ß“ = „ss“."""
    s = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", s).casefold())
    return "".join(c for c in s if not unicodedata.combining(c))


def terms(q: str) -> list[list[str]]:
    """Suchwörter wie in db.search_where, je Wort alle Schreibweisen."""
    out = []
    for t in db.fts_terms(q)[0]:
        for w in t[1:-2].replace("-", " ").replace("/", " ").split():
            vs = list(dict.fromkeys(fold(v) for v in db._variants(w)))
            if vs and vs not in out:
                out.append(vs)
    return out[:12]


def _match(word: str, variants: list[str]) -> int:
    """0 = nein, 1 = steckt im Wort oder am Anfang, 2 = genau das Wort."""
    f = fold(word)
    toks = [t for t in re.split(r"[\W_]+", f) if t]
    best = 0
    for v in variants:
        if v in toks:
            return 2
        if any(t.startswith(v) for t in toks) or (not v.isalnum() and v in f) \
                or (len(v) >= db.TRIGRAM_MIN and not v.isdigit() and v in f):
            best = 1
    return best


# ---------- Wortpositionen ----------

_PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.S)
_WORD = re.compile(r'<word xMin="(-?[\d.]+)" yMin="(-?[\d.]+)" xMax="(-?[\d.]+)" yMax="(-?[\d.]+)">(.*?)</word>', re.S)


def parse_bbox(xml: str, rotated: frozenset[int] = frozenset()) -> list[Page]:
    """rotated: quer gespeicherte Seiten – `pdftotext` nennt dort die Maße ungedreht, die Wörter aber gedreht."""
    pages = []
    for i, m in enumerate(_PAGE.finditer(xml), 1):
        words = [Word(html.unescape(w[5]), *(float(v) for v in w.groups()[:4])) for w in _WORD.finditer(m[3])]
        w, h = float(m[1]), float(m[2])
        pages.append(Page(i, h, w, words) if i in rotated else Page(i, w, h, words))
    return pages


_ROT = re.compile(r"^Page\s+(\d+) rot:\s+(\d+)", re.M)


def pdf_pages(pdf: Path) -> list[Page]:
    info = subprocess.run(["pdfinfo", "-f", "1", "-l", str(MAX_PAGES), str(pdf)], check=True, capture_output=True, timeout=60,
                          env=processing.tool_env()).stdout.decode("utf-8", "replace")
    rotated = frozenset(int(n) for n, deg in _ROT.findall(info) if int(deg) % 180)
    out = subprocess.run(["pdftotext", "-bbox", "-cropbox", "-l", str(MAX_PAGES), "-enc", "UTF-8", str(pdf), "-"],
                         check=True, capture_output=True, timeout=60, env=processing.tool_env()).stdout
    return parse_bbox(out.decode("utf-8", "replace"), rotated)


def parse_tsv(tsv: str, scale: float) -> list[Word]:
    """Ausgabe von `tesseract … tsv`; scale: Punkte je Pixel. Unsichere Wörter bleiben draußen."""
    words = []
    for line in tsv.splitlines()[1:]:
        c = line.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        try:
            x, y, w, h, conf = (float(v) for v in c[6:11])
        except ValueError:
            continue
        if conf >= 30 and w > 0 and h > 0:
            words.append(Word(c[11].strip(), x * scale, y * scale, (x + w) * scale, (y + h) * scale))
    return words


def ocr_page(pdf: Path, number: int) -> list[Word]:
    with tempfile.TemporaryDirectory() as tmp:
        prefix = Path(tmp) / "p"
        env = processing.tool_env()
        subprocess.run(["pdftoppm", "-f", str(number), "-l", str(number), "-gray", "-png", "-r", str(OCR_DPI), "-cropbox",
                        "-singlefile", str(pdf), str(prefix)], check=True, timeout=60, env=env)
        tsv = subprocess.run(["tesseract", str(prefix) + ".png", "stdout", "-l", processing.ocr_langs(), "--dpi", str(OCR_DPI), "tsv"],
                             check=True, capture_output=True, timeout=90, env=env).stdout
    return parse_tsv(tsv.decode("utf-8", "replace"), 72 / OCR_DPI)


def cache_path(doc_id: int) -> Path:
    return config.DATA_DIR / "cache" / "words" / f"{doc_id}.json"


def _stamp(pdf: Path) -> str:
    st = pdf.stat()
    return f"{st.st_mtime_ns}-{st.st_size}"


def _cached(doc_id: int, pdf: Path) -> dict[str, list]:
    try:
        d = json.loads(cache_path(doc_id).read_text())
        return d["pages"] if d.get("stamp") == _stamp(pdf) else {}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def _remember(doc_id: int, pdf: Path, pages: dict[str, list]) -> None:
    p = cache_path(doc_id)
    try:
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"stamp": _stamp(pdf), "pages": pages}, ensure_ascii=False))
        tmp.replace(p)
    except OSError as e:
        log.warning("Wortpositionen nicht gespeichert: %s", type(e).__name__)


# ---------- Stelle finden ----------

def best_on_page(page: Page, want: list[list[str]]) -> Spot | None:
    hits: list[tuple[Word, int, int]] = []          # Wort, welches Suchwort, wie genau
    for w in page.words:
        if len(w.text) > 3 and w.h > w.x1 - w.x0:
            continue                                # steht senkrecht: als Ausschnitt nicht lesbar
        for i, vs in enumerate(want):
            if m := _match(w.text, vs):
                hits.append((w, i, m))
        if len(hits) >= MAX_HITS:
            break
    best = None
    for w, _, _ in hits:
        near = [h for h in hits if abs(h[0].cy - w.cy) < 2.2 * max(w.h, 1)]
        line = [h for h in near if abs(h[0].cy - w.cy) < 0.6 * max(w.h, 1)]
        value = any(o.x0 > w.x0 and abs(o.cy - w.cy) < 0.6 * max(w.h, 1) and re.search(r"\d", o.text) for o in page.words)
        exact = len({i for _, i, m in near if m == 2})
        # Zuerst alle Suchwörter beisammen, dann genaue Wörter, dann eine Zeile mit einer Nummer oder einem Betrag dahinter
        score = (len({i for _, i, _ in near}), len({i for _, i, _ in line}), exact, value)
        if best is None or score > best.score:
            best = Spot(page, crop_box(page, w), [], score)
    if best:
        l, t, r, b = best.box
        best.marks = list({id(h[0]): h[0] for h in hits if h[0].x0 < r and h[0].x1 > l and t < h[0].cy < b}.values())
    return best


def crop_box(page: Page, w: Word) -> tuple[float, float, float, float]:
    """Ausschnitt um das Wort: so groß, dass man ihn auf dem iPhone gut liest, und mit dem, was dahinter steht."""
    line = sorted((o for o in page.words if abs(o.cy - w.cy) < 0.6 * max(w.h, 1)), key=lambda o: o.x0)
    size = max([o.h for o in line] + [w.h])          # bei selbst gelesenen Scans ist „KA“ niedriger als „Kg“
    width = min(page.width, max(page.width * 0.3, min(page.width * 0.5, size * 24), (w.x1 - w.x0) * 1.3))
    pad = width * 0.05
    # Am liebsten ab Zeilenanfang, sonst das Wort weit links, damit Platz für die Nummer dahinter bleibt
    left = line[0].x0 - pad if line and w.x1 - line[0].x0 < width * 0.55 else w.x0 - width * 0.2
    # „Gesamtbetrag ……… 824,00 €“: Der Wert steht weit rechts – dann breiter schneiden
    after = [i for i, o in enumerate(line) if o.x0 >= w.x1 and re.search(r"\d", o.text)]
    if after:
        end = line[after[0]].x1
        prev = line[after[0]]
        for o in line[after[0] + 1:after[0] + 3]:      # „139,90 EUR“, „DE12 3456 7890“: was dicht dahinter steht, gehört dazu
            if o.x0 - end > w.h or prev.text[-1:] in ",;.":
                break
            end, prev = o.x1, o
        if end + pad > left + width:
            left = max(left, w.x0 - pad)
            width = min(page.width, max(width, end + pad - left))
    left = max(0.0, min(left, page.width - width))
    height = min(page.height, width * RATIO)
    top = max(0.0, min(w.cy - height / 2, page.height - height))
    return (left, top, left + width, top + height)


def _best(pages: list[Page], want) -> Spot | None:
    best = None
    full = (len(want), len(want), len(want), True)
    for p in pages:
        s = best_on_page(p, want)
        if s and (best is None or s.score > best.score):
            best = s
            if s.score >= full:
                break
    return best


def _page_order(text: str, want, numbers: list[int], count: int) -> list[int]:
    """Seiten ohne Textebene: zuerst die, auf der die Stelle nach dem gespeicherten Text etwa stehen müsste."""
    f = fold(text or "")
    at = [i for vs in want for v in vs if (i := f.find(v)) >= 0]
    guess = 1 + (min(at) / max(len(f), 1)) * count if at else 1
    return sorted(numbers, key=lambda n: abs(n + 0.5 - guess))


def find(doc_id: int, pdf: Path, q: str, text: str = "") -> Spot | None:
    want = terms(q)
    if not want:
        return None
    pages = pdf_pages(pdf)
    spot = _best([p for p in pages if len(p.words) >= MIN_WORDS], want)
    bare = {p.number: p for p in pages if len(p.words) < MIN_WORDS}
    if spot or not bare:
        return spot
    known = _cached(doc_id, pdf)

    def read(n: int) -> Page:
        return Page(n, bare[n].width, bare[n].height, [Word(*w) for w in known[str(n)]])

    order = _page_order(text, want, list(bare), len(pages))
    spot = _best([read(n) for n in order if str(n) in known], want)
    if spot:
        return spot
    todo = [n for n in order if str(n) not in known][:OCR_PAGES]
    if not todo:
        return None
    if not _ocr.acquire(timeout=20):
        raise Busy
    try:
        known = {**known, **_cached(doc_id, pdf)}        # inzwischen vielleicht schon von einer anderen Anfrage gelesen
        for n in todo:
            if str(n) not in known:
                known[str(n)] = [[w.text, *(round(v, 1) for v in (w.x0, w.y0, w.x1, w.y1))] for w in ocr_page(pdf, n)]
                _remember(doc_id, pdf, known)
            if spot := _best([read(n)], want):
                return spot
    finally:
        _ocr.release()
    return None


# ---------- Bild ----------

def render_crop(pdf: Path, number: int, box: tuple[float, float, float, float], width: int) -> Image.Image:
    l, t, r, b = box
    k = width / (r - l)
    with tempfile.TemporaryDirectory() as tmp:
        prefix = Path(tmp) / "c"
        subprocess.run(["pdftoppm", "-f", str(number), "-l", str(number), "-png", "-r", f"{72 * k:.3f}", "-cropbox", "-singlefile",
                        "-x", str(round(l * k)), "-y", str(round(t * k)), "-W", str(width), "-H", str(round((b - t) * k)),
                        str(pdf), str(prefix)], check=True, timeout=60, env=processing.tool_env())
        with Image.open(str(prefix) + ".png") as im:
            return im.convert("RGB")


def image(pdf: Path, spot: Spot) -> bytes:
    l, t, r, b = spot.box
    k = OUT_W / (r - l)
    im = render_crop(pdf, spot.page.number, spot.box, OUT_W)
    pen = Image.new("RGB", im.size, "white")
    draw = ImageDraw.Draw(pen)
    for w in spot.marks:
        px, py = w.h * 0.14, w.h * 0.1
        draw.rounded_rectangle([(w.x0 - px - l) * k, (w.y0 - py - t) * k, (w.x1 + px - l) * k, (w.y1 + py - t) * k],
                               radius=max(2, w.h * k * 0.18), fill=MARK)
    out = io.BytesIO()
    ImageChops.multiply(im, pen).save(out, "JPEG", quality=82)      # wie ein Textmarker: Die Schrift bleibt schwarz
    return out.getvalue()


def cutout(doc_id: int, pdf: Path, q: str, text: str = "") -> tuple[bytes, dict] | None:
    """(JPEG, {"page": 1, "marks": [[x, y, Breite, Höhe] als Anteil der Seite]}) oder None, wenn die Stelle nicht zu finden ist."""
    if not _render.acquire(timeout=20):
        raise Busy
    try:
        spot = find(doc_id, pdf, q, text)
        if not spot:
            return None
        p = spot.page
        marks = [[round(v, 4) for v in (w.x0 / p.width, w.y0 / p.height, (w.x1 - w.x0) / p.width, w.h / p.height)]
                 for w in spot.marks[:20]]
        return image(pdf, spot), {"page": p.number, "marks": marks}
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Fundstelle in Dokument %s nicht darstellbar: %s", doc_id, type(e).__name__)
        return None
    finally:
        _render.release()
