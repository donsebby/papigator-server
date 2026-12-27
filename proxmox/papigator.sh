#!/usr/bin/env bash
# Papigator in a new LXC container on Proxmox VE (Debian 13, without Docker). Run on the Proxmox host as root:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/donsebby/papigator-server/main/proxmox/papigator.sh)"
#
# Asks once before creating anything. Defaults can be changed with environment variables, e.g.
#   CT_ID=130 CT_STORAGE=local-zfs CT_NET="ip=192.0.2.20/24,gw=192.0.2.1" bash papigator.sh
#
#   CT_ID        container ID                    (next free ID)
#   CT_HOSTNAME  host name                       (papigator)
#   CT_CORES     CPU cores                       (2)
#   CT_MEMORY    RAM in MB                       (2048 – OCR of large scans needs it)
#   CT_DISK      disk size in GB                 (16 – documents live here, grow it later if needed)
#   CT_STORAGE   storage for the disk            (local-lvm or local-zfs, else the first one for containers)
#   CT_TEMPLATE_STORAGE  storage for templates   (local)
#   CT_BRIDGE    network bridge                  (vmbr0)
#   CT_NET       IPv4 setting for net0           (ip=dhcp)
#   YES=1        do not ask
#
# Inside the container, install.sh does the actual installation; `papigator-update` updates it later:
#   pct exec <ID> -- papigator-update
set -euo pipefail

# install.sh comes from the latest release (checked against its SHA256SUMS), not from the main branch;
# releases before 2026.12.27 have no such files – then main, as before
RAW=${PAPIGATOR_RAW:-https://github.com/donsebby/papigator-server/releases/latest/download}
FALLBACK=https://raw.githubusercontent.com/donsebby/papigator-server/main/proxmox

say() { printf '\033[1;32m»\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root on the Proxmox host"
command -v pct >/dev/null && command -v pveam >/dev/null || die "pct/pveam not found – is this a Proxmox VE host?"

CT_ID=${CT_ID:-$(pvesh get /cluster/nextid)}
CT_HOSTNAME=${CT_HOSTNAME:-papigator}
CT_CORES=${CT_CORES:-2}
CT_MEMORY=${CT_MEMORY:-2048}
CT_DISK=${CT_DISK:-16}
CT_TEMPLATE_STORAGE=${CT_TEMPLATE_STORAGE:-local}
CT_BRIDGE=${CT_BRIDGE:-vmbr0}
CT_NET=${CT_NET:-ip=dhcp}
if [ -z "${CT_STORAGE:-}" ]; then
  # the usual default storages first, otherwise the first active one that holds containers
  CT_STORAGE=$(pvesm status --content rootdir 2>/dev/null | awk 'NR>1 && $3=="active" {print $1}' \
               | awk '{p = ($1=="local-lvm" || $1=="local-zfs") ? 0 : 1; print p, NR, $1}' | sort -n | awk '{print $3; exit}')
fi
[ -n "$CT_STORAGE" ] || die "no storage for containers found – set CT_STORAGE"
pct status "$CT_ID" >/dev/null 2>&1 && die "container $CT_ID already exists – set CT_ID"

# Installer first, so a typo in PAPIGATOR_RAW fails before anything is created
INSTALLER=$(mktemp)
SUMS=$(mktemp)
trap 'rm -f "$INSTALLER" "$SUMS"' EXIT
if curl -fsSL "$RAW/install.sh" -o "$INSTALLER" 2>/dev/null; then
  if curl -fsSL "$RAW/SHA256SUMS" -o "$SUMS" 2>/dev/null; then
    WANT=$(awk '$2 == "install.sh" || $2 == "*install.sh" {print $1}' "$SUMS")
    [ -n "$WANT" ] && [ "$WANT" = "$(sha256sum "$INSTALLER" | cut -d' ' -f1)" ] \
      || die "install.sh does not match the release's SHA256SUMS – nothing created"
  elif [ -z "${PAPIGATOR_RAW:-}" ]; then
    die "the latest release has install.sh but no SHA256SUMS – nothing created"
  else
    say "No SHA256SUMS next to $RAW/install.sh – using it unchecked (PAPIGATOR_RAW)"
  fi
elif [ -z "${PAPIGATOR_RAW:-}" ]; then
  say "The latest release has no installer files yet – using the main branch"
  curl -fsSL "$FALLBACK/install.sh" -o "$INSTALLER" || die "could not download $FALLBACK/install.sh"
else
  die "could not download $RAW/install.sh"
fi

# Template for this host's CPU: the index also lists arm64 builds, and "arm64" sorts after "amd64"
ARCH=$(dpkg --print-architecture)
say "Looking up the Debian 13 template ($ARCH) …"
pveam update >/dev/null 2>&1 || true
TEMPLATE=$(pveam available --section system | awk '{print $2}' | grep "^debian-13-standard_.*_${ARCH}\.tar" | sort -V | tail -1)
[ -n "$TEMPLATE" ] || die "no Debian 13 template for $ARCH offered by pveam"

cat <<EOF

  Papigator container
    ID        $CT_ID
    Hostname  $CT_HOSTNAME
    CPU/RAM   $CT_CORES cores, $CT_MEMORY MB
    Disk      $CT_DISK GB on $CT_STORAGE
    Network   $CT_BRIDGE, $CT_NET
    Template  $TEMPLATE
    Unprivileged, starts at boot. Ports: 8000 (app), 8001 (share pages, off until enabled).

EOF
if [ "${YES:-0}" != 1 ]; then
  read -r -p "Create it? [y/N] " answer </dev/tty
  case "$answer" in y|Y|yes|j|J|ja) ;; *) die "cancelled, nothing created" ;; esac
