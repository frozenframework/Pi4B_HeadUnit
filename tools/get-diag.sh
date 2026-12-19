#!/usr/bin/env bash
# Fetch diagnostics bundles into this project's diag/ folder (not in git), unpacked, so they can be read
# for debugging:
#
#   tools/get-diag.sh                          make a fresh bundle on miata-headunit.local and fetch it
#   tools/get-diag.sh f250-headunit.local      another head unit
#   tools/get-diag.sh miata-headunit.local --saved
#                                              fetch the bundles already on it (e.g. the ones it made by
#                                              itself after a slow start) instead of making a new one
#   tools/get-diag.sh --github [vehicle]       the bundles the head units uploaded to the private repo
#                                              (bin/hu_diag_upload.py), decrypted with this Mac's key -
#                                              from anywhere, no head unit nearby needed
#   tools/get-diag.sh --setup-upload miata-headunit.local [owner/repo]
#                                              once per head unit: it uploads its bundles to that private
#                                              repo (default frozenframework/headunit-diag), encrypted
#                                              for this Mac only
# Over Wi-Fi it needs the head unit on the same Wi-Fi with Settings > Developer > SSH login over Wi-Fi on
# (tools/push-maps.py --setup-key saves typing the password each time). --github / --setup-upload need
# age (brew install age); --github also git access to the private repo (your own GitHub login).
#
# This Mac's key: ~/.config/headunit/diag-age-key.txt (made the first time; back it up - without it the
# uploaded bundles can't be opened). Only its public half ("age1...") goes to the head units.
set -euo pipefail
cd "$(dirname "$0")/.."
U=${HU_SSH_USER:-headunit}
AGE_KEY=${HU_DIAG_AGE_KEY:-$HOME/.config/headunit/diag-age-key.txt}
DEFAULT_REPO=${HU_DIAG_REPO:-frozenframework/headunit-diag}
mkdir -p diag

# The key is a classic X25519 one ("age1" + 58 characters). age 1.4 makes post-quantum keys by default
# ("age1pq1...", ~2000 characters), but the head units encrypt with Debian's age (1.2), which can't use
# those yet - so the key is made with -pq=false (older age doesn't know the flag and makes classic keys anyway).
make_key() {
  mkdir -p "$(dirname "$AGE_KEY")"
  (umask 077; age-keygen -pq=false -o "$AGE_KEY" 2>/dev/null || age-keygen -o "$AGE_KEY" 2>/dev/null)
}

need_age() {
  command -v age >/dev/null && command -v age-keygen >/dev/null || { echo "Needs age: brew install age"; exit 1; }
  if [ ! -f "$AGE_KEY" ]; then
    make_key
    echo "Made this Mac's diagnostics key: $AGE_KEY (back it up: the uploaded bundles open only with it)"
  elif age-keygen -y "$AGE_KEY" 2>/dev/null | grep -q '^age1pq1'; then
    # a post-quantum key made by an earlier run with age 1.4: the head units never accepted it, so nothing
    # was encrypted to it. Keep it (renamed) and make a classic one in its place.
    PQ=${AGE_KEY%.txt}.pq-unused.txt
    [ -e "$PQ" ] && { echo "$AGE_KEY is a post-quantum key the head units can't use, and $PQ already exists - move one of them away first"; exit 1; }
    mv "$AGE_KEY" "$PQ"
    make_key
    echo "Made a new diagnostics key: $AGE_KEY (the earlier one was a post-quantum key, which the head units'"
    echo "  age can't encrypt to yet; it was never used and is kept as $PQ). Back up the new one."
  fi
}

if [ "${1:-}" = --setup-upload ]; then
  HOST=${2:?which head unit, e.g. miata-headunit.local}; REPO=${3:-$DEFAULT_REPO}
  need_age
  RECIPIENT=$(age-keygen -y "$AGE_KEY")
  [[ $RECIPIENT =~ ^age1[0-9a-z]{58}$ ]] || { echo "This Mac's key ($AGE_KEY) isn't a classic age key (age1 + 58 characters), which the head units need"; exit 1; }
  # GitHub's SSH host keys, from its API over HTTPS (so the head unit never has to trust a key it's shown)
  HOSTKEYS=$(curl -fsSL https://api.github.com/meta | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["ssh_keys"]))')
  [ -n "$HOSTKEYS" ] || { echo "Couldn't get GitHub's host keys from api.github.com"; exit 1; }
  printf '%s\n' "$HOSTKEYS" | ssh "$U@$HOST" "python3 /opt/headunit/bin/hu_diag_upload.py configure 'git@github.com:$REPO.git' '$RECIPIENT'" >/dev/null
  PUB=$(ssh "$U@$HOST" 'python3 /opt/headunit/bin/hu_diag_upload.py pubkey')
  echo
  echo "$HOST will upload its diagnostics to $REPO, encrypted for this Mac."
  echo "One more step: add its key to the repo with write access -"
  echo "  GitHub > $REPO > Settings > Deploy keys > Add deploy key, tick 'Allow write access', paste:"
  echo
  echo "  $PUB"
  echo
  echo "  (or: echo '$PUB' | gh repo deploy-key add - --repo $REPO --allow-write --title ${HOST%%.*})"
  echo "Then test it: ssh $U@$HOST python3 /opt/headunit/bin/hu_diag_upload.py now"
  exit 0
fi

if [ "${1:-}" = --github ]; then
  VEHICLE=${2:-}
  need_age
  R=diag/.github-repo
  if [ -d "$R/.git" ]; then git -C "$R" pull -q --ff-only
  else git clone -q "${HU_DIAG_REPO_URL:-git@github.com:$DEFAULT_REPO.git}" "$R"; fi
  found=0
  for f in $(ls -1t "$R"/${VEHICLE:-*}/headunit-diag-*.tar.gz.age 2>/dev/null | head -10); do
    n=$(basename "$f" .age); found=1
    [ -f "diag/$n" ] || age -d -i "$AGE_KEY" -o "diag/$n" "$f"
    tar -xzf "diag/$n" -C diag/
    echo "diag/${n%.tar.gz}/report.txt"
  done
  [ "$found" = 1 ] || { echo "No uploaded bundles${VEHICLE:+ for $VEHICLE} yet."; exit 1; }
  exit 0
fi

HOST=${1:-miata-headunit.local}; MODE=${2:-new}
if [ "$MODE" = --saved ]; then
  FILES=$(ssh "$U@$HOST" 'ls -1t /var/lib/headunit/diag/headunit-diag-*.tar.gz 2>/dev/null | head -10')
else
  echo "Collecting diagnostics on $HOST (about a minute)..."
  FILES=$(ssh "$U@$HOST" 'sudo -n /opt/headunit/bin/hu-diag.sh --bundle mac' | tail -1)
fi
[ -n "$FILES" ] || { echo "No diagnostics bundles on $HOST."; exit 1; }
for f in $FILES; do
  n=$(basename "$f")
  if [ ! -f "diag/$n" ]; then scp -q "$U@$HOST:$f" diag/; fi
  tar -xzf "diag/$n" -C diag/
  echo "diag/${n%.tar.gz}/report.txt"
done
