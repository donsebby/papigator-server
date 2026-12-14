"""Cloud-OCR (14.12.2026): Scans zusätzlich von Mistral OCR lesen lassen – **optional, Standard aus**.

Papigator liest Scans sonst nur lokal (Tesseract über ocrmypdf). Bei schwierigen Vorlagen (Handschrift, Tabellen,
schlechte Fotos) erkennt ein großes Modell oft deutlich mehr. Regeln:

- Aus, bis ein Admin es in den Einstellungen ausdrücklich einschaltet (mit Hinweis, dass Scans dann an Mistral in
  der EU gehen) und einen eigenen API-Schlüssel hinterlegt. Geprüft wird bei **jedem** Dokument, nicht nur beim Speichern.
- Der Schlüssel liegt nur verschlüsselt (`security.encrypt`), wird nie zurückgegeben und nie geloggt.
- Nur für Scans ohne brauchbare Textebene, und **zusätzlich** zur lokalen OCR: ocrmypdf legt weiter die Textebene ins
  PDF (Suche im PDF, Kopieren), der Text von Mistral ersetzt nur den Text für Suche und KI, wenn er mehr enthält.
- Klappt die Anfrage nicht (offline, Schlüssel falsch, Limit), bleibt einfach der lokale Text – nie ein Fehler am Dokument.
- Nichts vom Inhalt ins Log, nur Dokument-Nummer, Seiten und Dauer.
- Nicht für Eingeworfenes über Briefkasten-Links: Das haben Fremde geschickt, ohne zu wissen, dass es in eine Cloud geht.
- In der öffentlichen Demo nicht einstellbar (`PATCH /settings` ist dort ganz gesperrt).

Schnittstelle laut docs.mistral.ai (gelesen 14.12.2026): POST /v1/ocr mit
`{"model": "mistral-ocr-latest", "document": {"type": "document_url", "document_url": "data:application/pdf;base64,…"}}`,
Antwort `pages[].markdown`; höchstens 50 MB und 1000 Seiten je Dokument. EU-Server: api.eu.mistral.ai.
"""
import base64
import logging
import re
import time
from pathlib import Path

import httpx

from . import security
from .db import get_setting, set_setting

log = logging.getLogger("papigator.cloudocr")

URL = "https://api.eu.mistral.ai/v1/ocr"
HOST = "api.eu.mistral.ai"
MODEL = "mistral-ocr-latest"
MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 1000
TIMEOUT = 180
_transport: httpx.BaseTransport | None = None      # Tests setzen hier eine Attrappe ein

_IMAGE_REF = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def settings(con) -> dict:
    return {"cloud_ocr": get_setting(con, "cloud_ocr", "0") == "1",
            "cloud_ocr_key_set": bool(get_setting(con, "cloud_ocr_key", "")),
            "cloud_ocr_host": HOST}


def save(con, enabled: bool | None, key: str | None) -> None:
    if key is not None:
        set_setting(con, "cloud_ocr_key", security.encrypt(key.strip()) if key.strip() else "")
    if enabled is not None:
        set_setting(con, "cloud_ocr", "1" if enabled else "0")
        if enabled:
            log.info("Cloud-OCR eingeschaltet (%s)", HOST)


def active_key(con) -> str | None:
    """Schlüssel nur, wenn Cloud-OCR eingeschaltet ist – sonst None (dann gar keine Anfrage)."""
    if get_setting(con, "cloud_ocr", "0") != "1":
        return None
    return security.decrypt(get_setting(con, "cloud_ocr_key", "")) or None


def to_text(answer: dict) -> str:
    """Seiten-Markdown zu einem Text; Bildverweise (![img-0.jpeg](img-0.jpeg)) fallen weg."""
    pages = sorted(answer.get("pages") or [], key=lambda p: p.get("index", 0))
    parts = [_IMAGE_REF.sub("", p.get("markdown") or "").strip() for p in pages]
    return "\n\n".join(p for p in parts if p).strip()


def recognize(pdf: Path, key: str, pages: int, doc_id: int | None = None) -> str:
    """Text von Mistral OCR. Leerer Text, wenn das Dokument zu groß ist oder die Anfrage scheitert."""
    size = pdf.stat().st_size
    if size > MAX_BYTES or pages > MAX_PAGES:
        log.info("Dokument %s: zu groß für Cloud-OCR (%d Seiten, %d MB)", doc_id, pages, size // 1_000_000)
        return ""
    body = {"model": MODEL, "document": {"type": "document_url", "document_url":
                                         "data:application/pdf;base64," + base64.b64encode(pdf.read_bytes()).decode()}}
    t0 = time.monotonic()
    try:
        with httpx.Client(timeout=TIMEOUT, transport=_transport) as c:
            r = c.post(URL, json=body, headers={"Authorization": f"Bearer {key}"})
        if r.status_code != 200:
            log.warning("Dokument %s: Cloud-OCR antwortet mit %s – lokaler Text bleibt", doc_id, r.status_code)
            return ""
        text = to_text(r.json())
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:   # auch unerwartete Antworten
        log.warning("Dokument %s: Cloud-OCR nicht erreichbar (%s) – lokaler Text bleibt", doc_id, type(e).__name__)
        return ""
    log.info("Dokument %s: Cloud-OCR fertig (%d Seiten, %d ms)", doc_id, pages, (time.monotonic() - t0) * 1000)
    return text
