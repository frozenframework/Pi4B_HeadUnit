#!/usr/bin/env bash
# Stage 23: files that survive the power going off without a shutdown. Until the CarPiHAT is in (and
# whenever its constant 12 V drops), key-off cuts the Pi's power at once.
#   - written files reach the SD card within about 3 s instead of up to 30 s (Linux's default), for
#     every program, Hudiy included (the head unit's own settings are also written whole-or-not-at-all:
#     bin/hu_safe.py)
#   - the system log is flushed to the card every 15 s instead of every 5 minutes (stage 95), so a
#     drive's log isn't lost with the power
#   - a damaged file system is repaired by itself at the next start (fsck.repair=yes, Raspberry Pi OS's
#     own setting, put back if it's missing)
source "$(dirname "$(readlink -f "$0")")/../lib/common.sh"
R=${HU_SYSROOT:-}                       # (tests point this at a scratch folder)

install -d "$R/etc/sysctl.d"
cat > "$R/etc/sysctl.d/60-headunit-power-safe.conf" <<'CONF'
# Head unit (setup.d/23-power-safe.sh): written data on the SD card within ~3 s (default: up to 30 s),
# because a key-off can cut the power without a shutdown.
vm.dirty_expire_centisecs = 300
vm.dirty_writeback_centisecs = 100
CONF
[ -z "$R" ] && { sysctl -q -p /etc/sysctl.d/60-headunit-power-safe.conf 2>/dev/null || warn "couldn't apply the SD-card flush settings now (they apply at the next start)"; }

grep -qE '(^| )fsck\.repair=' "$BOOT_CMDLINE" || sed -i '1s/$/ fsck.repair=yes/' "$BOOT_CMDLINE"
say "power cuts: files on the SD card within ~3 s, settings written whole, file system repaired at start"
