#!/usr/bin/env python3
"""
Screen dimmer for every head-unit screen (runs in the desktop session).

Picks the best method the screen supports:
  backlight  real backlight control through /sys/class/backlight   (Raspberry Pi Touch Display 2)
  ddc        the screen's own brightness over the HDMI cable (DDC/CI) (many HDMI controller boards)
  overlay    a click-through black layer above everything, Hudiy and CarPlay included (any screen,
             e.g. the Waveshare 7.9" whose brightness is only a button on the back)

Settings (Head Unit Settings > Display) live in ~/.config/headunit/settings.json under "display":
  level  manual brightness 5-100, used when auto is off
  auto   follow the dash-light wire: "night" level when the headlights are on, "day" level otherwise.
         Until that wire has been seen on once (bin/hu-power.py: illum_seen - no CarPiHAT yet, or the wire
         not connected), after sunset / before sunrise instead (bin/hu_sun.py, at the last GPS position):
         the map's skins followed the sun, the screen stayed at its day level all night (1.2.70)
  day / night  the two auto levels; method: auto | backlight | ddc | overlay

Day <-> night (auto): the screen eases to the other level over RAMP_S seconds instead of jumping, like the map's skin
change (apps/nav/nav.js morphTo). A level changed in Settings applies at once; so does every change over DDC (each
one is a slow command to the screen).
"""
import json, os, shutil, subprocess, sys, time, logging
from pathlib import Path

log = logging.getLogger("hu-dimmer")
USER_DIR = Path(os.environ.get("USER_DIR", Path.home() / ".config" / "headunit"))
SETTINGS = USER_DIR / "settings.json"
STATUS = USER_DIR / "display-status.json"
POWER_STATE = Path(os.environ.get("POWER_STATE_FILE", "/run/headunit/state.json"))
BACKLIGHT_DIR = Path(os.environ.get("HU_BACKLIGHT_DIR", "/sys/class/backlight"))
DEFAULTS = {"level": 100, "auto": True, "day": 100, "night": 45, "method": "auto"}
MIN_LEVEL = {"backlight": 5, "ddc": 5, "overlay": 20}     # never dim to an unreadable black screen
RAMP_S = float(os.environ.get("HU_DIM_RAMP_S", "2.5"))     # day <-> night: eased over this long (0: at once)
RAMP_EVERY = {"backlight": 0.04, "overlay": 0.04}          # s between steps while easing (25 a second); others: no easing
TICK = 0.25                                                # s between looks at the settings and the lights otherwise

def read_json(p, default):
    try: return json.loads(Path(p).read_text())
    except Exception: return default

def display_settings():
    d = dict(DEFAULTS); d.update(read_json(SETTINGS, {}).get("display", {})); return d

SUN_POS = USER_DIR / "sun-position.json"          # (bin/hu-bridge.py: the last GPS position, rounded)
_sun = {"at": -1e9, "night": None}

def sun_night(now=None):
    """After sunset at the last known position (None: no position known, or the clock isn't set)."""
    if now is None and time.monotonic() - _sun["at"] < 30: return _sun["night"]          # (worked out every 30 s)
    now = time.time() if now is None else now
    night = None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent)); import hu_sun
        sp = read_json(SUN_POS, None) or {}
        lat, lon = sp.get("lat"), sp.get("lon")
        if lat is None:
            lp = read_json(SETTINGS, {}).get("lastPos")
            if lp: lon, lat = lp[0], lp[1]
        if lat is not None and now > 1_735_689_600:          # (a clock that says years ago isn't set)
            night = hu_sun.is_night(float(lat), float(lon), now)
    except Exception as e:
        log.info("sun: %s", e)
    _sun.update(at=time.monotonic(), night=night)
    return night

def night_now():
    """(night, from): the dash-light wire once it has been seen working, else the sun."""
    st = read_json(POWER_STATE, {})
    if st.get("illum_seen"): return bool(st.get("illum", False)), "lights"
    n = sun_night()
    return bool(n), "sun" if n is not None else "none"

def target_level(d, night):
    lvl = (d["night"] if night else d["day"]) if d.get("auto") else d["level"]
    return max(0, min(100, int(lvl)))

# ---------------------------------------------------------------- methods
class Backlight:
    name = "backlight"; label = "Screen backlight"
    def __init__(self):
        devs = sorted(BACKLIGHT_DIR.glob("*/brightness")) if BACKLIGHT_DIR.exists() else []
        if not devs: raise RuntimeError("no backlight device")
        self.path = devs[0]; self.max = int((self.path.parent / "max_brightness").read_text())
    def set(self, pct):
        self.path.write_text(str(max(1, round(self.max * pct / 100))))

class DDC:
    name = "ddc"; label = "Screen brightness over HDMI (DDC/CI)"
    def __init__(self):
        if not shutil.which("ddcutil"): raise RuntimeError("ddcutil missing")
        r = subprocess.run(["ddcutil", "--brief", "getvcp", "10"], capture_output=True, text=True, timeout=15)
        if r.returncode != 0 or "VCP 10" not in r.stdout: raise RuntimeError("screen doesn't answer DDC/CI")
        self.last = None
    def set(self, pct):
        if pct != self.last:
            subprocess.run(["ddcutil", "--noverify", "setvcp", "10", str(pct)], capture_output=True, timeout=15)
            self.last = pct

