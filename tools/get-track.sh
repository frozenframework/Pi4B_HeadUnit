#!/usr/bin/env bash
# Track sessions (track mode: bin/hu_track.py) into this project's track-sessions/ folder (not in git), unpacked:
# per session the file for your analysis app (.vbo / .csv / .gpx / .nmea - README.txt in each says which) and the
# laps (.json).
#
#   tools/get-track.sh --github [vehicle]     the sessions the head units uploaded to your private repo
#                                             (the same one as the diagnostics: tools/get-diag.sh --setup-upload),
#                                             decrypted with this Mac's key
#   tools/get-track.sh --usb [/Volumes/HUEXPORT]
#                                             the sessions on a HUEXPORT USB stick (the head unit copies them on
#                                             when the stick is plugged in, with the logs)
#   tools/get-track.sh miata-headunit.local   straight from a head unit on the same Wi-Fi (SSH login on)
# Sessions already here are skipped. --github needs age (brew install age) and git access to the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
U=${HU_SSH_USER:-headunit}
AGE_KEY=${HU_DIAG_AGE_KEY:-$HOME/.config/headunit/diag-age-key.txt}
DEFAULT_REPO=${HU_DIAG_REPO:-frozenframework/headunit-diag}
OUT=${HU_TRACK_OUT:-track-sessions}
mkdir -p "$OUT"
n=0
unpack() {          # one track-<vehicle>-<id>.tar.gz
  local f=$1 name; name=$(basename "$f" .tar.gz)
  [ -d "$OUT/$name" ] && return 0
  tar -xzf "$f" -C "$OUT/"; n=$((n + 1))
  echo "$OUT/$name/  $(sed -n 3p "$OUT/$name/README.txt" 2>/dev/null)"
}
case "${1:-}" in
  --github)
    VEHICLE=${2:-}
    command -v age >/dev/null || { echo "Needs age: brew install age"; exit 1; }
    [ -f "$AGE_KEY" ] || { echo "No key at $AGE_KEY (made by tools/get-diag.sh --setup-upload)"; exit 1; }
    R=diag/.github-repo; mkdir -p diag
    if [ -d "$R/.git" ]; then git -C "$R" pull -q --ff-only
    else git clone -q "${HU_DIAG_REPO_URL:-git@github.com:$DEFAULT_REPO.git}" "$R"; fi
    T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    for f in "$R"/${VEHICLE:-*}/track/track-*.tar.gz.age; do
      [ -e "$f" ] || continue
      b=$(basename "$f" .age); [ -d "$OUT/${b%.tar.gz}" ] && continue
      age -d -i "$AGE_KEY" -o "$T/$b" "$f" && unpack "$T/$b"
    done ;;
  --usb)
    D=${2:-/Volumes/HUEXPORT}
    [ -d "$D/headunit-track" ] || { echo "No headunit-track folder on $D (plug the stick into the head unit first)"; exit 1; }
    for f in "$D"/headunit-track/track-*.tar.gz; do [ -e "$f" ] && unpack "$f"; done ;;
  ""|-h|--help) sed -n 2,14p "$0"; exit 0 ;;
  *)
    HOST=$1; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    scp -q "$U@$HOST:/var/lib/headunit/track/export/track-*.tar.gz" "$T/" 2>/dev/null || { echo "No track sessions on $HOST."; exit 1; }
    for f in "$T"/track-*.tar.gz; do unpack "$f"; done ;;
esac
[ "$n" -gt 0 ] || echo "No new track sessions."
