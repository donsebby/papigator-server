"""Speicher-Angriffe (27.11.2026): eine kleine erste TIFF-Seite darf keine große zweite verstecken, und eine Mail
ohne Anhang wird nicht zu tausenden Seitenbildern."""
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from app import inbox, mail


def test_tiff_counts_every_frame(tmp_path):
    p = tmp_path / "x.tif"
    Image.new("1", (10, 10)).save(p, save_all=True, append_images=[Image.new("1", (40, 40))])
    with pytest.raises(inbox.TooManyPixels):
        inbox.images_to_pdf([p], max_pixels=1000)          # 100 + 1600 Pixel – vorher: 100 × 2 Seiten = 200
    out = inbox.images_to_pdf([p], max_pixels=5000)
    assert out.exists() and out.stat().st_size > 0


def test_single_page_limit(tmp_path, monkeypatch):
    """Eine einzelne riesige Seite scheitert schon am Dateikopf, auch wenn die Summe passen würde (27.12.2026)."""
    monkeypatch.setattr(inbox, "MAX_PAGE_PIXELS", 1000)
    p = tmp_path / "gross.png"
    Image.new("RGB", (40, 40)).save(p)
    with pytest.raises(inbox.TooManyPixels):
        inbox.images_to_pdf([p], max_pixels=10_000)


def test_pages_converted_one_by_one(tmp_path):
    """Mehrseitige TIFF plus Foto: alle Seiten in Reihenfolge, Ergebnis gleich bei gleicher Eingabe (Dubletten),
    keine Zwischendateien bleiben liegen."""
    from pypdf import PdfReader
    tif, jpg = tmp_path / "m.tif", tmp_path / "f.jpg"
    Image.new("L", (30, 40)).save(tif, save_all=True, append_images=[Image.new("RGB", (50, 20)), Image.new("1", (10, 10))])
    Image.new("RGB", (60, 80), "red").save(jpg)
    before = set(Path(tempfile.gettempdir()).iterdir())
    a, b = inbox.images_to_pdf([tif, jpg]), inbox.images_to_pdf([tif, jpg])
    assert a.read_bytes() == b.read_bytes()
    pages = PdfReader(a).pages
    assert len(pages) == 4
    assert [round(float(pg.mediabox.width) / 72 * 300) for pg in pages] == [30, 50, 10, 60]
    left = set(Path(tempfile.gettempdir()).iterdir()) - before - {a, b}
    assert not [f for f in left if f.suffix == ".pdf"]


def test_mail_body_pdf_is_capped():
    out = mail.text_to_pdf("Betreff", [], "x\n" * 50_000)
    from pypdf import PdfReader
    assert len(PdfReader(out).pages) <= 40
