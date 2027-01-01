"""Lokale Testinstanz ohne Poppler (z. B. auf dem Mac): Vorschaubild als schlichtes Platzhalterbild, sonst
unverändert (mit `pip install pypdfium2` echte Vorschaubilder). Aufruf aus dem Server-Ordner:  PAPIGATOR_DATA=… PAPIGATOR_TOKEN=… python demo/serve_without_poppler.py"""
import functools
import sys
import threading
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PIL import Image
from app import processing, spot

_pdfium = threading.RLock()

def _one_at_a_time(f):
    """pypdfium2 verträgt keine gleichzeitigen Aufrufe – der Testserver stürzte sonst bei mehreren Ausschnitten ab."""
    @functools.wraps(f)
    def run(*args):
        with _pdfium:
            return f(*args)
    return run

@_one_at_a_time
def _thumb(pdf, thumb):
    """Mit pypdfium2 (falls installiert) echte Vorschau der ersten Seite – für Screenshots –, sonst ein Platzhalter."""
    thumb.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pypdfium2
        page = pypdfium2.PdfDocument(str(pdf))[0]
        width = processing.config.llm_config()["thumb_width"]
        img = page.render(scale=width / page.get_width()).to_pil().convert("RGB")
        img.save(thumb, "JPEG", quality=85)
    except ImportError:
        Image.new("RGB", (300, 424), (240, 240, 235)).save(thumb, "JPEG")

@_one_at_a_time
def _words(pdf):
    """Ersatz für `pdftotext -bbox` (nur ungedrehte Seiten) – für die Fundstellen in der Suche."""
    import pypdfium2
    pages = []
    for n, page in enumerate(pypdfium2.PdfDocument(str(pdf)), 1):
        tp, (w, h), words, cur = page.get_textpage(), page.get_size(), [], None
        for i in range(tp.count_chars()):
            c = tp.get_text_range(i, 1)
            if not c.strip():
                cur = None
                continue
            l, b, r, t = tp.get_charbox(i, loose=True)
            if cur is None or abs(cur.y1 - (h - b)) > 4:
                cur = spot.Word("", l, h - t, r, h - b)
                words.append(cur)
            cur.text += c
            cur.x1, cur.y0, cur.y1 = max(cur.x1, r), min(cur.y0, h - t), max(cur.y1, h - b)
        pages.append(spot.Page(n, w, h, words))
    return pages

@_one_at_a_time
def _crop(pdf, number, box, width):
    import pypdfium2
    page = pypdfium2.PdfDocument(str(pdf))[number - 1]
    (w, h), (l, t, r, b) = page.get_size(), box
    return page.render(scale=width / (r - l), crop=(l, h - b, w - r, t)).to_pil().convert("RGB")

processing.make_thumbnail = _thumb
spot.pdf_pages, spot.render_crop = _words, _crop
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