class Overlay:
    """Fullscreen black layer on the Wayland 'overlay' layer with an empty input region, so taps go through."""
    name = "overlay"; label = "Software dimming (overlay)"
    def __init__(self):
        import gi
        gi.require_version("Gtk", "3.0"); gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import Gtk, GtkLayerShell, GLib
        import cairo
        self.Gtk, self.GLib, self.cairo = Gtk, GLib, cairo
        self.alpha = 0.0
        w = Gtk.Window(); self.win = w
        GtkLayerShell.init_for_window(w)
        GtkLayerShell.set_layer(w, GtkLayerShell.Layer.OVERLAY)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(w, edge, True)
        GtkLayerShell.set_exclusive_zone(w, -1)
        GtkLayerShell.set_keyboard_mode(w, GtkLayerShell.KeyboardMode.NONE)
        GtkLayerShell.set_namespace(w, "headunit-dimmer")
        w.set_app_paintable(True)
        visual = w.get_screen().get_rgba_visual()
        if visual is None or not w.get_screen().is_composited():
            raise RuntimeError("no transparent windows on this screen: an overlay would black it out")
        w.set_visual(visual)
        w.connect("draw", self._draw)
        w.connect("realize", lambda *_: w.input_shape_combine_region(cairo.Region()))
    def _draw(self, _w, cr):
        cr.set_source_rgba(0, 0, 0, self.alpha); cr.set_operator(self.cairo.OPERATOR_SOURCE); cr.paint()
        return False
    def set(self, pct):
        a = round(1 - pct / 100, 3)
        if a == self.alpha: return
        self.alpha = a
        if a <= 0.001: self.win.hide()
        else:
            if not self.win.get_visible():               # (easing: shown once, then only redrawn)
                self.win.show_all(); self.win.input_shape_combine_region(self.cairo.Region())
            self.win.queue_draw()

def pick(method):
    order = {"auto": [Backlight, DDC, Overlay], "backlight": [Backlight], "ddc": [DDC], "overlay": [Overlay]}[method]
    errors = []
    for cls in order:
        try:
            m = cls(); log.info("dimming method: %s", m.name); return m, errors
        except Exception as e:
            errors.append(f"{cls.name}: {e}")
    raise RuntimeError("; ".join(errors))

# ---------------------------------------------------------------- loop
class Dimmer:
    def __init__(self, method_obj, errors=(), clock=time.monotonic):
        self.m, self.errors, self.clock = method_obj, list(errors), clock
        self.applied = self.seen = self.src = self.cfg = None   # the level asked for; the day/night verdict and settings behind it
        self.shown, self.ramp = None, None             # the level on the screen; (from, to, started) while easing
    def show(self, pct):
        pct = int(round(pct))
        if pct != self.shown: self.m.set(pct); self.shown = pct
    def step(self):
        d = display_settings()
        night, src = night_now()
        want = max(MIN_LEVEL[self.m.name], target_level(d, night))
        cfg = (d.get("auto"), d.get("day"), d.get("night"), d.get("level"))
        if (want, night, src) != (self.applied, self.seen, self.src):
            if want != self.applied:
                flip = d.get("auto") and self.seen is not None and night != self.seen and cfg == self.cfg   # day <-> night alone
                if flip and RAMP_S > 0 and self.m.name in RAMP_EVERY and self.shown is not None:
                    self.ramp = (self.shown, want, self.clock())
                else:
                    self.ramp = None; self.show(want)
            self.applied, self.seen, self.src = want, night, src
            STATUS.parent.mkdir(parents=True, exist_ok=True)
            STATUS.write_text(json.dumps({"method": self.m.name, "label": self.m.label, "applied": want, "night": night, "from": src,
                                          "min": MIN_LEVEL[self.m.name], "notes": self.errors, "t": time.time()}))
        self.cfg = cfg
        if self.ramp:
            a, b, t0 = self.ramp
            k = min(1.0, (self.clock() - t0) / RAMP_S)
            self.show(a + (b - a) * k * k * (3 - 2 * k))     # eased: starts and ends gently
            if k >= 1: self.ramp = None
        return True
    def every(self):
        """Seconds to the next step: quick while easing, else TICK."""
        return RAMP_EVERY[self.m.name] if self.ramp else TICK

def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    d = display_settings()
    for _ in range(60):                       # the desktop may still be starting
        try:
            m, errs = pick(d.get("method", "auto")); break
        except Exception as e:
            log.info("waiting for display: %s", e); time.sleep(2)
    else:
        sys.exit("no dimming method available")
    dim = Dimmer(m, errs)
    if isinstance(m, Overlay):                # GTK main loop drives the overlay; poll settings from it
        def tick():
            try: dim.step()
            finally: m.GLib.timeout_add(int(dim.every() * 1000), tick)     # (a failed step doesn't stop the dimmer)
            return False
        tick(); m.Gtk.main()
    else:
        while True:
            dim.step(); time.sleep(dim.every())

if __name__ == "__main__":
    main()
