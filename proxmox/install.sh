#!/usr/bin/env bash
# Install or update the Papigator server on Debian 13 without Docker – inside an LXC container
# (see papigator.sh next to this file) or a plain VM.
#
#   bash install.sh            install the latest release (or update it, if already installed)
#   papigator-update           later: update to the latest release (installed by this script)
#
# Optional environment:
#   PAPIGATOR_VERSION=2026.11.28.1   a specific release instead of the latest
#   PAPIGATOR_TARBALL=/path/src.tgz  a local source archive (server folder as root) instead of a download
#
# Releases carry the source as papigator-server-<version>.tar.gz plus SHA256SUMS; the download must match its
# checksum, otherwise nothing is installed. Older releases without them use GitHub's source archive.
#
# Layout: code /opt/papigator/server, Python /opt/papigator/venv, data /var/lib/papigator,
# backups /var/backups/papigator, settings /etc/papigator.env, services papigator (+ papigator-share).
set -euo pipefail

REPO=donsebby/papigator-server
DOWNLOAD=${PAPIGATOR_DOWNLOAD:-https://github.com/$REPO/releases/download}
APP=/opt/papigator
DATA=/var/lib/papigator
BACKUP=/var/backups/papigator
ENVF=/etc/papigator.env
SVC_USER=papigator

say() { printf '\033[1;32m»\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root"
command -v apt-get >/dev/null || die "this script is for Debian (apt) systems"
if ! grep -q '^VERSION_ID="13"' /etc/os-release 2>/dev/null; then
  say "Warning: tested on Debian 13 – continuing anyway"
fi
export DEBIAN_FRONTEND=noninteractive
# pct exec / ssh pass the caller's locale (e.g. en_US.UTF-8), which a fresh container doesn't have – apt and perl
# then print a page of warnings. C.UTF-8 always exists.
export LANG=C.UTF-8 LC_ALL=C.UTF-8
unset LANGUAGE

# 1. System packages: Python and the OCR toolchain (same set as the Docker image)
say "Installing system packages …"
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  python3 python3-venv ca-certificates curl openssl \
  tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng tesseract-ocr-osd \
  tesseract-ocr-fra tesseract-ocr-ita tesseract-ocr-spa tesseract-ocr-nld \
  ghostscript qpdf unpaper pngquant poppler-utils >/dev/null

# 2. Source code of the chosen release
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
if [ -n "${PAPIGATOR_TARBALL:-}" ]; then
  say "Using local source $PAPIGATOR_TARBALL"
  cp "$PAPIGATOR_TARBALL" "$WORK/src.tgz"
else
  if [ -n "${PAPIGATOR_VERSION:-}" ]; then
    TAG="v${PAPIGATOR_VERSION#v}"
  else
    TAG=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" \
          | python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])') \
      || die "could not look up the latest release on GitHub"
  fi
  say "Downloading Papigator $TAG …"
  NAME="papigator-server-${TAG#v}.tar.gz"
  if curl -fsSL "$DOWNLOAD/$TAG/SHA256SUMS" -o "$WORK/SHA256SUMS" 2>/dev/null; then
    curl -fsSL "$DOWNLOAD/$TAG/$NAME" -o "$WORK/$NAME" || die "download of $NAME failed"
    WANT=$(awk -v n="$NAME" '$2 == n || $2 == "*" n {print $1}' "$WORK/SHA256SUMS")
    GOT=$(sha256sum "$WORK/$NAME" | cut -d' ' -f1)
    [ -n "$WANT" ] && [ "$WANT" = "$GOT" ] || die "checksum of $NAME does not match SHA256SUMS – nothing installed"
    say "Checksum OK"
    mv "$WORK/$NAME" "$WORK/src.tgz"
  else
    say "Release $TAG has no checksums (older release) – using GitHub's source archive"
    curl -fsSL "https://github.com/$REPO/archive/refs/tags/$TAG.tar.gz" -o "$WORK/src.tgz" \
      || die "download of $TAG failed"
  fi
fi
mkdir "$WORK/src"
tar -xzf "$WORK/src.tgz" -C "$WORK/src"
SRC=$(dirname "$(find "$WORK/src" -maxdepth 2 -name requirements.txt | head -1)")
[ -f "$SRC/app/main.py" ] || die "archive does not look like the Papigator server"

# 3. Service user and folders
if ! id "$SVC_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
fi
install -d -m 755 "$APP"
install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$DATA" "$BACKUP"

# 4. Code (swap in one step, keep the previous version as server.old) and Python packages
FRESH=1
[ -d "$APP/server" ] && FRESH=0
rm -rf "$APP/server.new" "$APP/server.old"
cp -a "$SRC" "$APP/server.new"
chown -R root:root "$APP/server.new"
if [ ! -x "$APP/venv/bin/python" ]; then
  say "Creating the Python environment …"
  python3 -m venv "$APP/venv"
fi
say "Installing Python packages (takes a few minutes the first time) …"
"$APP/venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip
# constraints.txt pins the exact versions this release was tested with
CONSTRAINTS=()
[ -f "$APP/server.new/constraints.txt" ] && CONSTRAINTS=(-c "$APP/server.new/constraints.txt")
"$APP/venv/bin/python" -m pip install -q --disable-pip-version-check -r "$APP/server.new/requirements.txt" "${CONSTRAINTS[@]}"
[ -d "$APP/server" ] && mv "$APP/server" "$APP/server.old"
mv "$APP/server.new" "$APP/server"

# 5. Settings: generated once, never overwritten
if [ ! -f "$ENVF" ]; then
  say "Writing $ENVF (secret key and first-run token) …"
  umask 027
  cat > "$ENVF" <<EOF
# Papigator settings – see the README (Configuration). Keep a copy of PAPIGATOR_SECRET_KEY in your
# password manager: without it, a restored backup cannot decrypt stored passwords (mail, AI keys).
PAPIGATOR_SECRET_KEY=$(openssl rand -base64 32)
PAPIGATOR_TOKEN=$(openssl rand -hex 24)
PAPIGATOR_DATA=$DATA
PAPIGATOR_BACKUP=$BACKUP
HOME=$DATA
EOF
  umask 022
  chown "root:$SVC_USER" "$ENVF"
  chmod 640 "$ENVF"
fi

# 6. Services (the share service for public /s/ links stays off until you enable it)
unit() {  # name, description, app module, port, extra lines
  cat > "/etc/systemd/system/$1.service" <<EOF
[Unit]
Description=$2
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$APP/server
EnvironmentFile=$ENVF
ExecStart=$APP/venv/bin/python -m uvicorn $3 --host 0.0.0.0 --port $4 --no-server-header
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$6
$5

[Install]
WantedBy=multi-user.target
EOF
}
unit papigator "Papigator" app.main:app 8000 "" "$DATA $BACKUP"
# The internet-facing share service never touches the backups (14.12.2026): no write access there
unit papigator-share "Papigator public share pages (/s/ only)" app.share_app:app 8001 \
  "# accepts files from strangers (upload boxes): limit memory and processes
MemoryMax=768M
TasksMax=64" "$DATA"

# 7. Update command for later
install -m 755 "$APP/server/proxmox/install.sh" /usr/local/sbin/papigator-update 2>/dev/null \
  || { [ -f "$0" ] && install -m 755 "$0" /usr/local/sbin/papigator-update; } || true

if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  if [ $FRESH = 1 ]; then
    systemctl enable --now papigator >/dev/null 2>&1
  else
    systemctl restart papigator
    if systemctl is-enabled -q papigator-share 2>/dev/null; then systemctl restart papigator-share; fi
  fi
  say "Waiting for the server …"
  for _ in $(seq 1 60); do
    if curl -fs http://127.0.0.1:8000/ping >/dev/null 2>&1; then break; fi
    sleep 2
  done
  curl -fs http://127.0.0.1:8000/ping >/dev/null || die "server did not start – see: journalctl -u papigator"
else
  say "No systemd running here – start the server with: systemctl start papigator"
fi

rm -rf "$APP/server.old"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$APP/server/app/version.py")
if [ $FRESH = 1 ]; then
  say "Papigator $VERSION is installed."
else
  say "Papigator updated to $VERSION."
fi
