#!/usr/bin/env bash
# proxmox/install.sh on a fresh Debian 13 (as in a Proxmox VE container), run as root in a debian:trixie
# container from the repository root: install, run again as an update, then start the server the way the
# systemd unit does (containers in CI have no systemd) and check that it answers and OCR is complete.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq --no-install-recommends tar gzip >/dev/null

tar -czf /tmp/papigator-src.tgz --exclude=.git .
PAPIGATOR_TARBALL=/tmp/papigator-src.tgz bash proxmox/install.sh
echo "== second run (update) =="
PAPIGATOR_TARBALL=/tmp/papigator-src.tgz bash proxmox/install.sh

test -x /usr/local/sbin/papigator-update
test "$(stat -c '%U:%G %a' /etc/papigator.env)" = "root:papigator 640"
test "$(stat -c '%U' /var/lib/papigator)" = papigator
grep -q '^PAPIGATOR_SECRET_KEY=.\{40,\}' /etc/papigator.env
grep -q 'app.main:app --host 0.0.0.0 --port 8000' /etc/systemd/system/papigator.service
grep -q 'app.share_app:app --host 0.0.0.0 --port 8001' /etc/systemd/system/papigator-share.service
for l in deu eng fra ita spa nld; do tesseract --list-langs 2>&1 | grep -qx "$l"; done

cd /opt/papigator/server
set -a; . /etc/papigator.env; set +a
setpriv --reuid=papigator --regid=papigator --init-groups \
  /opt/papigator/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 > /tmp/papigator.log 2>&1 &
for _ in $(seq 1 60); do curl -fs http://127.0.0.1:8000/ping >/dev/null 2>&1 && break; sleep 1; done
curl -fs http://127.0.0.1:8000/ping | grep -q '"needs_setup":true' || { cat /tmp/papigator.log; exit 1; }
test "$(curl -fs -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/app/)" = 200
/opt/papigator/venv/bin/python -c "import ocrmypdf, zeroconf"

# first admin via the setup token, then a scanned PDF (image only) must come out with OCR text
PAPIGATOR_TOKEN=$PAPIGATOR_TOKEN /opt/papigator/venv/bin/python - <<'PY' || { tail -50 /tmp/papigator.log; exit 1; }
import io, json, os, time, urllib.request, uuid
from PIL import Image, ImageDraw, ImageFont
B = "http://127.0.0.1:8000"
def call(path, data=None, token=None, ctype="application/json", method=None, raw=False):
    req = urllib.request.Request(B + path, data=data, method=method or ("POST" if data is not None else "GET"))
    if token: req.add_header("Authorization", "Bearer " + token)
    if data is not None: req.add_header("Content-Type", ctype)
    with urllib.request.urlopen(req, timeout=60) as r: return r.read() if raw else json.load(r)
pw = "check-" + uuid.uuid4().hex
call("/users", json.dumps({"username": "check", "display_name": "Check", "password": pw}).encode(), os.environ["PAPIGATOR_TOKEN"])
tok = call("/auth/login", json.dumps({"username": "check", "password": pw}).encode())["token"]
img = Image.new("L", (1240, 1754), 255); d = ImageDraw.Draw(img); font = ImageFont.load_default(size=56)
for i, line in enumerate(["Rechnung Nummer 4711", "Installertest Papigator", "Gesamtbetrag 123,45 EUR"]):
    d.text((120, 200 + i * 110), line, fill=0, font=font)
pdf = io.BytesIO(); img.save(pdf, "PDF", resolution=150)
b = uuid.uuid4().hex
body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"scan.pdf\"\r\n"
        f"Content-Type: application/pdf\r\n\r\n").encode() + pdf.getvalue() + f"\r\n--{b}--\r\n".encode()
doc = call("/documents", body, tok, f"multipart/form-data; boundary={b}")["id"]
for _ in range(90):
    st = call(f"/documents/{doc}", token=tok)["status"]
    if st in ("done", "error"): break
    time.sleep(2)
