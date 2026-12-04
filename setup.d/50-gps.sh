#!/usr/bin/env bash
# Stage 50: gpsd picks up any USB GPS automatically (udev/61-headunit-gps.rules tells it about the
# receivers Debian's list misses, like the Adafruit Ultimate GPS USB).
source "$(dirname "$(readlink -f "$0")")/../lib/common.sh"
cat > /etc/default/gpsd <<'G'
# Managed by headunit setup
START_DAEMON="true"
USBAUTO="true"
DEVICES=""
GPSD_OPTIONS="-n"
OPTIONS=""
G

# receivers to hand to gpsd; GPS_USB=1234:abcd[,5678:ef01] in headunit.conf adds more
extra=""
for id in $(conf_get GPS_USB | tr ',' ' '); do
  if [[ $id =~ ^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$ ]]; then
    extra+="ATTRS{idVendor}==\"${id%%:*}\", ATTRS{idProduct}==\"${id##*:}\", GOTO=\"hu_gps\"\n"
  else
    warn "gps: GPS_USB=$id isn't a USB id like 1234:abcd (see lsusb); left out"
  fi
done
# each receiver set to use GPS, GLONASS and Galileo (GPS_SYSTEMS in headunit.conf) when it's plugged in
install -m 644 "$HU_ROOT/systemd/headunit-gps-setup@.service" /etc/systemd/system/
rules=/etc/udev/rules.d/61-headunit-gps.rules
new=$(awk -v extra="$extra" '{print} /^# GPS_USB from headunit.conf$/ && extra != "" {printf "%s", extra}' \
      "$HU_ROOT/udev/61-headunit-gps.rules")
if [ "$new" != "$(cat "$rules" 2>/dev/null)" ]; then
  printf '%s\n' "$new" > "$rules"; chmod 644 "$rules"
  udevadm control --reload 2>/dev/null || true
  command systemctl daemon-reload 2>/dev/null || true     # (the setup unit known before udev asks for it)
  # a receiver that's already plugged in is handed over now, not at the next start
  udevadm trigger --subsystem-match=tty --action=add 2>/dev/null || true
fi

systemctl enable gpsd.socket gpsd.service >/dev/null 2>&1 || true
# the clock from the GPS when there's no internet time (no working clock chip: the Miata's CarPiHAT)
install -m 644 "$HU_ROOT/systemd/headunit-gps-time.service" /etc/systemd/system/
systemctl enable headunit-gps-time.service >/dev/null 2>&1 || true
# and internet time as soon as Wi-Fi connects (in the driveway, before the car is out of range)
install -d /etc/NetworkManager/dispatcher.d
install -m 755 "$HU_ROOT/lib/nm-timesync.sh" /etc/NetworkManager/dispatcher.d/60-headunit-timesync
say "gps: gpsd with USB auto-detect (u-blox, Adafruit / CP210x, PL2303 and any receiver named GPS); systems: $(conf_get GPS_SYSTEMS gps,glonass,galileo)"
