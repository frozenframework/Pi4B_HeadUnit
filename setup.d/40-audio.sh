#!/usr/bin/env bash
# Stage 40: make the USB audio adapter (feeds the amp) the default output instead of HDMI.
source "$(dirname "$(readlink -f "$0")")/../lib/common.sh"
U=$(hu_user); H=$(hu_home)
udir "$H/.config/wireplumber/wireplumber.conf.d"
cat > "$H/.config/wireplumber/wireplumber.conf.d/51-headunit.conf" <<'WP'
# Prefer any USB audio output (Adafruit adapter, Behringer UCA202, etc.) over HDMI and the headphone jack.
monitor.alsa.rules = [
  {
    matches = [ { node.name = "~alsa_output.usb-*" } ]
    actions = { update-props = { priority.session = 2000, priority.driver = 2000 } }
  }
  {
    matches = [ { node.name = "~alsa_output.platform-*hdmi*" } ]
    actions = { update-props = { priority.session = 100, priority.driver = 100 } }
  }
]
WP
chown -R "$U:$U" "$H/.config/wireplumber"
say "audio: USB output preferred (channels: $(conf_get AUDIO_CHANNELS 2))"

# Real-time priority for the sound server. PipeWire asks for it so it gets the CPU the moment a sound
# buffer needs filling; without it the map, Hudiy and the voice compete with it, and Bluetooth headphones
# (and the directions) stutter when the Pi is busy. Two ways, so either is enough: the head-unit user's
# services may raise their own priority (systemd's limits for user sessions, used from the next start),
# and RealtimeKit (rtkit), the desktop's usual broker for it.
R=${HU_SYSROOT:-}
install -d "$R/etc/systemd/system/user@.service.d"
cat > "$R/etc/systemd/system/user@.service.d/60-headunit-audio-rt.conf" <<'RT'
# Head unit (setup.d/40-audio.sh): PipeWire may run its sound thread at real-time priority (its default
# rt.prio 88), and lower its nice level, without RealtimeKit.
[Service]
LimitRTPRIO=95
LimitNICE=40
LimitMEMLOCK=256M
RT
systemctl daemon-reload 2>/dev/null || true
if [ -z "$R" ] && ! dpkg-query -W -f='${db:Status-Abbrev}' rtkit 2>/dev/null | grep -q '^ii'; then
  apt-get install -y -qq --no-install-recommends rtkit
fi || warn "rtkit not installed (no internet?): the user-session limits above do the same"
say "audio: real-time priority for PipeWire (from the next start)"
