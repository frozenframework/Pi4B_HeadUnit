"""Screens: the Waveshare 7.9" (a 400x1280 portrait panel shown turned, 1280x400) gets its own timing
from the panel (EDID) instead of forced firmware timings, works on either HDMI port, and is never
switched to a mode it can't show; a screen type can be switched from the SD card when nothing shows."""
import json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
T = Path(tempfile.mkdtemp())

# 1) setup.d/20-display.sh in a sandbox (boot files, home and system calls redirected)
(T / "setup.d").mkdir(); (T / "lib").mkdir(); (T / "home").mkdir()
shutil.copy(ROOT / "setup.d/20-display.sh", T / "setup.d/20-display.sh")
(T / "lib/common.sh").write_text((ROOT / "lib/common.sh").read_text() + f"""
HU_ROOT={ROOT}; HU_CONF={T}/hu.conf; BOOT_CFG={T}/config.txt; BOOT_CMDLINE={T}/cmdline.txt; HU_LOG={T}/setup.log
hu_user() {{ id -un; }}; hu_home() {{ echo {T}/home; }}; udir() {{ mkdir -p "$@"; }}
chown() {{ :; }}; install() {{ :; }}; systemctl() {{ :; }}
""")
BASE_CFG = "[all]\ndtoverlay=vc4-kms-v3d\nmax_framebuffers=2\n"
OLD_BLOCK = ("# >>> headunit:display\nhdmi_force_hotplug=1\nhdmi_group=2\nhdmi_mode=87\n"
             "hdmi_timings=400 0 70 10 60 1280 0 20 10 12 0 0 0 60 0 43000000 3\n# <<< headunit:display\n")
