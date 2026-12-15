"""OCR-Sprachen: nur installierte werden benutzt und gespeichert (eine fehlende ließe jede OCR scheitern)."""
from app import processing


def _installed(monkeypatch, langs):
    import time
    monkeypatch.setattr(processing, "_installed_langs", langs)
    monkeypatch.setattr(processing, "_installed_at", time.monotonic())


def test_split_accepts_plus_comma_space():
    assert processing.split_ocr_langs(" deu+eng, fra  ita ") == ["deu", "eng", "fra", "ita"]
    assert processing.split_ocr_langs("") == []


def test_unknown_languages_are_skipped(admin, monkeypatch):
    _installed(monkeypatch, ["deu", "eng", "fra"])
    from app import config
    monkeypatch.setattr(config, "llm_config", lambda: {"ocr_langs": "deu+xyz+fra"})
    assert processing.ocr_langs() == "deu+fra"
    monkeypatch.setattr(config, "llm_config", lambda: {"ocr_langs": "xyz"})
    assert processing.ocr_langs() == "deu+eng"


def test_without_language_list_setting_stays(admin, monkeypatch):
    _installed(monkeypatch, [])
    from app import config
    monkeypatch.setattr(config, "llm_config", lambda: {"ocr_langs": "deu+fra"})
    assert processing.ocr_langs() == "deu+fra"


def test_settings_reject_missing_language(admin, monkeypatch):
    _installed(monkeypatch, ["deu", "eng", "fra", "ita", "nld", "spa"])
    r = admin.patch("/settings", json={"ocr_langs": "deu+klingon"})
    assert r.status_code == 400 and "klingon" in r.json()["detail"]
    r = admin.patch("/settings", json={"ocr_langs": " deu, eng+fra "})
    assert r.status_code == 200
    s = admin.get("/settings").json()
    assert s["ocr_langs"] == "deu+eng+fra"
    assert s["ocr_installed"] == ["deu", "eng", "fra", "ita", "nld", "spa"]


def test_language_list_expires(monkeypatch):
    """Ein nachinstalliertes Sprachpaket erscheint ohne Neustart (höchstens LANGS_TTL Sekunden später)."""
    import subprocess
    import time
    monkeypatch.setattr(processing, "_installed_langs", ["deu"])
    # Nicht 0.0: monotonic() zählt ab Systemstart, eine frische CI-Maschine läuft evtl. noch keine LANGS_TTL Sekunden.
    monkeypatch.setattr(processing, "_installed_at", time.monotonic() - processing.LANGS_TTL - 1)
    out = subprocess.CompletedProcess([], 0, stdout="List of available languages (3):\ndeu\nfra\nosd\n", stderr="")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: out)
    assert processing.installed_ocr_langs() == ["deu", "fra"]
