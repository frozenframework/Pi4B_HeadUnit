#!/usr/bin/env bash
# Stage 20: screen setup. DISPLAY_TYPE in /etc/headunit/headunit.conf picks the panel:
#   waveshare-7.9       Waveshare 7.9" HDMI (400x1280 portrait panel, shown as 1280x400) - F-250, Miata
#   hdmi-1024x600       any 7" 1024x600 HDMI + USB-touch panel - Frontier (2-DIN)
#   pi-touch-display-2  official Raspberry Pi Touch Display 2 (DSI, 720x1280 portrait, shown as 1280x720)
#   monitor             any HDMI monitor at its own native resolution (bench testing with mouse + keyboard)
source "$(dirname "$(readlink -f "$0")")/../lib/common.sh"
TYPE=$(conf_get DISPLAY_TYPE waveshare-7.9)
ROT=$(conf_get DISPLAY_ROTATE 0); OUT2=""
U=$(hu_user); H=$(hu_home)

case "$TYPE" in
  waveshare-7.9)
    # The panel tells the Pi its own timing (EDID) and the KMS driver uses it, as Raspberry Pi OS does
    # out of the box. No hdmi_group / hdmi_mode / hdmi_timings / hdmi_force_hotplug: the KMS driver
    # ignores them, and the firmware turns some into an extra video= line of its own that can override
    # the panel's timing (a black screen). Two panels of this model can need different timings, so a
    # forced mode is a last resort: DISPLAY_FORCE_MODE=1 (a panel whose EDID is wrong).
    # Either micro-HDMI port works (HDMI0, next to the power socket, is the usual one).
    OUT=HDMI-A-1; OUT2=HDMI-A-2; MODE=""; ROT=$(conf_get DISPLAY_ROTATE 90)
    BLOCK="# Waveshare 7.9\" HDMI: the panel's own timing (EDID), either HDMI port"
    if [ "$(conf_get DISPLAY_FORCE_MODE 0)" = 1 ]; then
      MODE=400x1280
      CMDV="video=HDMI-A-1:400x1280M@60,rotate=$ROT video=HDMI-A-2:400x1280M@60,rotate=$ROT"
    else
      CMDV="video=HDMI-A-1:rotate=$ROT video=HDMI-A-2:rotate=$ROT"     # (boot text turned with the screen)
    fi;;
  hdmi-1024x600)
    OUT=HDMI-A-1; MODE=1024x600@60
    BLOCK="hdmi_force_hotplug=1
hdmi_group=2
hdmi_mode=87
hdmi_cvt=1024 600 60 6 0 0 0"
    CMDV="video=HDMI-A-1:1024x600M@60,rotate=$ROT";;
  pi-touch-display-2)
    # Portrait panel on the DSI connector; the overlay's rotation turns it landscape.
    OUT=DSI-1; MODE=720x1280@60; ROT=$(conf_get DISPLAY_ROTATE 90)
    BLOCK="dtoverlay=vc4-kms-dsi-ili9881-7inch,rotation=$ROT"
    CMDV="";;
  monitor)
    # The vehicle's DISPLAY_ROTATE is for its car screen; a desk monitor uses MONITOR_ROTATE (default 0).
    # Either micro-HDMI port works ("*" = whichever is connected).
    OUT="*"; MODE=""; ROT=$(conf_get MONITOR_ROTATE 0)
    BLOCK="# desk monitor: its own resolution, either HDMI port"
    CMDV="";;
  *) die "unknown DISPLAY_TYPE $TYPE";;
esac
put_block "$BOOT_CFG" display "$BLOCK"

# Console rotation (boot text) on the single cmdline.txt line - remove any previous headunit entry first.
sed -i -E -e 's/ ?video=HDMI-A-[12]:[^ ]*//g' -e 's/^ +//' "$BOOT_CMDLINE"
[ -n "$CMDV" ] && sed -i "1s|^|$CMDV |" "$BOOT_CMDLINE"