def setup(conf, cmdline="console=tty1 root=PARTUUID=x rootwait quiet splash"):
    (T / "hu.conf").write_text(conf)
    (T / "config.txt").write_text(BASE_CFG + OLD_BLOCK); (T / "cmdline.txt").write_text(f"video=HDMI-A-1:400x1280M@60,rotate=90 {cmdline}\n")
    r = subprocess.run(["bash", str(T / "setup.d/20-display.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return (T / "config.txt").read_text(), (T / "cmdline.txt").read_text(), (T / "home/.config/kanshi/config").read_text(), \
           (T / "home/.config/labwc/rc.xml").read_text(), (T / "home/.config/labwc/autostart").read_text()

cfg, cmd, kan, rc, auto = setup("HU_USER=x\nDISPLAY_TYPE=waveshare-7.9\nDISPLAY_ROTATE=90\n")
assert "dtoverlay=vc4-kms-v3d" in cfg and not re.search(r"^hdmi_(timings|group|mode|force_hotplug)", cfg, re.M), cfg
assert cmd.startswith("video=HDMI-A-1:rotate=90 video=HDMI-A-2:rotate=90 console=tty1") and cmd.count("video=") == 2, cmd
assert "output HDMI-A-1 enable position 0,0 transform 90" in kan and "output HDMI-A-2 enable position 0,0 transform 90" in kan, kan
assert "mode " not in kan, "the panel's own mode"
assert 'mapToOutput="HDMI-A-1"' in rc and "hu-display-cap.sh" not in auto
assert '<device category="touch"><calibrationMatrix>0 -1 1 1 0 0</calibrationMatrix></device>' in rc, rc   # touch turned with the picture
print("1) Waveshare 7.9: the panel's own timing (no firmware hdmi_* lines), turned 90; either HDMI port; old settings replaced")

cfg, cmd, kan, rc, auto = setup("HU_USER=x\nDISPLAY_TYPE=waveshare-7.9\nDISPLAY_ROTATE=270\nDISPLAY_FORCE_MODE=1\n")
assert cmd.startswith("video=HDMI-A-1:400x1280M@60,rotate=270 video=HDMI-A-2:400x1280M@60,rotate=270 "), cmd
assert "mode 400x1280 position" in kan and "transform 270" in kan
assert "<calibrationMatrix>0 1 0 -1 0 1</calibrationMatrix>" in rc and rc.count('category="touch"') == 1, rc
cfg, cmd, kan, rc, auto = setup("HU_USER=x\nDISPLAY_TYPE=waveshare-7.9\nDISPLAY_ROTATE=90\nDISPLAY_TOUCH_MATRIX=0,1,0,-1,0,1\n")
assert "<calibrationMatrix>0 1 0 -1 0 1</calibrationMatrix>" in rc, "the touch test's fix overrides the rotation's matrix"
print("2) DISPLAY_FORCE_MODE=1: 400x1280 forced on the kernel line (a panel with a wrong EDID); rotation 270")

cfg, cmd, kan, rc, auto = setup("HU_USER=x\nDISPLAY_TYPE=monitor\nDISPLAY_ROTATE=90\n")
assert "video=" not in cmd and "output * enable position 0,0 transform normal" in kan and "headunit-hdmi1" not in kan
assert "<calibrationMatrix>1 0 0 0 1 0</calibrationMatrix>" in rc
assert "hu-display-cap.sh" in auto
print("3) a desk monitor: no rotation, either port, the 1920x1080 cap at start")

# 2) the cap for Hudiy's 1920x1080 limit counts a portrait panel as within it (it used to switch the
#    Waveshare to 1280x720, which the panel can't show: a black screen)
fake = T / "bin"; fake.mkdir()
(fake / "wlr-randr").write_text('#!/bin/sh\nif [ "$1" = "--json" ]; then cat "$CAPJSON"; elif [ -z "$1" ]; then exit 0; else echo "SET $*" >> "$CAPLOG"; fi\n')
(fake / "wlr-randr").chmod(0o755)
def cap(outs):
    (T / "w.json").write_text(json.dumps(outs)); log = T / "cap.log"; log.unlink(missing_ok=True)
    subprocess.run(["sh", str(ROOT / "bin/hu-display-cap.sh")], env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "CAPJSON": str(T / "w.json"),
                   "CAPLOG": str(log)}, check=True, capture_output=True)
    return log.read_text() if log.exists() else ""
M = lambda w, h, **k: {"width": w, "height": h, "refresh": 60.0, **k}
assert cap([{"name": "HDMI-A-1", "enabled": True, "modes": [M(400, 1280, preferred=True, current=True), M(1280, 720), M(1024, 768)]}]) == ""
assert "--mode 1920x1080@60.000" in cap([{"name": "HDMI-A-1", "enabled": True, "modes": [M(2560, 1440, current=True), M(1920, 1080)]}])
assert cap([{"name": "HDMI-A-1", "enabled": True, "modes": [M(1080, 1920, current=True), M(800, 600)]}]) == "", "a portrait 1080x1920 is fine too"
print("4) the 1920x1080 cap leaves a portrait panel alone; a 2560x1440 monitor still goes to 1920x1080")

# 3) touch follows the screen to the other HDMI port
sys.path.insert(0, str(ROOT / "bin"))
import importlib.util
spec = importlib.util.spec_from_file_location("hds", ROOT / "bin/hu-desktop-start.py"); hds = importlib.util.module_from_spec(spec); spec.loader.exec_module(hds)
drm = T / "drm"
for name, st in (("card1-HDMI-A-1", "disconnected"), ("card1-HDMI-A-2", "connected")):
    (drm / name).mkdir(parents=True); (drm / name / "status").write_text(st + "\n")
rcx = T / "rc.xml"; rcx.write_text('<?xml version="1.0"?>\n<labwc_config><touch mouseEmulation="no" mapToOutput="HDMI-A-1" /></labwc_config>')
import subprocess as sp
calls = []
class FakeSP:
    @staticmethod
    def run(cmd, **k): calls.append(cmd)
sys.modules["subprocess"] = FakeSP
try:
    assert hds.touch_follows_screen(drm, rcx) == "HDMI-A-2" and 'mapToOutput="HDMI-A-2"' in rcx.read_text() and calls == [["labwc", "--reconfigure"]]
    assert hds.touch_follows_screen(drm, rcx) is None, "already right: nothing to do"
    (drm / "card1-HDMI-A-1" / "status").write_text("connected\n")
    assert hds.touch_follows_screen(drm, rcx) is None, "two screens: left as set up"
finally:
    sys.modules["subprocess"] = sp
print("5) touch follows the screen to the other HDMI port (labwc told); two screens: left alone")

# 4) the SD-card switch: display.txt -> setup --set DISPLAY_TYPE ... --only 20-display, then one restart
boot = T / "bootfs"; boot.mkdir()
fake_setup = T / "fake-setup.sh"; fake_setup.write_text(f'#!/bin/sh\necho "$@" > {T}/setup-args\n'); fake_setup.chmod(0o755)
def switch(text):
    (boot / "display.txt").write_text(text)
    subprocess.run(["bash", str(ROOT / "bin/hu-display-switch.sh")], env={**os.environ, "HU_BOOTFS": str(boot), "HU_SETUP": str(fake_setup), "HU_NO_REBOOT": "1"},
                   check=True, capture_output=True)
    assert not (boot / "display.txt").exists()
    return (boot / "display.txt.done").read_text(), (T / "setup-args").read_text().strip() if (T / "setup-args").exists() else ""
done, args = switch("waveshare-7.9 270\r\n")
assert args == "--yes --set DISPLAY_TYPE=waveshare-7.9 --set DISPLAY_ROTATE=270 --only 20-display" and done.startswith("done"), (args, done)
(T / "setup-args").unlink(); done, args = switch("# my screen\nmonitor\n")
assert args == "--yes --set DISPLAY_TYPE=monitor --only 20-display", args
(T / "setup-args").unlink(); done, args = switch("bogus; rm -rf /\n")
assert args == "" and done.startswith("not a screen type"), done
svc = (ROOT / "systemd/headunit-display-switch.service").read_text()
assert "ConditionPathExists=/boot/firmware/headunit/display.txt" in svc and "Before=display-manager.service" in svc
print("6) display.txt on the SD card switches the screen type (and rotation) at the next start; anything else is refused")
# screen on at every start: a connected screen the desktop left off is switched on
ran = []
class R:
    def __init__(self, out=""): self.stdout = out
def fake_run(cmd, **k):
    ran.append(cmd)
    return R(json.dumps([{"name": "HDMI-A-1", "enabled": False, "modes": [M(400, 1280)]}, {"name": "HDMI-A-2", "enabled": True, "modes": [M(400, 1280)]},
                         {"name": "Writeback-1", "enabled": False, "modes": []}])) if cmd[:2] == ["wlr-randr", "--json"] else R()
real_which = shutil.which
hds_shutil = __import__("shutil"); hds_shutil.which = lambda n: "/usr/bin/" + n if n == "wlr-randr" else None
try:
    assert hds.screen_on(fake_run) == ["HDMI-A-1"] and ["wlr-randr", "--output", "HDMI-A-1", "--on"] in ran
finally:
    hds_shutil.which = real_which
src = (ROOT / "bin/hu-desktop-start.py").read_text(); assert '"setvcp", "D6", "1"' in src and "start_new_session=True" in src
print("6b) screen on at start: a screen left off is switched on; DDC/CI 'power on' sent in the background")

# 5) Settings > Display > Screen rotation: the root helper checks the angle before anything changes; the
#    bridge keeps it (helper -> setup --set DISPLAY_ROTATE / MONITOR_ROTATE) and turns the running screen
r = subprocess.run(["bash", str(ROOT / "bin/hu-system.sh"), "rotate", "45"], capture_output=True, text=True)
assert r.returncode == 2 and json.loads(r.stdout)["error"] == "use 0, 90, 180 or 270", r.stdout
r = subprocess.run(["bash", str(ROOT / "bin/hu-system.sh"), "rotate", "90; reboot"], capture_output=True, text=True)
assert r.returncode == 2, r.stdout
helper = (ROOT / "bin/hu-system.sh").read_text()
assert '--set "$key=$2" --only 20-display' in helper and 'MONITOR_ROTATE || echo DISPLAY_ROTATE' in helper and '"rotate": %s' in helper
bridge = (ROOT / "bin/hu-bridge.py").read_text()
assert 'run_helper, "rotate", str(deg)' in bridge and '"--transform", t' in bridge and "def rotate_now(deg)" in bridge
theme = (ROOT / "apps/theme/theme.js").read_text()
assert "api('/api/system', { json: { rotate: next } })" in theme and 'id="rotateBtn"' in (ROOT / "apps/theme/index.html").read_text()
print("7) Settings > Display > Screen rotation: 0 / 90 / 180 / 270, checked by the root helper, kept and applied at once")
css = (ROOT / "apps/theme/theme.css").read_text(); js = (ROOT / "apps/theme/theme.js").read_text()
assert "#side button { flex: 0 0 auto; min-height: 58px" in css and "#side #exitBtn { position: sticky" in css and ".more-below" in css
assert "scrollCue(document.querySelector('main')); scrollCue($('side'))" in js and "main.scrollTop = 0" in js
print("8) Settings: bigger menu buttons and rows, both columns scroll (Back to map stays on top), the edge fades where there's more")
for b in ("$('rotateBtn').onclick = rotateMenu", "dropdown(b, RADII.map(", "dropdown($('avoidCams'),", "dropdown($('voicePack'),",
          "choice('phoneScreen', 'phoneScreen',", "choice('mapView', 'mapView',", "choice('units', 'units',"):
    assert b in js, b
assert "RADII[(RADII.indexOf(cur) + 1)" not in js and "+ 90) % 360" not in js, "no more tap-to-cycle"
assert "#dropdown.cols" in css and "#ddShade" in css
print("9) settings with choices open a drop-down with all of them (radius, rotation, cameras, voice, phone, map view, units)")
print("display: all tests passed")
