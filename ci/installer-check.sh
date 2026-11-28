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
tesseract --list-langs 2>&1 | grep -qx deu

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
def call(path, data=None, token=None, ctype="application/json"):
    req = urllib.request.Request(B + path, data=data, method="POST" if data is not None else "GET")
    if token: req.add_header("Authorization", "Bearer " + token)
    if data is not None: req.add_header("Content-Type", ctype)
    with urllib.request.urlopen(req, timeout=30) as r: return json.load(r)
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
PY
echo "installer check passed ($(curl -fs http://127.0.0.1:8000/ping))"
