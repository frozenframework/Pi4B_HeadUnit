#!/bin/bash
# Head-unit diagnostics.
#
#   hu-diag.sh [delay]          at boot (headunit-diag.service, while bootfs/headunit/collect-diagnostics
#                               exists): a report on the SD card's boot partition, bootfs/headunit/diag.txt,
#                               readable on a computer when the screen shows nothing
#   hu-diag.sh --bundle [why]   a diagnostics bundle for debugging (Settings > Developer > Collect
#                               diagnostics, tools/get-diag.sh from the Mac over Wi-Fi, or by itself after
#                               a slow / failed start): /var/lib/headunit/diag/headunit-diag-<car>-<version>-<time>.tar.gz
#                               with the report, this and the previous start's logs, the start-up timeline,
#                               routing / contacts / Bluetooth / audio / GPS state and the usage logs.
#                               The newest three are also copied to the SD card (bootfs/headunit/diag/) and go
#                               to a HUEXPORT USB stick with the usage logs.
# Kept out: passwords, Wi-Fi keys, the Hudiy order number, contacts, saved places and positions (rounded
# away), and most of each Bluetooth address.
set -u
B=${HU_BOOTFS:-/boot/firmware/headunit}; DIAG=${HU_DIAG_DIR:-/var/lib/headunit/diag}
U=$(grep -E '^HU_USER=' /etc/headunit/headunit.conf 2>/dev/null | tail -1 | cut -d= -f2); U=${U:-$(getent passwd 1000 | cut -d: -f1)}
UID_=$(id -u "$U" 2>/dev/null); H=$(getent passwd "$U" | cut -d: -f6)
WL=$(ls /run/user/"$UID_" 2>/dev/null | grep -m1 -E '^wayland-[0-9]+$')
asuser() { sudo -u "$U" XDG_RUNTIME_DIR="/run/user/$UID_" WAYLAND_DISPLAY="${WL:-wayland-0}" \
           DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$UID_/bus" "$@"; }
sec() { printf '\n===== %s\n' "$1"; }
conf() { grep -E "^$1=" /etc/headunit/headunit.conf 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'; }

# Secrets and personal details out of everything that leaves the head unit
redact() {
  sed -E -e 's/((psk|password|passwd|order|token|secret|license|licence|api[_-]?key)[^=:"]*"?[[:space:]]*[=:][[:space:]]*).*/\1(hidden)/I' \
         -e 's/(([0-9A-Fa-f]{2}[:_]){4})([0-9A-Fa-f]{2}[:_][0-9A-Fa-f]{2})/XX:XX:XX:XX:\3/g' \
         -e 's/("?(lat|lon|latitude|longitude)"?[[:space:]]*[:=][[:space:]]*-?[0-9]+\.[0-9])[0-9]+/\1/g' \
         -e 's/(lastPos|lnglat|from|to|near)("?[[:space:]]*[:=][[:space:]]*\[)-?[0-9.]+,[[:space:]]*-?[0-9.]+/\1\2(hidden)/g'
}

# The Pi's own power check in plain words (vcgencmd get_throttled: a bit for each - now, and since this start).
# Undervoltage: its 5 V supply fell below ~4.63 V (the CarPiHAT's regulator, or a weak cable / USB supply).
# It can't measure the voltage itself, nor the car's 12 V: only whether 5 V ever dropped too low.
power_words() {
  local v=$(( ${1:-0} )) now=() since=()
  (( v & 0x1 )) && now+=("undervoltage"); (( v & 0x2 )) && now+=("speed capped"); (( v & 0x4 )) && now+=("slowed down")
  (( v & 0x8 )) && now+=("at its heat limit")
  (( v & 0x10000 )) && since+=("undervoltage"); (( v & 0x20000 )) && since+=("speed capped"); (( v & 0x40000 )) && since+=("slowed down")
  (( v & 0x80000 )) && since+=("at its heat limit")
  if (( v == 0 )); then echo "power OK: no undervoltage, no slowdown since this start"; return; fi
  local j
  (( ${#now[@]} )) && { j=$(printf '%s, ' "${now[@]}"); echo "NOW: ${j%, }"; }
  (( ${#since[@]} )) && { j=$(printf '%s, ' "${since[@]}"); echo "since this start: ${j%, }"; }
  (( v & 0x10001 )) && echo "  (undervoltage: the 5 V supply fell below ~4.63 V - check the CarPiHAT's 12 V feed and ground, or the USB supply)"
  (( v & 0x80008 )) && echo "  (heat limit: the Pi reached ~80 C - check the fan)"
  return 0
}

report() {
  echo "head-unit diagnostics $(date)  version $(cat /opt/headunit/VERSION 2>/dev/null)  vehicle $(conf VEHICLE_ID)  user $U"
  sec "uptime / load / temperature / throttling / memory / disks"; uptime; vcgencmd measure_temp 2>&1; vcgencmd get_throttled 2>&1
  th=$(vcgencmd get_throttled 2>/dev/null | sed -n 's/^throttled=//p'); [ -n "$th" ] && echo "power check: $(power_words "$th" | paste -sd ';' - | sed 's/;/; /g')"
  free -m; df -h / /boot/firmware /var/lib/headunit 2>&1
  sec "screens (kernel)"; for c in /sys/class/drm/card*-*; do [ -f "$c/status" ] && echo "$(basename "$c"): $(cat "$c/status") $(head -3 "$c/modes" | tr '\n' ' ')$([ -s "$c/edid" ] && echo " (EDID $(stat -c %s "$c/edid") bytes)")"; done
  echo "kernel command line: $(tr ' ' '\n' < /proc/cmdline | grep -E '^(video|fbcon)=' | tr '\n' ' ')"
  echo "desktop screen layout (kanshi):"; sed 's/^/  /' "$H/.config/kanshi/config" 2>&1
  grep -o 'mapToOutput="[^"]*"' "$H/.config/labwc/rc.xml" 2>/dev/null | sed 's/^/touch: /'
  [ -f "$B/display.txt.done" ] && echo "last screen switch from the SD card: $(cat "$B/display.txt.done")"
  sec "touch"
  python3 /opt/headunit/bin/hu_touch.py devices 2>&1
  for d in /dev/input/event*; do p=$(udevadm info -q property -n "$d" 2>/dev/null) || continue
    echo "$p" | grep -qE '^ID_INPUT_(TOUCHSCREEN|TABLET)=1' || continue
    echo "$(basename "$d"): $(echo "$p" | grep -E '^(ID_INPUT_TOUCHSCREEN|ID_INPUT_TABLET|ID_INPUT_MOUSE|ID_VENDOR_ID|ID_MODEL_ID|ID_MODEL|LIBINPUT_CALIBRATION_MATRIX)=' | tr '\n' ' ')"; done
  command -v libinput >/dev/null && libinput list-devices 2>/dev/null | awk 'BEGIN{RS=""; ORS="\n"} /Capabilities:[^\n]*touch/' | grep -E "^(Device|Kernel|Id|Capabilities|Calibration|Size):" | head -20
  grep -oE '<touch [^>]*>|<calibrationMatrix>[^<]*</calibrationMatrix>' "$H/.config/labwc/rc.xml" 2>/dev/null | sed 's/^/labwc: /'
  grep -E '^(DISPLAY_ROTATE|MONITOR_ROTATE|DISPLAY_TOUCH_MATRIX)=' /etc/headunit/headunit.conf 2>/dev/null
  echo "last touch test (Settings > Developer): $(cat "$H/.config/headunit/touch-test.json" 2>/dev/null || echo none)"
  sec "screens (desktop, wlr-randr) on $WL"; asuser wlr-randr 2>&1 | head -40
  sec "boot settings"; cat /boot/firmware/cmdline.txt; sed -n '/>>> headunit/,/<<< headunit/p' /boot/firmware/config.txt
  sec "head-unit settings"; grep -vE '^\s*#|^\s*$' /etc/headunit/headunit.conf
  sec "start-up timeline (seconds since Linux started)"; cat "/run/user/$UID_/headunit-boot.json" 2>&1; echo
  echo "read-ahead this start: $(cat /run/headunit-preload.json 2>&1)"
  python3 -c "import json; d=json.load(open('/var/lib/headunit/preload.json')); print('read-ahead list:', len(d['files']), 'files,', d['bytes']>>20, 'MB, starts counted', d.get('boots'), 'version', d.get('version')); [print('  ', f[1]>>20, 'MB file,', sum(r[1] for r in f[3])>>20, 'MB listed', f[0]) for f in sorted(d['files'], key=lambda f: -sum(r[1] for r in f[3]))[:25]]" 2>&1
  echo "last starts:"; python3 -c "import json; [print('  ', h) for h in json.load(open('$H/.config/headunit/boot-times.json'))[-10:]]" 2>&1
  systemd-analyze 2>&1; systemd-analyze blame 2>/dev/null | head -25
  systemd-analyze critical-chain graphical.target 2>/dev/null | head -30
  sec "desktop autostart"; echo "-- $H/.config/labwc/autostart"; cat "$H/.config/labwc/autostart" 2>&1; echo "-- /etc/xdg/labwc/autostart"; cat /etc/xdg/labwc/autostart 2>&1
  sec "programs running"; ps -eo pid,etime,pcpu,rss,user,args --sort=start_time | grep -iE 'hudiy|labwc|lightdm|kanshi|pcmanfm|wf-panel|hu-|squeek|splash|obexd|pipewire|gpsd|mpd' | grep -v grep
  sec "what the head-unit bridge is busy with (CPU over 5 s, then a py-spy sample)"
  bp=$(pgrep -f 'bin/hu-bridge.py' | head -1)
  if [ -n "$bp" ]; then
    hz=$(getconf CLK_TCK); t0=$(awk '{print $14+$15}' /proc/"$bp"/stat); sleep 5; t1=$(awk '{print $14+$15}' /proc/"$bp"/stat)
    echo "bridge (pid $bp): $(( (t1 - t0) * 100 / hz / 5 ))% of one core over 5 s; threads: $(ls /proc/"$bp"/task | wc -l)"
    for t in /proc/"$bp"/task/*; do printf '%s %s\n' "$(awk '{print $14+$15}' "$t/stat")" "$(cat "$t/comm")"; done | sort -rn | head -6 | sed 's/^/  thread CPU ticks since start: /'
    SPY=/opt/headunit-venv/bin/py-spy
    if [ -x "$SPY" ]; then
      timeout 20 "$SPY" record --pid "$bp" --duration 8 --rate 50 --format raw --output /tmp/hu-spy.txt --nonblocking >/dev/null 2>&1
      python3 - /tmp/hu-spy.txt <<'PY' 2>&1
import collections, re, sys
leaf, mine, total = collections.Counter(), collections.Counter(), 0
for line in open(sys.argv[1]):
    stack, _, n = line.rstrip().rpartition(" ")
    if not n.isdigit(): continue
    n = int(n); total += n; frames = stack.split(";")
    leaf[frames[-1][:110]] += n
    ours = [f for f in frames if re.search(r"\((hu[-_][\w-]+\.py|hu-bridge\.py)", f)]
    mine[(ours[-1] if ours else frames[-1])[:110]] += n
print(f"py-spy: {total} busy samples in 8 s at 50/s = about {total * 100 // 400}% of one core")
print("busiest head-unit code:"); [print(f"  {n:5d}  {f}") for f, n in mine.most_common(10)]
print("busiest functions (anywhere):"); [print(f"  {n:5d}  {f}") for f, n in leaf.most_common(8)]
PY
    else echo "py-spy not installed (comes with the next update)"; fi
  fi
  sec "failed services"; systemctl --failed --no-pager; asuser systemctl --user --failed --no-pager 2>&1
  sec "head-unit services"; for s in headunit-power headunit-update-apply headunit-update-verify headunit-swc; do systemctl status "$s" --no-pager -n 0 2>&1 | head -3; done
  for s in headunit-bridge headunit-dimmer mpd; do asuser systemctl --user status "$s" --no-pager -n 15 2>&1 | head -25; done
  sec "maps / routing / search"; cat /var/lib/headunit/maps/update-status.json 2>&1; echo; cat /var/lib/headunit/maps/manifest.json 2>&1; echo
  ls -la /var/lib/headunit/maps /var/lib/headunit/routing /var/lib/headunit/search 2>&1
  cat /var/lib/headunit/routing/index-status.json 2>&1; echo
  python3 -c "import sys; sys.path.insert(0,'/opt/headunit/bin'); import hu_valhalla_tar as V; print('routing index.bin:', V.has_index('/var/lib/headunit/routing/valhalla_tiles.tar'))" 2>&1
  journalctl -u headunit-update-maps -u headunit-maps-firstrun -b --no-pager -n 40 2>&1 | grep -v 'fetching chunks' | tail -25
  sec "traffic (bin/hu_traffic.py: counts only - no TomTom key, no places)"
  cat "/run/user/$UID_/headunit-traffic.json" 2>/dev/null || echo "(no traffic status yet: the bridge writes it once the map is up)"; echo
  du -h /var/lib/headunit/traffic/traffic.tar /var/lib/headunit/traffic/profile.sqlite 2>&1 | sed 's/^/on the card: /'
  [ -s "$H/.config/headunit/traffic-key" ] && echo "TomTom key: set" || echo "TomTom key: none"
  sec "voice commands (bin/hu_listen.py: whether the speech model is there; nothing that was said)"
  du -sh /var/lib/headunit/listen/models/* 2>&1 | sed 's/^/speech model: /'
  /opt/headunit/venv/bin/python -c "import vosk; print('vosk', vosk.__version__ if hasattr(vosk, '__version__') else 'ok')" 2>&1 | tail -1
  sec "diagnostics upload (bin/hu_diag_upload.py: where to and how it's going; never its key)"
  python3 -c "import json; c=json.load(open('/var/lib/headunit/diag-upload/config.json')); print('to', c.get('repo'), 'as', c.get('vehicle'))" 2>/dev/null || echo "not set up (tools/get-diag.sh --setup-upload)"
  python3 -c "import json,time; s=json.load(open('/var/lib/headunit/diag-upload/status.json')); u=s.get('uploaded') or {}; print('uploaded:', sum(1 for v in u.values() if v and v > 0), '| last:', time.strftime('%Y-%m-%d %H:%M', time.localtime(s['last'])) if s.get('last') else 'never', '| error:', s.get('error') or 'none')" 2>/dev/null || true
  sec "software updates"; cat /var/lib/headunit/update/status.json /var/lib/headunit/update/state.json 2>&1; echo; ls /opt/headunit-releases 2>&1; readlink -f /opt/headunit
  sec "network"; nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev 2>&1; ip -br addr 2>&1
  curl -s -o /dev/null -w "github.com: %{http_code}\n" -m 8 -I https://github.com/ 2>&1
  sec "Bluetooth"; bluetoothctl show 2>&1 | grep -E 'Name|Powered|Discoverable|Pairable'; bluetoothctl devices Paired 2>&1 || bluetoothctl paired-devices 2>&1
  for d in $(bluetoothctl devices Connected 2>/dev/null | awk '{print $2}'); do bluetoothctl info "$d" 2>&1 | grep -E 'Name|Connected|Trusted|UUID: (Phonebook|Handsfree|Audio Sink|A/V)'; done
  sec "Bluetooth headphones & speakers (Settings > Sound)"
  python3 - "$H/.config/headunit/settings.json" <<'PY' 2>&1
import json, sys
s = json.load(open(sys.argv[1]))
saved = s.get("btSpeakers") or ([s["btSpeaker"]] if s.get("btSpeaker") else [])
names = {d["address"]: d["name"] for d in saved}
print("saved:", ", ".join("%s (%s)" % (d["name"], d["address"]) for d in saved) or "none")
drv = s.get("btDriver") or "car"
print("directions go to:", "the car's speakers" if drv == "car" else "%s (%s)" % (names.get(drv, "not saved"), drv))
print("car speakers too: %s, low delay: %s, reconnect by itself: %s, microphone: %s"
      % (s.get("btCarToo", False), s.get("btLowDelay", True), s.get("btSpeakerAuto", True), s.get("mic", "auto")))
PY
  port=$(conf BRIDGE_PORT); curl -s -m 8 "http://127.0.0.1:${port:-8765}/api/bt-speaker" > /tmp/hu-bt.json 2>/dev/null
  python3 - /tmp/hu-bt.json <<'PY' 2>&1
import json, sys
try: r = json.load(open(sys.argv[1]))
except Exception as e: print("bridge didn't answer:", e); sys.exit()
print("Bluetooth: %s, powered: %s; busy: %s; last error: %s" % ("yes" if r.get("available") else "NO", r.get("powered"), r.get("busy"), r.get("error")))
print("playing on:", ", ".join(r.get("playing") or []) or "nothing (car speakers only)")
for d in r.get("devices") or []:
    print("  %s %s: %s%s" % (d["name"], d["address"], "connected" if d["connected"] else "paired" if d["paired"] else "found", ", saved" if d.get("saved") else ""))
rt = r.get("route") or {}
if rt:
    print("sound now: Bluetooth outputs %s; everyone's output %s; car output %s; directions -> %s; Bluetooth lag %s s (directions start that much early); microphone %s"
          % (len(rt.get("bt") or []), "on" if rt.get("everyone") else "off", rt.get("car"), rt.get("driver") or "default", rt.get("lead", 0), rt.get("mic")))
PY
  for a in $(python3 -c "import json; s=json.load(open('$H/.config/headunit/settings.json')); print(' '.join(d['address'] for d in (s.get('btSpeakers') or [])))" 2>/dev/null); do
    bluetoothctl info "$a" 2>&1 | grep -E 'Device|Name|Icon|Paired|Trusted|Connected|RSSI|Battery|UUID: (Audio Sink|Handsfree|Headset|Advanced Audio)' | sed 's/^\t*/  /'
  done
  echo "everyone's output (hu_all): $(pgrep -af 'pw-hu-all.conf' | head -1 | grep -q . && echo running || echo 'not running')"
  grep -E 'node.name = "' "$H/.config/headunit/pw-hu-all.conf" 2>/dev/null | sed 's/^ */  rule: /'
  echo "-- WirePlumber Bluetooth codecs: $(grep -h 'bluez5.codecs' "$H/.config/wireplumber/wireplumber.conf.d/52-headunit-bt.conf" 2>/dev/null | sed 's/^ *//' || echo 'default')"
  echo "-- the bridge (Bluetooth / sound), this start:"
  journalctl -b --no-pager -o short-monotonic _SYSTEMD_USER_UNIT=headunit-bridge.service 2>/dev/null | grep -iE 'bluetooth|audio:' | tail -15
  echo "-- bluetoothd, this start:"
  journalctl -b --no-pager -o short-monotonic -u bluetooth 2>/dev/null | grep -viE 'starting|started' | tail -12
  sec "phone contacts (counts only)"; asuser python3 /opt/headunit/bin/hu_contacts.py 2>&1 | tail -15
  python3 - "$H/.config/headunit/contacts" <<'PY' 2>&1
import json, sys, pathlib, time
for f in sorted(pathlib.Path(sys.argv[1]).glob("*.json")):
    try: d = json.loads(f.read_text())
    except Exception as e: print(f.name, e); continue
    adr = sum(len(c["addresses"]) for c in d.get("contacts", [])); onmap = sum(1 for c in d.get("contacts", []) for a in c["addresses"] if "lon" in a)
    print(f"{d.get('phone')}: {d.get('count')} contacts with an address, {adr} addresses, {onmap} on the map, updated {time.ctime(d.get('updated', 0))}")
PY
  sec "audio"; asuser wpctl status 2>&1 | head -60
  # real-time priority (setup.d/40-audio.sh): without it Bluetooth sound stutters when the Pi is busy
  for pid in $(pgrep -u "$U" -x pipewire) $(pgrep -u "$U" -x wireplumber); do
    echo "-- $(ps -o comm= -p "$pid") $pid: $(ps -L -o rtprio=,cls=,comm= -p "$pid" 2>/dev/null | awk '$2=="FF"||$2=="RR"{print $3" "$2" "$1}' | sort -u | tr '\n' ' ' | sed 's/ $//')" \
         "(limit $(grep -i 'max realtime priority' /proc/$pid/limits 2>/dev/null | awk '{print $4}'))"
  done
  echo "-- rtkit: $(systemctl is-active rtkit-daemon 2>/dev/null || true); Bluetooth audio xruns this start: $(journalctl -b --no-pager _UID="$UID_" 2>/dev/null | grep -ciE 'xrun|underrun|out of buffers' || true)"
  echo "-- where sound goes (Settings > Sound): $(head -c 300 "$H/.config/headunit/audio-route.json" 2>/dev/null)"
  asuser pw-dump > /tmp/hu-pw.json 2>/dev/null
  python3 - /tmp/hu-pw.json <<'PY' 2>&1 | head -30
import json, sys
objs = json.load(open(sys.argv[1])); nodes = {}
for o in objs:
    if o.get("type") == "PipeWire:Interface:Node":
        nodes[o["id"]] = (o.get("info") or {}).get("props") or {}
links = [((o.get("info") or {}).get("output-node-id"), (o.get("info") or {}).get("input-node-id")) for o in objs if o.get("type") == "PipeWire:Interface:Link"]
for i, p in nodes.items():
    name = str(p.get("node.name", ""))
    if p.get("media.class") == "Stream/Output/Audio":
        to = sorted({nodes.get(b, {}).get("node.name", "?") for a, b in links if a == i})
        print("stream %r %r role=%r -> %s" % (p.get("application.name", ""), p.get("media.name", ""), p.get("media.role", ""), to))
    elif name.startswith(("bluez_", "hu_all")):
        print("%s... %s codec=%s profile=%s" % (name[:13], p.get("media.class"), p.get("api.bluez5.codec", ""), p.get("api.bluez5.profile", "")))
PY
  echo "-- Bluetooth audio settings (WirePlumber):"; grep -rhE "bluez5\.(codecs|roles|hfphsp-backend|enable)" "$H/.config/wireplumber" /etc/wireplumber /usr/share/wireplumber 2>/dev/null | sed 's/^ *//' | sort -u | head -12
  sec "GPS (receivers and satellites; no positions)"
  echo "services: gpsd.socket $(systemctl is-active gpsd.socket 2>&1), gpsd $(systemctl is-active gpsd 2>&1)"
  systemctl list-units --all --no-legend --no-pager 'gpsdctl@*' 2>&1 | head -5
  echo "USB devices:"; for d in /sys/bus/usb/devices/*; do [ -f "$d/idVendor" ] && [ "$(cat "$d/idVendor")" != "1d6b" ] &&
    echo "  $(cat "$d/idVendor"):$(cat "$d/idProduct") $(cat "$d/product" 2>/dev/null) [$(basename "$d"), $(cat "$d/bMaxPower" 2>/dev/null)]"; done
  ls -l /dev/gps-usb* /dev/ttyUSB* /dev/ttyACM* /dev/serial/by-id/ 2>&1 | grep -v "^total" | head -10
  ls -l /etc/udev/rules.d/61-headunit-gps.rules 2>&1; grep -E '^[A-Z_]+=' /etc/default/gpsd 2>&1
  dmesg 2>/dev/null | grep -iE 'cp210x|pl2303|cdc_acm|ttyUSB|ttyACM|u-blox|gps' | tail -8
  timeout 8 gpspipe -w -n 20 2>&1 | python3 -c '
import json, sys
mode = None
for line in sys.stdin:
    try: m = json.loads(line)
    except ValueError: print(line.strip()[:120]); continue
    c = m.get("class")
    if c == "DEVICES": print("gpsd has", len(m.get("devices", [])), "receiver(s):", [(d.get("path"), d.get("driver", "?"), d.get("bps")) for d in m.get("devices", [])])
    elif c == "DEVICE": print("receiver:", m.get("path"), m.get("driver", "?"), "activated" if m.get("activated") else "removed")
    elif c == "SKY" and ("nSat" in m or m.get("satellites")):
        by = {}
        for s in m.get("satellites", []): k = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 5: "QZSS", 6: "GLONASS"}.get(s.get("gnssid"), "PRN%s" % s.get("PRN")); by[k] = by.get(k, 0) + 1
        print("satellites: seen", m.get("nSat", len(m.get("satellites", []))), "used", m.get("uSat", sum(1 for s in m.get("satellites", []) if s.get("used"))), "by system", dict(sorted(by.items())))
    elif c == "TPV": mode = m.get("mode")
print("fix:", {None: "no report", 0: "none", 1: "none yet", 2: "2D", 3: "3D"}.get(mode, mode))' 2>&1 | sort -u | head -12
  echo "satellite systems set: $(cat /run/headunit-gps.json 2>&1)"
  journalctl -b --no-pager -u gpsd -u 'gpsdctl@*' -u 'headunit-gps-setup@*' -n 30 2>&1 | tail -30
  sec "temperature through the drives (every 5 min in the usage log, bin/hu_temp.py; the Pi slows down at 80-85 C)"
  UL=$(conf USAGE_LOG_DIR); python3 /opt/headunit/bin/hu_temp.py summary "${UL:-$H/headunit-data/usage}" 2>&1 | tail -8
  sec "cooling fan (bin/hu-fan.py)"; systemctl is-active headunit-fan.service 2>&1; cat /run/headunit-fan.json 2>/dev/null || echo "(no fan status)"
  grep -h "headunit:fan" -A1 /boot/firmware/config.txt 2>/dev/null | head -2; ls /sys/class/pwm/ 2>/dev/null | tr '\n' ' '; echo
  journalctl -b -u headunit-fan --no-pager -n 5 2>&1
  sec "clock (time with no internet: the CarPiHAT's clock chip, then the GPS)"
  timedatectl 2>&1 | grep -E 'Local time|synchronized|NTP service|RTC time' | sed 's/^ *//'
  echo "RTC setting: $(grep -E '^RTC=' /etc/headunit/headunit.conf 2>/dev/null || echo 'RTC not set'); /dev/rtc0: $([ -e /dev/rtc0 ] && echo present || echo none)"
  [ -e /sys/class/rtc/rtc0/hctosys ] && echo "the clock chip set the clock at this start: $([ "$(cat /sys/class/rtc/rtc0/hctosys)" = 1 ] && echo yes || echo 'no (it had no time to give: never set, or its coin cell is flat or missing)')"
  dmesg 2>/dev/null | grep -iE 'rtc' | tail -4
  echo "set from GPS: $(cat /run/headunit-clock.json 2>&1)"
  if command -v i2cdetect >/dev/null; then
    timeout 10 i2cdetect -y 1 2>&1 | tee /tmp/hu-i2c.txt
    python3 - /tmp/hu-i2c.txt <<'PY'
import re, sys
found = {}
for line in open(sys.argv[1]):
    m = re.match(r"^([0-7]0):\s*(.*)$", line.rstrip())
    if not m: continue
    cells = m.group(2).split(); skip = 16 - len(cells) if m.group(1) == "00" else 0   # (row 00 starts at 0x03)
    for i, cell in enumerate(cells):
        if cell != "--": found[int(m.group(1), 16) + skip + i] = cell
known = {0x68: "DS1307 / DS3231 clock", 0x51: "PCF8563 / PCF85063 clock", 0x52: "RV-3028 clock", 0x6F: "MCP7940 clock", 0x32: "RV-8803 clock"}
for a, c in sorted(found.items()):
    print(f"I2C 0x{a:02x}: {'in use by a driver' if c == 'UU' else 'answering'}" + (f" - {known[a]}" if a in known else ""))
if 0x68 not in found and not any(a in found for a in known):
    print("no clock chip answering on I2C bus 1: the clock has no coin cell, isn't connected, or the HAT has none (the GPS sets the time instead)")
elif 0x68 in found and found[0x68] != "UU":
    print("a chip answers at 0x68 but the RTC driver didn't take it: RTC= in headunit.conf may be the wrong type (ds3231?)")
PY
  else echo "i2cdetect not installed (i2c-tools)"; fi
  journalctl -b --no-pager -u headunit-gps-time -n 6 2>&1 | tail -6
  sec "Hudiy"; ls -la "$H/.hudiy/share" 2>&1 | head -40
  (exec 3<>/dev/tcp/127.0.0.1/44405) 2>/dev/null && echo "Hudiy API (44405): answering" || echo "Hudiy API (44405): not answering"
  hp=$(pgrep -u "$UID_" -x hudiy | head -1)
  echo "contacts clean-up (lib/hu-vcf-filter.so): built $([ -f /opt/headunit/lib/hu-vcf-filter.so ] && echo yes || echo no), loaded in Hudiy $([ -n "$hp" ] && grep -qs hu-vcf-filter "/proc/$hp/maps" && echo yes || echo no)"
  sec "accounts / desktop login"; getent passwd 1000 "$U"; grep -E '^(autologin-user|autologin-session|user-session)=' /etc/lightdm/lightdm.conf
  sec "lightdm (first problems, then the end)"; grep -m 15 -iE "fail|error|exit|crit" /var/log/lightdm/lightdm.log 2>&1; echo ...; tail -15 /var/log/lightdm/lightdm.log 2>&1
  sec "starts recorded by the journal"; journalctl --list-boots --no-pager 2>&1 | tail -6
  sec "user journal (this start, last 200)"; journalctl -b --no-pager _UID="$UID_" -n 200 2>&1
  sec "system warnings (this start, last 200)"; journalctl -b --no-pager -p warning -n 200 2>&1
}

[ "${1:-}" = "--redact-test" ] && { redact; exit 0; }      # (tools/tests/test_diag.py)
[ "${1:-}" = "--power-test" ] && { power_words "$2"; exit 0; }   # (tools/tests/test_diag.py)
if [ "${1:-}" != "--bundle" ]; then                       # ---- the boot report on the SD card
  OUT=$B/diag.txt
  sleep "${1:-90}"     # let the desktop and Hudiy start (or fail) first
  renice -n 15 $$ >/dev/null 2>&1; ionice -c 3 -p $$ >/dev/null 2>&1   # and never slow the screens down
  # The boot partition is FAT (the Pi's start-up files live there) and a key-off can cut the power at any
  # moment: the report is put together off the card (a minute or two), then copied over in one go
  # (a fraction of a second), flushed, renamed and flushed again.
  R=$(mktemp "${XDG_RUNTIME_DIR:-/run}/hu-diag.XXXXXX" 2>/dev/null || mktemp)
  report 2>&1 | redact > "$R"
  cp "$R" "$OUT.tmp" && sync -f "$OUT.tmp" 2>/dev/null; mv "$OUT.tmp" "$OUT"; sync; rm -f "$R"
  exit 0
fi

# ---- a bundle for debugging
WHY=$(printf '%s' "${2:-manual}" | tr -cd 'a-z0-9_-' | cut -c1-20)
STAMP=$(date +%Y%m%d-%H%M%S); NAME="headunit-diag-$(conf VEHICLE_ID)-$(cat /opt/headunit/VERSION 2>/dev/null)-$STAMP-$WHY"
T=$(mktemp -d); W=$T/$NAME; mkdir -p "$W/logs" "$W/data"
trap 'rm -rf "$T"' EXIT
renice -n 15 $$ >/dev/null 2>&1; ionice -c 3 -p $$ >/dev/null 2>&1   # never slows the screens down
{ echo "why: $WHY"; report; } 2>&1 | redact > "$W/report.txt"
journalctl -b --no-pager -o short-monotonic -n 4000 2>&1 | redact > "$W/logs/journal-this-start.txt"
journalctl -b --no-pager -o short-monotonic _UID="$UID_" -n 3000 2>&1 | redact > "$W/logs/journal-user-this-start.txt"
if journalctl -b -1 -n 1 --no-pager >/dev/null 2>&1; then          # the start before (a drive that went wrong)
  journalctl -b -1 --no-pager -o short-monotonic -n 4000 2>&1 | redact > "$W/logs/journal-previous-start.txt"
fi
for n in 2 3; do                     # and the two before that (the drive, then a quick start at the destination)
  journalctl -b -$n -n 1 --no-pager >/dev/null 2>&1 || break
  journalctl -b -$n --no-pager -o short-monotonic -n 4000 2>&1 | redact > "$W/logs/journal-start-$n-before.txt"
done
journalctl -u 'headunit-*' --no-pager --since "-7 days" -n 1500 2>&1 | redact > "$W/logs/headunit-services-7-days.txt"
for f in /var/log/headunit-setup.log /var/log/lightdm/lightdm.log "$B/firstboot.log"; do
  [ -f "$f" ] && tail -n 1500 "$f" | redact > "$W/logs/$(basename "$f")"
done
find "$H/.hudiy" "$H/.cache" -maxdepth 5 -name '*.log' -mmin -1440 2>/dev/null | head -8 | while read -r f; do
  tail -n 800 "$f" | redact > "$W/logs/hudiy-$(basename "$(dirname "$f")")-$(basename "$f")"
done
for f in /var/lib/headunit/update/status.json /var/lib/headunit/maps/update-status.json /var/lib/headunit/maps/manifest.json \
         /var/lib/headunit/routing/index-status.json "$H/.config/headunit/boot-times.json" "$H/.config/headunit/display-status.json" \
         "/run/user/$UID_/headunit-boot.json" "/run/user/$UID_/headunit-traffic.json"; do
  [ -f "$f" ] && redact < "$f" > "$W/data/$(basename "$f")"
done
# settings without the car's last position; usage logs (last 7 days) with positions rounded away
python3 - "$H/.config/headunit/settings.json" <<'PY' 2>/dev/null | redact > "$W/data/settings.json"
import json, sys
s = json.load(open(sys.argv[1])); s.pop("lastPos", None); s.pop("trackEmergency", None); print(json.dumps(s, indent=1))   # (no positions, no contacts)
PY
USAGE=$(grep -E '^USAGE_LOG_DIR=' /etc/headunit/headunit.conf | cut -d= -f2); USAGE=${USAGE:-$H/headunit-data/usage}
find "$USAGE" -name '*.jsonl' -mtime -7 2>/dev/null | while read -r f; do redact < "$f" > "$W/data/usage-$(basename "$f")"; done
mkdir -p "$DIAG"
tar -C "$T" -czf "$DIAG/$NAME.tar.gz.part" "$NAME" && mv "$DIAG/$NAME.tar.gz.part" "$DIAG/$NAME.tar.gz"
chown -R "$U:$U" "$DIAG" 2>/dev/null
# keep the newest 10 - and any not uploaded yet (the upload queue, bin/hu_diag_upload.py), up to 30 in all
HU_CONF=${HU_CONF:-/etc/headunit/headunit.conf} python3 "$(dirname "$0")/hu_diag_upload.py" prune "$DIAG" 2>/dev/null \
  || ls -1t "$DIAG"/headunit-diag-*.tar.gz 2>/dev/null | tail -n +11 | xargs -r rm -f
if [ -d "$B" ]; then                                                                 # and 3 on the SD card
  mkdir -p "$B/diag" && cp "$DIAG/$NAME.tar.gz" "$B/diag/$NAME.part" 2>/dev/null && sync \
    && mv "$B/diag/$NAME.part" "$B/diag/$NAME.tar.gz"                                # (FAT: whole files only)
  rm -f "$B"/diag/*.part 2>/dev/null
  ls -1t "$B"/diag/headunit-diag-*.tar.gz 2>/dev/null | tail -n +4 | xargs -r rm -f
fi
sync
echo "$DIAG/$NAME.tar.gz"