# Desktop (labwc) rotation via kanshi, the same file Raspberry Pi's Screen Configuration writes.
udir "$H/.config/kanshi"
KT=$ROT; [ "$TYPE" = pi-touch-display-2 ] && KT=0      # the DSI overlay already rotates
[ "$KT" = 0 ] && KT=normal                                # kanshi's name for "not rotated"
{
  echo "profile headunit {"
  echo "    output $OUT enable ${MODE:+mode $MODE }position 0,0 transform $KT"
  echo "}"
  if [ -n "$OUT2" ]; then                                 # the screen on the other HDMI port
    echo "profile headunit-hdmi1 {"
    echo "    output $OUT2 enable ${MODE:+mode $MODE }position 0,0 transform $KT"
    echo "}"
  fi
} > "$H/.config/kanshi/config"
chown "$U:$U" "$H/.config/kanshi/config"

# Touch follows the screen's rotation when it's mapped to the output.
RC="$H/.config/labwc/rc.xml"
udir "$H/.config/labwc"
[ -f "$RC" ] || printf '<?xml version="1.0"?>\n<labwc_config>\n</labwc_config>\n' > "$RC"
# Touch turned with the picture: labwc turns the picture (kanshi) but not touch - that takes libinput's
# calibration matrix (bin/hu_touch.py). DISPLAY_TOUCH_MATRIX (six numbers, from Settings > Developer >
# Touch test) overrides it for a panel whose touch sensor sits differently.
TROT=$KT; [ "$TROT" = normal ] && TROT=0
MATRIX=$(python3 "$HU_ROOT/bin/hu_touch.py" matrix "$TROT" "$(conf_get DISPLAY_TOUCH_MATRIX)")
python3 - "$RC" "$OUT" "$MATRIX" <<'PY'
import sys, xml.etree.ElementTree as ET
p, out, matrix = sys.argv[1:]; t = ET.parse(p); r = t.getroot()
for el in r.findall("touch"):
    r.remove(el)
ET.SubElement(r, "touch", {"mouseEmulation": "no", **({} if out == "*" else {"mapToOutput": out})})
li = r.find("libinput")
if li is None: li = ET.SubElement(r, "libinput")
for el in li.findall("device"):
    if el.get("category") == "touch": li.remove(el)
dev = ET.SubElement(li, "device", {"category": "touch"})
ET.SubElement(dev, "calibrationMatrix").text = matrix
# Settings > Developer > Open terminal: show the terminal maximized on top of Hudiy.
wr = r.find("windowRules")
if wr is None: wr = ET.SubElement(r, "windowRules")
for el in wr.findall("windowRule"):
    if el.get("identifier") == "lxterminal": wr.remove(el)
rule = ET.SubElement(wr, "windowRule", {"identifier": "lxterminal"})
for a in ("Maximize", "Raise", "Focus"): ET.SubElement(rule, "action", {"name": a})
t.write(p, xml_declaration=True, encoding="UTF-8")
PY
chown "$U:$U" "$RC"

# A desk monitor bigger than 1920x1080 (Hudiy's limit) is switched to a mode that fits, before Hudiy
# starts: first line of the desktop autostart. Car screens don't need it.
AS="$H/.config/labwc/autostart"; CAP=/opt/headunit/bin/hu-display-cap.sh
touch "$AS"; sed -i "\|$CAP|d" "$AS"
if [ "$TYPE" = monitor ]; then
  if [ -s "$AS" ]; then sed -i "1i $CAP" "$AS"; else echo "$CAP" > "$AS"; fi     # (sed can't insert into an empty file)
fi
chown "$U:$U" "$AS"

# Switching screens without a working one: a file named display.txt with the screen's name in it
# (waveshare-7.9, monitor, ...) in the SD card's headunit folder is applied at the next start
# (bin/hu-display-switch.sh), which then restarts once.
install -m 644 "$HU_ROOT/systemd/headunit-display-switch.service" /etc/systemd/system/
systemctl enable headunit-display-switch.service >/dev/null 2>&1 || true

if command -v raspi-config >/dev/null; then
  # raspi-config picks the account from SUDO_USER; from a service it would fall back to uid 1000.
  SUDO_USER="$U" raspi-config nonint do_boot_behaviour B4 || warn "couldn't set desktop autologin"
  SUDO_USER="$U" raspi-config nonint do_blanking 1 || true
  grep -q "^autologin-user=$U$" /etc/lightdm/lightdm.conf 2>/dev/null || warn "lightdm autologin isn't $U: check /etc/lightdm/lightdm.conf"
fi
say "touch: calibration $MATRIX"
say "display: $TYPE on $( [ "$OUT" = "*" ] && echo "either HDMI port" || echo "$OUT" ), rotation $ROT (change DISPLAY_ROTATE if the picture is upside down)"
