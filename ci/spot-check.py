"""Fundstelle mit den echten Werkzeugen prüfen (Poppler, Tesseract) – im fertigen Image:
   docker run --rm --entrypoint /venv/bin/python -e PYTHONPATH=/app -v "$PWD/ci:/ci:ro" -v "$PWD/out:/out" <image> /ci/spot-check.py /out
Geprüft: Textebene, gedrehte Seite, beschnittene Seite, Scan ohne Textebene. Mit Ordner landen die Ausschnitte dort."""
import io
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("PAPIGATOR_DATA", tempfile.mkdtemp())
os.environ.setdefault("PAPIGATOR_TOKEN", "spot-check")
from PIL import Image  # noqa: E402
from pypdf import PdfReader, PdfWriter  # noqa: E402
from pypdf.generic import RectangleObject  # noqa: E402
from app import config, db, spot  # noqa: E402

LINES = ["Autohaus Beispiel GmbH", "Alex Muster, Lindenweg 12, 76137 Karlsruhe", "", "Rechnung 59179   Datum 09.03.2026",
         "Fahrzeug Avero K4 Kombi   Kennzeichen KA-AM 512   Kilometerstand 64.930", "Hauptuntersuchung und Abgasuntersuchung", "", "Zahlbar bis 23.03.2026"]


def pdf(path: Path, turned: str = "") -> None:
    body = turned + " BT /F1 10 Tf 15 TL 60 780 Td " + " ".join(f"({l}) Tj T*" for l in LINES) + " ET BT /F1 10 Tf 60 600 Td (Gesamtbetrag) Tj ET BT /F1 10 Tf 480 600 Td (139,90 EUR) Tj ET"
    s = body.encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(s) + s + b"\nendstream", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, off = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        off.append(len(out)); out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in off) + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x
    path.write_bytes(out)


def variant(src: Path, dst: Path, rotate=0, crop=None) -> None:
    w = PdfWriter(); p = w.add_page(PdfReader(str(src)).pages[0])
    if rotate: p.rotate(rotate)
    if crop: p.cropbox = RectangleObject(crop)
    with open(dst, "wb") as f: w.write(f)


def marked(im: Image.Image) -> tuple[int, int]:
    """Gelbe und dunkle Pixel im gelben Kasten – ohne Schrift darunter läge die Markierung daneben."""
    px = im.load(); ys = [(x, y) for y in range(im.height) for x in range(im.width) if px[x, y][2] < 170 and px[x, y][0] > 200]
    if not ys: return 0, 0
    x0, x1, y0, y1 = min(x for x, _ in ys), max(x for x, _ in ys), min(y for _, y in ys), max(y for _, y in ys)
    return len(ys), sum(1 for y in range(y0, y1) for x in range(x0, x1) if sum(px[x, y]) < 200)


def main() -> int:
    config.ensure_dirs()
    db.init_db()
    tmp, out, bad = Path(tempfile.mkdtemp()), Path(sys.argv[1]) if len(sys.argv) > 1 else None, 0
    pdf(tmp / "text.pdf")
    # Quer gespeichert und per /Rotate aufrecht angezeigt – so kommen Querformate und gedrehte Scans an
    for r, m in ((90, "0 1 -1 0 595 0 cm 1 0 0 1 0 -240 cm"), (270, "0 -1 1 0 0 842 cm 1 0 0 1 0 -240 cm")):
        pdf(tmp / "raw.pdf", m); variant(tmp / "raw.pdf", tmp / f"quer{r}.pdf", rotate=r)
    variant(tmp / "text.pdf", tmp / "crop.pdf", crop=[40, 400, 560, 830])
    page = spot.render_crop(tmp / "text.pdf", 1, (0, 0, 595, 842), 1654)
    page.save(tmp / "scan.pdf", resolution=200)
    for i, name in enumerate(["text", "quer90", "quer270", "crop", "scan"], 1):
        for q in ("Kennzeichen", "Gesamtbetrag"):
            t0 = time.time(); hit = spot.cutout(i, tmp / f"{name}.pdf", q, " ".join(LINES)); dt = time.time() - t0
            yellow, ink = marked(Image.open(io.BytesIO(hit[0])).convert("RGB")) if hit else (0, 0)
            ok = yellow > 1000 and ink > 300
            bad += not ok
            print(f"{'ok  ' if ok else 'FEHLT'} {name:8} {q:13} {dt:5.2f} s  gelb {yellow}, Schrift {ink}  {hit[1] if hit else ''}")
            if out and hit: (out / f"{name}-{q}.jpg").write_bytes(hit[0])
    return bad


sys.exit(1 if main() else 0)