assert st == "done", f"processing status {st}"
text = call(f"/documents/{doc}?include_text=true", token=tok)["text"]
assert "installertest" in text.lower(), text[:300]
print("OCR ok")

# Seiten mit den echten Werkzeugen (pdftoppm, 08.12.2026): leere Rückseite beim Eingang weg, Seitenbild, Drehen,
# Zurückholen. In den Server-Tests sind diese Werkzeuge Attrappen.
def wait_done(i):
    for _ in range(90):
        d = call(f"/documents/{i}", token=tok)
        if d["status"] in ("done", "error"): return d
        time.sleep(2)
    return d
call("/settings", json.dumps({"blank_pages": True}).encode(), tok, method="PATCH")
pages = [img.copy(), Image.new("L", (1240, 1754), 252), img.copy()]
ImageDraw.Draw(pages[1]).point([(300, 400), (700, 900)], fill=90)          # Staub auf der leeren Rückseite
ImageDraw.Draw(pages[2]).text((120, 1500), "Seite 3 von 3", fill=0, font=font)
pdf = io.BytesIO(); pages[0].save(pdf, "PDF", resolution=150, save_all=True, append_images=pages[1:])
body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"duplex.pdf\"\r\n"
        f"Content-Type: application/pdf\r\n\r\n").encode() + pdf.getvalue() + f"\r\n--{b}--\r\n".encode()
dup = call("/documents", body, tok, f"multipart/form-data; boundary={b}")["id"]
d = wait_done(dup)
assert d["status"] == "done" and d["page_count"] == 2, (d["status"], d["page_count"])
assert d["pages_restorable"] is True
assert any(e["field"] == "blank_removed" for e in call(f"/documents/{dup}/history", token=tok))
jpg = call(f"/documents/{dup}/pages/2", token=tok, raw=True)
assert jpg[:3] == b"\xff\xd8\xff", jpg[:20]
r = call(f"/documents/{dup}/pages", json.dumps({"pages": [{"page": 2, "rotate": 90}, {"page": 1}]}).encode(), tok)
assert r["page_count"] == 2, r
call(f"/documents/{dup}/pages/restore", b"", tok)
d = wait_done(dup)
assert d["status"] == "done" and d["page_count"] == 3, (d["status"], d["page_count"])
print("pages ok")

# OCR-Sprache nachladen (08.12.2026): echte Datei von GitHub mit Prüfsumme, danach OCR über den gemeinsamen
# Datenordner (TESSDATA_PREFIX) – aufrecht mit Text, gedreht braucht osd, das nur verknüpft ist
def scan(image):
    buf = io.BytesIO(); image.save(buf, "PDF", resolution=150)
    bb = uuid.uuid4().hex
    body = (f"--{bb}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"scan.pdf\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n").encode() + buf.getvalue() + f"\r\n--{bb}--\r\n".encode()
    return wait_done(call("/documents", body, tok, f"multipart/form-data; boundary={bb}")["id"])
call("/settings", json.dumps({"duplicate_mode": "allow"}).encode(), tok, method="PATCH")   # gleiche Testseite mehrmals
assert call("/settings/ocr-languages", token=tok)["can_download"] is True
st = call("/settings/ocr-languages/lat", b"", tok)
assert "lat" in st["ocr_installed"] and st["ocr_langs"].split("+")[-1] == "lat", st
assert [l for l in st["languages"] if l["code"] == "lat"][0]["removable"] is True
d = scan(img)
assert d["status"] == "done", d["status"]
assert "installertest" in call(f"/documents/{d['id']}?include_text=true", token=tok)["text"].lower()
d = scan(img.rotate(90, expand=True, fillcolor=255))
assert d["status"] == "done", ("gedreht", d["status"])
st = call("/settings/ocr-languages/lat", None, tok, method="DELETE")
assert "lat" not in st["ocr_installed"] and "lat" not in st["ocr_langs"], st
d = scan(img)
assert d["status"] == "done", ("nach dem Entfernen", d["status"])
print("ocr language download ok")
PY
echo "installer check passed ($(curl -fs http://127.0.0.1:8000/ping))"