fi

if ! pveam list "$CT_TEMPLATE_STORAGE" | grep -q "$TEMPLATE"; then
  say "Downloading $TEMPLATE …"
  pveam download "$CT_TEMPLATE_STORAGE" "$TEMPLATE" >/dev/null
fi

say "Creating container $CT_ID …"
pct create "$CT_ID" "$CT_TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
  --hostname "$CT_HOSTNAME" --cores "$CT_CORES" --memory "$CT_MEMORY" --swap 512 \
  --rootfs "$CT_STORAGE:$CT_DISK" \
  --net0 "name=eth0,bridge=$CT_BRIDGE,$CT_NET" \
  --arch "$ARCH" --unprivileged 1 --features nesting=1 --onboot 1 --ostype debian --timezone host \
  --tags papigator --description "Papigator – https://github.com/donsebby/papigator-server" >/dev/null
if ! pct start "$CT_ID"; then
  # nothing is in the new container yet – remove it so a second attempt starts clean
  pct destroy "$CT_ID" --purge >/dev/null 2>&1 || true
  die "container $CT_ID did not start and was removed again"
fi
# from here on the container stays on failure (to look inside); this says how to remove it
trap 'rc=$?; rm -f "$INSTALLER" "$SUMS"; if [ $rc != 0 ]; then echo "Remove the unfinished container with: pct stop $CT_ID; pct destroy $CT_ID --purge" >&2; fi' EXIT

say "Waiting for the network …"
for _ in $(seq 1 60); do
  if pct exec "$CT_ID" -- getent hosts github.com >/dev/null 2>&1; then break; fi
  sleep 2
done
pct exec "$CT_ID" -- getent hosts github.com >/dev/null 2>&1 || die "container $CT_ID has no internet access (check $CT_NET)"

pct push "$CT_ID" "$INSTALLER" /root/papigator-install.sh --perms 755
pct exec "$CT_ID" -- env ${PAPIGATOR_VERSION:+PAPIGATOR_VERSION=$PAPIGATOR_VERSION} bash /root/papigator-install.sh
pct exec "$CT_ID" -- rm -f /root/papigator-install.sh

IP=$(pct exec "$CT_ID" -- hostname -I | awk '{print $1}')
TOKEN=$(pct exec "$CT_ID" -- sed -n 's/^PAPIGATOR_TOKEN=//p' /etc/papigator.env)
cat <<EOF

  Done. Open  http://$IP:8000/app/  and create the first admin with this setup token:

    $TOKEN

  The iPhone/iPad app finds the server in your network by itself.
  Keep PAPIGATOR_SECRET_KEY from /etc/papigator.env (inside the container) in your password manager.
  Update later:  pct exec $CT_ID -- papigator-update
  Public share links (optional): pct exec $CT_ID -- systemctl enable --now papigator-share  (port 8001, see README)

EOF
