#!/bin/bash
# Switch the screen type from the SD card, for when the screen shows nothing and there's no other way in:
# put a file named display.txt in the "headunit" folder of the card's boot partition (the "bootfs" drive
# a computer shows) with the screen's name in it, e.g.
#     waveshare-7.9          (F-250 / Miata car screen)      monitor   (a desk monitor, bench testing)
#     hdmi-1024x600          pi-touch-display-2
# Optionally a rotation after it: "waveshare-7.9 270". At the next start (headunit-display-switch.service,
# before the desktop) it's set in headunit.conf, the screen setup runs (setup.d/20-display.sh), the file
# is renamed display.txt.done (with the result) and the head unit restarts once.
set -u
B=${HU_BOOTFS:-/boot/firmware/headunit}; F=$B/display.txt
[ -f "$F" ] || exit 0
read -r TYPE ROT _ < <(tr -d '\r' < "$F" | grep -v '^\s*#' | head -1)
TYPE=${TYPE:-}; ROT=${ROT:-}
case "$TYPE" in waveshare-7.9|hdmi-1024x600|pi-touch-display-2|monitor) ;; *)
  { echo "not a screen type: '$TYPE' (waveshare-7.9, hdmi-1024x600, pi-touch-display-2 or monitor)"; } > "$F.done"; rm -f "$F"; exit 0;; esac
case "$ROT" in ""|0|90|180|270) ;; *) ROT="";; esac
SETS=(--set "DISPLAY_TYPE=$TYPE"); [ -n "$ROT" ] && SETS+=(--set "$([ "$TYPE" = monitor ] && echo MONITOR_ROTATE || echo DISPLAY_ROTATE)=$ROT")
if "${HU_SETUP:-/opt/headunit/setup.sh}" --yes "${SETS[@]}" --only 20-display > "$F.log" 2>&1; then
  echo "done $(date): DISPLAY_TYPE=$TYPE${ROT:+ rotation $ROT}" > "$F.done"
else
  echo "failed $(date): see display.txt.log" > "$F.done"
fi
rm -f "$F"; sync
[ "${HU_NO_REBOOT:-0}" = 1 ] || systemctl reboot
