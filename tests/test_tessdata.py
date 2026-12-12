"""OCR-Sprachen nachladen (08.12.2026): nur aus dem Katalog, nur mit passender Prüfsumme, nur für Admins.
Ohne nachgeladene Sprache bleibt Tesseract unverändert (kein TESSDATA_PREFIX). Kein Netz in Tests."""
import hashlib

import httpx
import pytest

from app import processing, tessdata

DATA = b"erfundene Sprachdatei " * 100


def _sha(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


@pytest.fixture
def tess(admin, tmp_path, monkeypatch):
    """Erfundener System-Datenordner mit deu/eng/osd, configs und pdf.ttf; Downloads aus einem Fake-Netz."""
    system = tmp_path / "system-tessdata"
    (system / "configs").mkdir(parents=True)
    (system / "configs" / "hocr").write_text("tessedit_create_hocr 1")
    for name in ("deu", "eng", "osd"):
        (system / f"{name}.traineddata").write_bytes(b"x")
    (system / "pdf.ttf").write_bytes(b"x")
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    monkeypatch.setattr(tessdata, "_system", str(system))
    monkeypatch.setattr(tessdata, "_ready", None)
    monkeypatch.setitem(tessdata.CATALOG, "pol", (len(DATA), _sha(DATA)))
    monkeypatch.setattr(processing, "installed_ocr_langs",
                        lambda: sorted({"deu", "eng"} | set(tessdata.downloaded())))
    served = {"body": DATA, "status": 200, "urls": []}

    def handler(request):
        served["urls"].append(str(request.url))
        if served["status"] is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(served["status"], content=served["body"])
    monkeypatch.setattr(tessdata, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return served


def test_nothing_downloaded_leaves_tesseract_alone(tess):
    assert tessdata.prefix() is None
    assert "TESSDATA_PREFIX" not in processing.tool_env()


def test_download_activates_and_links_system_files(admin, tess):
    r = admin.post("/settings/ocr-languages/pol")
    assert r.status_code == 200, r.text
    assert tess["urls"] == ["https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/pol.traineddata"]
    d = tessdata.user_dir()
    assert (d / "pol.traineddata").read_bytes() == DATA
    for name in ("deu.traineddata", "eng.traineddata", "osd.traineddata", "pdf.ttf", "configs"):
        assert (d / name).exists(), name            # osd für --rotate-pages, configs für hocr/pdf-Ausgabe
    assert (d / "configs" / "hocr").exists()
    assert processing.tool_env()["TESSDATA_PREFIX"] == str(d)
    body = r.json()
    pol = next(x for x in body["languages"] if x["code"] == "pol")
    assert pol == {"code": "pol", "size": len(DATA), "installed": True, "removable": True}
    assert body["ocr_langs"].split("+")[-1] == "pol"
    assert admin.get("/settings").json()["ocr_langs"].endswith("+pol")
    assert not list(d.glob("*.tmp"))


def test_already_installed_is_only_switched_on(admin, tess):
    admin.patch("/settings", json={"ocr_langs": "deu"})
    r = admin.post("/settings/ocr-languages/eng")
    assert r.status_code == 200 and r.json()["ocr_langs"] == "deu+eng"
    assert tess["urls"] == []                           # eingebaut → kein Download


@pytest.mark.parametrize("change,detail", [
    ({"body": DATA[:-1] + b"?"}, "Prüfsumme"),
    ({"body": DATA + b"mehr"}, "größer"),
    ({"status": 404}, "GitHub"),
    ({"status": None}, "GitHub"),
])
def test_bad_download_is_rejected(admin, tess, change, detail):
    tess.update(change)
    r = admin.post("/settings/ocr-languages/pol")
    assert r.status_code == 503 and detail in r.json()["detail"]
    d = tessdata.user_dir()
    assert not (d / "pol.traineddata").exists() and not list(d.glob("*.tmp"))
    assert tessdata.prefix() is None
    assert "pol" not in admin.get("/settings").json()["ocr_langs"]


@pytest.mark.parametrize("code", ["klingon", "..%2F..%2Fetc", "osd", "equ"])
def test_only_catalog_languages(admin, tess, code):
    assert admin.post(f"/settings/ocr-languages/{code}").status_code == 404
    assert tess["urls"] == []


def test_remove_downloaded_only(admin, tess):
    assert admin.post("/settings/ocr-languages/pol").status_code == 200
    assert admin.delete("/settings/ocr-languages/deu").status_code == 400     # eingebaut
    r = admin.delete("/settings/ocr-languages/pol")
    assert r.status_code == 200
    assert "pol" not in r.json()["ocr_langs"]
    d = tessdata.user_dir()
    assert not (d / "pol.traineddata").exists()
    assert not any(p.is_symlink() for p in d.iterdir())
    assert tessdata.prefix() is None and "TESSDATA_PREFIX" not in processing.tool_env()
    assert admin.delete("/settings/ocr-languages/pol").status_code == 400


def test_operator_prefix_wins(admin, tess, monkeypatch, tmp_path):
    monkeypatch.setenv("TESSDATA_PREFIX", str(tmp_path / "eigener-ordner"))
    r = admin.post("/settings/ocr-languages/pol")
    assert r.status_code == 503 and "TESSDATA_PREFIX" in r.json()["detail"]
    assert tess["urls"] == []
    assert admin.get("/settings/ocr-languages").json()["can_download"] is False


def test_relinks_after_system_folder_moves(admin, tess, tmp_path, monkeypatch):
    assert admin.post("/settings/ocr-languages/pol").status_code == 200
    moved = tmp_path / "neues-system"
    (tmp_path / "system-tessdata").rename(moved)          # Image-Update: anderer Pfad
    monkeypatch.setattr(tessdata, "_system", str(moved))
    assert tessdata.assemble()
    d = tessdata.user_dir()
    assert (d / "deu.traineddata").resolve() == (moved / "deu.traineddata").resolve()
    assert (d / "pol.traineddata").read_bytes() == DATA


def test_catalog_matches_tessdata_fast():
    assert len(tessdata.CATALOG) >= 120
    assert {"deu", "eng", "fra", "pol", "frk", "chi_sim"} <= set(tessdata.CATALOG)
    assert "osd" not in tessdata.CATALOG and "equ" not in tessdata.CATALOG
    assert tessdata.CATALOG["deu"][1] == "97ed7b2b60f2771c07040660ef0f6daf596dc7bf"   # = Debians tesseract-ocr-deu
