#!/bin/sh
# NetworkManager dispatcher hook (setup.d/50-gps.sh -> /etc/NetworkManager/dispatcher.d/60-headunit-timesync):
# internet time the moment a connection comes up. systemd-timesyncd backs off after failing with no
# network, and on 1.2.70's morning drive it first asked 20 s after the home Wi-Fi connected - by then the
# car was out of range, and the clock stayed on last night's time until the GPS fix. Restarted, it asks at once.
case "$2" in
  up) ;;
  connectivity-change) [ "${CONNECTIVITY_STATE:-}" = FULL ] || exit 0 ;;
  *) exit 0 ;;
esac
[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = yes ] && exit 0
systemctl restart systemd-timesyncd.service >/dev/null 2>&1 &
exit 0
