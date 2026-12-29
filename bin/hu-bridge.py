#!/usr/bin/env python3
"""
headunit bridge: one small local web service that the Hudiy web apps talk to.

  /apps/...                 static web apps (nav, music, radio, theme)
  /maps/basemap.pmtiles     offline map tiles (HTTP range requests)
  /api/gps/stream           live GPS (Server-Sent Events, from gpsd)
  /api/route                offline routing (Valhalla)
  /api/route/options        every route choice side by side (before Go)
  /api/search               offline place search (SQLite FTS5)
  /api/music/...            iPod / USB library through MPD
  /api/radio/...            AM/FM through RTL-SDR
  /api/settings, /api/favorites, /api/log, /api/status

It listens on 127.0.0.1 only: nothing on the Wi-Fi network can reach it.
"""
import asyncio, json, os, re, shutil, signal, sqlite3, subprocess, sys, time, logging, math, threading
from pathlib import Path
from aiohttp import web
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hu_safe                          # (files that survive the power going off mid-write)

log = logging.getLogger("hu-bridge")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------------------------------------------------------- configuration
def load_conf(path):
    conf = {}
    try:
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            conf[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return conf

CONF = load_conf(os.environ.get("HU_CONF", "/etc/headunit/headunit.conf"))
def C(key, default=""):
    return os.environ.get(key, CONF.get(key, default))

PORT = int(C("BRIDGE_PORT", "8765"))
APP_DIR = Path(C("APP_DIR", "/opt/headunit/apps"))
VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip() if (Path(__file__).resolve().parent.parent / "VERSION").exists() else "dev"
DATA_DIR = Path(C("DATA_DIR", "/var/lib/headunit"))
USER_DIR = Path(C("USER_DIR", str(Path.home() / ".config" / "headunit")))
LOG_DIR = Path(C("USAGE_LOG_DIR", str(Path.home() / "headunit-data" / "usage")))
MEDIA_ROOT = Path(C("MEDIA_ROOT", "/media/hu"))
STATE_FILE = Path(C("POWER_STATE_FILE", "/run/headunit/state.json"))
ANT_GPIO = C("ANT_GPIO", "")
MAPS_DIR = DATA_DIR / "maps"
ROUTING_TAR = DATA_DIR / "routing" / "valhalla_tiles.tar"
SEARCH_DB = DATA_DIR / "search" / "search.sqlite"
for d in (USER_DIR, LOG_DIR):
    d.mkdir(parents=True, exist_ok=True)

# Languages offered in Settings > Region & language (the 10 most spoken in US homes, Census ACS 2024).
# valhalla = turn-by-turn text from the router (None: the nav app writes it from its own phrase list),
# voice = espeak-ng voice for spoken prompts (the first one installed is used).
LANGS = {
    "en": {"valhalla": "en-US", "voice": ["en-us"]},
    "es": {"valhalla": "es-ES", "voice": ["es-419", "es"]},
    "zh": {"valhalla": None, "voice": ["cmn", "zh"]},
    "tl": {"valhalla": None, "voice": ["tl", "fil", "id"]},
    "vi": {"valhalla": "vi-VN", "voice": ["vi"]},
    "ar": {"valhalla": "ar-SA", "voice": ["ar"]},
    "fr": {"valhalla": "fr-FR", "voice": ["fr-fr", "fr"]},
    "ko": {"valhalla": "ko-KR", "voice": ["ko"]},
    "pt": {"valhalla": "pt-BR", "voice": ["pt-br", "pt"]},
    "hi": {"valhalla": "hi-IN", "voice": ["hi"]},
}
def system_language():
    """Language code from the system locale (/etc/default/locale), e.g. es_US.UTF-8 -> es."""
    try:
        for line in Path("/etc/default/locale").read_text().splitlines():
            if line.startswith("LANG="):
                code = line.split("=", 1)[1].strip('"')[:2]
                return code if code in LANGS else "en"
    except OSError:
        pass
    return "en"

DEFAULT_SETTINGS = {"theme": C("DEFAULT_THEME", "neon-overdrive"), "units": "imperial", "voice": True,
                    "language": system_language(), "lastPos": None, "activeRoute": None,
                    "syncHudiyColors": True, "nightAuto": True, "startOnMap": True, "phoneScreen": "map", "callScreen": "map",
                    "voicePack": "standard", "mapView": "bird", "routeStyle": C("ROUTE_STYLE", "fastest"),
                    "hillStops": C("HILL_STOPS", "balanced"),
                    "avoidCameras": C("AVOID_CAMERAS", "off"), "avoidCamerasWhich": "flock", "routeChoices": True, "searchRadius": 20,
                    "dayNight": False, "dayTheme": "sunset-junction", "nightTheme": C("DEFAULT_THEME", "neon-overdrive"),
                    "display": {"level": 100, "auto": True, "day": 100, "night": 45, "method": "auto"}, "radio": {"band": "FM", "FM": 101100, "AM": 740,
                    "presets": {"FM": [], "AM": []}},
                    "btSpeaker": None, "btSpeakers": [], "btSpeakerAuto": True, "btDriver": "car", "btCarToo": False,
                    "btLowDelay": True, "mic": "auto", "traffic": True, "gMeter": C("G_METER", "0") == "1",
                    "focusMode": C("FOCUS_MODE", "1") == "1",
                    "trackOffer": C("TRACK_MODE", "0") == "1", "trackApp": "other", "trackCallouts": "splits", "trackUpload": True,
                    "trackEmergency": [], "uploadHotspot": C("DIAG_UPLOAD_METERED", "0") == "1",
                    "paceNotes": "both", "paceLead": 4, "rxCone": 2, "tsdFactor": 1}

def read_json(p, default):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default

def write_json(p, data):
    """Written whole or not at all, also if the power goes off right then (the route in progress lives
    in settings.json): bin/hu_safe.py (a temp file flushed to the SD card, renamed over the old one)."""
    hu_safe.write_atomic(p, json.dumps(data, indent=1))

def settings():
    s = dict(DEFAULT_SETTINGS); s.update(read_json(USER_DIR / "settings.json", {}))
    return s

# ---------------------------------------------------------------- usage log (for tuning after test drives)
# Until the clock is known to be right, events wait in pending.jsonl (on the card all the same): with no
# clock chip and no internet the Pi starts from the time it last shut down, and the first minutes of a
# morning drive were filed under the evening before (1.2.70). When the clock is set (the GPS receiver's own
# clock, a fix, internet time - a jump of the clock against the Pi's running time), they move to the right
# day with their times corrected. Never set within CLOCK_WAIT s: they go in as they are, marked clock="unset".
CLOCK_FILE = Path(C("CLOCK_FILE", "/run/headunit-clock.json"))              # (bin/hu-gps-time.py)
PENDING_LOG = LOG_DIR / "pending.jsonl"
_log_lock = threading.Lock()
_clk = {"ok": False, "base": time.time() - time.monotonic(), "how": None}

def rtc_set_clock():
    """The clock chip set the clock at this start: the kernel read it at boot (/sys/class/rtc/rtc0/hctosys = 1).
    Not just "a chip is there": 1.2.88's first evening with the CarPiHAT's chip, the kernel couldn't read it
    ("hctosys: unable to read the hardware clock"), the Pi started from the time it last shut down (4.5 h
    behind) - and that was taken as right, the start's events filed at lunchtime."""
    rtc = Path(C("RTC_DEV", "/dev/rtc0"))
    if not rtc.exists(): return False
    try: return Path(C("RTC_HCTOSYS", f"/sys/class/rtc/{rtc.name}/hctosys")).read_text().strip() == "1"
    except OSError: return False

def clock_known():
    """How the clock is known to be right (None: not yet): a clock chip, the GPS, internet time, or a jump."""
    if rtc_set_clock() and time.time() > 1_735_689_600: return "rtc"     # (a chip that lost its battery says 2000)
    r = read_json(CLOCK_FILE, {}) or {}
    rx = r.get("gps_rtc") or {}
    if r.get("action") == "set" or r.get("why") == "already right": return "gps"
    if rx.get("action") in ("set", "right"): return "gps_clock"
    if "internet" in str(r.get("why", "")): return "internet"
    if abs(time.time() - time.monotonic() - _clk["base"]) > 60: return "jump"
    try:
        if subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True,
                          timeout=3).stdout.strip() == "yes": return "internet"
    except (OSError, subprocess.SubprocessError):
        pass
    return None

def _append(recs):
    """Records to their day's file (by their own time). Called with _log_lock held."""
    by_day = {}
    for r in recs: by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(r["t"])), []).append(r)
    for day, rs in by_day.items():
        path = LOG_DIR / (day + ".jsonl")
        with open(path, "a") as f: f.write("".join(json.dumps(r) + "\n" for r in rs))
        hu_safe.sync_soon(path)

def clock_settled(how, unset=False):
    """The clock is right now (or given up on): the waiting events to their days, their times worked out
    again from the Pi's running time when each was logged (mono: the same clock for every program of a start)."""
    with _log_lock:
        if _clk["ok"]: return
        recs, off = _pending_out(keep_this_start=False, unset=unset)
        _clk.update(ok=True, how=how)
    if not unset: usage("clock_ok", how=how, off_s=round(off, 1), held=len(recs))

def _pending_out(keep_this_start, unset=False):
    """Move pending.jsonl's events to their days. Another start's (or all, unset): as they are, clock="unset";
    this start's: times corrected - or, keep_this_start, left waiting. Called with _log_lock held."""
    now, mono, recs, keep, off = time.time(), time.monotonic(), [], [], 0.0
    for line in hu_safe.read_lines(PENDING_LOG):
        try: r = json.loads(line)
        except ValueError: continue
        if not isinstance(r, dict) or "t" not in r: continue
        if r.get("boot") == BOOT_ID and keep_this_start: keep.append(line); continue
        b, m = r.pop("boot", None), r.pop("mono", None)
        if b != BOOT_ID or unset or m is None: r["clock"] = "unset"
        else: t = round(now - (mono - m), 3); off = t - r["t"]; r["t"] = t
        recs.append(r)
    _append(recs)
    if keep: hu_safe.write_atomic(PENDING_LOG, "".join(l + "\n" for l in keep))
    else:
        try: PENDING_LOG.unlink()
        except OSError: pass
    return recs, off

try: BOOT_ID = Path("/proc/sys/kernel/random/boot_id").read_text().strip()[:8]
except OSError: BOOT_ID = "?"
with _log_lock:
    if PENDING_LOG.exists(): _pending_out(keep_this_start=True)     # an earlier start's events that never got a right clock
_how = clock_known()
if _how:
    with _log_lock:
        if PENDING_LOG.exists(): _pending_out(keep_this_start=False)  # (this start's, from before a bridge restart)
    _clk.update(ok=True, how=_how)

def usage(event, **fields):
    rec = {"t": round(time.time(), 3), "event": event, **fields}
    with _log_lock:
        if _clk["ok"]:
            _append([rec]); return
        with open(PENDING_LOG, "a") as f:
            f.write(json.dumps({**rec, "boot": BOOT_ID, "mono": round(time.monotonic(), 2)}) + "\n")
    hu_safe.sync_soon(PENDING_LOG)          # on the SD card within 2 s (a key-off can cut the power any time)

async def clock_watch():
    """Every 2 s until the clock is right (or CLOCK_WAIT s pass)."""
    start = time.monotonic(); loop = asyncio.get_running_loop()
    while not _clk["ok"]:
        how = await loop.run_in_executor(None, clock_known)
        if how: await loop.run_in_executor(None, clock_settled, how); break
        if time.monotonic() - start > float(C("CLOCK_WAIT", "1800")):
            await loop.run_in_executor(None, lambda: clock_settled(None, unset=True)); break
        await asyncio.sleep(2)

# ---------------------------------------------------------------- GPS (gpsd)
GPSD_PORT = int(C("GPSD_PORT", "2947"))
GPS_SETUP_FILE = Path(C("GPS_SETUP_FILE", "/run/headunit-gps.json"))      # (bin/hu-gps-setup.py)
GNSS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 5: "QZSS", 6: "GLONASS"}

def gnss_of(sat):
    """Which satellite system a SKY satellite belongs to (gnssid, or gpsd's PRN ranges for NMEA receivers)."""
    if sat.get("gnssid") in GNSS: return GNSS[sat["gnssid"]]
    p = sat.get("PRN") or 0
    return ("GPS" if 1 <= p <= 63 else "GLONASS" if 64 <= p <= 96 else "SBAS" if 120 <= p <= 158 else "QZSS" if 193 <= p <= 202
            else "Galileo" if 301 <= p <= 336 else "BeiDou" if 401 <= p <= 463 else "other")

USB_GPS_IDS = {"1546": None, "10c4": "ea60", "067b": "2303", "1163": None, "0e8d": "3329"}   # (udev/61-headunit-gps.rules)

def usb_gps_plugged(sys_usb="/sys/bus/usb/devices"):
    """USB devices that look like a GPS receiver, whether or not gpsd has them: [(vid:pid, product)]."""
    out = []
    for d in Path(sys_usb).glob("*"):
        try:
            vid = (d / "idVendor").read_text().strip(); pid = (d / "idProduct").read_text().strip()
        except OSError:
            continue
        try: prod = (d / "product").read_text().strip()
        except OSError: prod = ""
        if (vid in USB_GPS_IDS and USB_GPS_IDS[vid] in (None, pid)) or any(w in prod.lower() for w in ("gps", "gnss")):
            out.append((f"{vid}:{pid}", prod))
    return out

def gps_setup():
    """What bin/hu-gps-setup.py set the receiver in use to (satellite systems), if it's still plugged in."""
    s = read_json(GPS_SETUP_FILE, None)
    return s if isinstance(s, dict) and s.get("device") in gps.devices else None

import hu_gforce

class GPS:
    """Position from gpsd (127.0.0.1:2947). Besides the fix, keeps what's needed to tell why there's no
    position: no receiver handed to gpsd (none plugged in, or one gpsd wasn't told about), or a
    receiver that hasn't found enough satellites yet (no view of the sky, or a cold start)."""
    def __init__(self):
        self.fix = {"mode": 0}
        self.devices = {}             # path -> driver, from gpsd's DEVICES / DEVICE reports
        self.seen = self.used = 0     # satellites in view / used, from SKY
        self.snr = None               # average signal of the satellites used (dB-Hz): ~40+ good sky, under ~30 weak (dash, roof, rain)
        self.systems = {}             # "GLONASS": [in view, used]
        self.connected = False; self.error = ""
        # how long the GPS has had (or not had) a position: the Pi's own running time, not the clock - the
        # clock jumps hours when it's set after the start (no internet / no clock chip: 1.2.70's log said a
        # fix had lasted 37609 s). A fix gone for under LOST_S s (one or two missed fixes) isn't "lost":
        # counted in blips, in the minute-by-minute GPS line.
        self.since_m = time.monotonic(); self.lost = None; self.blips = 0
        self.subscribers = set()
        self.on_fix = None            # (each fix also to the traffic learner: bin/hu_traffic.py)
        self.gforce = hu_gforce.GForce()   # the map's g-meter, from speed and heading (bin/hu_gforce.py)
    LOST_S = 3
    def info(self):
        """The fix plus receivers / satellites, for the map (SSE) and Settings > Developer."""
        state = ("fix" if (self.fix.get("mode") or 0) >= 2 and self.fix.get("lat") is not None
                 else "searching" if self.devices else "no_gpsd" if not self.connected else "no_receiver")
        return {**self.fix, "state": state, "receivers": len(self.devices), "drivers": sorted({d for d in self.devices.values() if d}),
                "seen": self.seen, "used": self.used, "systems": self.systems, "since": int(time.time() - (time.monotonic() - self.since_m)), "snr": self.snr,
                **({"antenna": a} if (a := self.antenna()) else {}), **({"error": self.error} if self.error else {})}
    def antenna(self):
        """The Adafruit's own report: "internal", "external" (an antenna in its u.FL socket) or None - the map
        believes a precise fix sooner with an external one (apps/nav/nav.js gpsPrecise). Read every 30 s."""
        now = time.monotonic()
        if now - getattr(self, "_ant_at", -99) > 30:
            self._ant_at = now
            try: self._ant = (gps_setup() or {}).get("antenna")
            except Exception: self._ant = None
        return self._ant
    def _push(self):
        data = json.dumps(self.info())
        for q in list(self.subscribers):
            if q.qsize() < 5: q.put_nowait(data)
    def _lost_log(self):
        self.lost["logged"] = True
        if self.connected: usage("gps_lost", had_s=round(self.lost["had"]), used=self.used, seen=self.seen, snr=self.snr)
    def handle(self, msg):
        """One gpsd report. True when the map should hear about it."""
        cls = msg.get("class")
        if cls == "TPV":
            was = self.fix.get("mode") or 0
            self.fix = {k: msg.get(k) for k in ("mode", "lat", "lon", "speed", "track", "alt", "time", "eph")}
            now, has = time.monotonic(), (self.fix.get("mode") or 0) >= 2
            g = self.gforce.update(self.fix, now)
            if g: self.fix["g"] = g
            if has != (was >= 2):
                if not has:                                           # lost: logged once it lasts LOST_S (a 1-s blip isn't)
                    self.lost = {"at": now, "had": now - self.since_m, "logged": False}; self.since_m = now
                elif self.lost and not self.lost["logged"] and now - self.lost["at"] < self.LOST_S:   # back at once: a blip
                    self.since_m = self.lost["at"] - self.lost["had"]; self.lost = None; self.blips += 1
                else:                                                 # a position again: after how long, how many satellites
                    if self.lost and not self.lost["logged"]: self._lost_log()
                    usage("gps_fix", after_s=round(now - self.since_m), used=self.used, seen=self.seen, snr=self.snr, eph=self.fix.get("eph") and round(self.fix["eph"]))
                    self.since_m = now; self.lost = None
            if not has and self.lost and not self.lost["logged"] and now - self.lost["at"] >= self.LOST_S: self._lost_log()
            if has and self.on_fix and self.fix.get("lat") is not None:
                try: self.on_fix(self.fix)
                except Exception: pass
            if msg.get("device") and msg["device"] not in self.devices: self.devices[msg["device"]] = msg.get("driver", "")
            return True
        if cls == "DEVICES":
            self.devices = {d["path"]: d.get("driver", "") for d in msg.get("devices", []) if d.get("path")}
            self.since_m = time.monotonic(); return True
        if cls == "DEVICE" and msg.get("path"):
            if msg.get("activated") == 0: self.devices.pop(msg["path"], None); self.fix = {"mode": 0}
            else: self.devices[msg["path"]] = msg.get("driver", "") or self.devices.get(msg["path"], "")
            self.since_m = time.monotonic(); return True
        if cls == "SKY":
            sats = msg.get("satellites") or []
            seen = msg.get("nSat", len(sats)) if sats or "nSat" in msg else self.seen
            used = msg.get("uSat", sum(1 for s in sats if s.get("used"))) if sats or "uSat" in msg else self.used
            systems = self.systems
            if sats:
                systems = {}
                for sat in sats:
                    c = systems.setdefault(gnss_of(sat), [0, 0]); c[0] += 1; c[1] += 1 if sat.get("used") else 0
                ss = [x["ss"] for x in sats if x.get("used") and x.get("ss")] or [x["ss"] for x in sats if x.get("ss")]
                self.snr = round(sum(ss) / len(ss)) if ss else None
            changed = (seen, used, systems) != (self.seen, self.used, self.systems)
            self.seen, self.used, self.systems = seen, used, systems
            return changed and (self.fix.get("mode") or 0) < 2       # (with a fix, TPV already updates the map)
        return False
    async def run(self):
        while True:
            try:
                r, w = await asyncio.open_connection("127.0.0.1", GPSD_PORT)
                w.write(b'?WATCH={"enable":true,"json":true}\n'); await w.drain()
                self.connected, self.error = True, ""
                async for line in r:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if self.handle(msg): self._push()
                raise ConnectionError("gpsd closed the connection")
            except Exception as e:
                was = self.connected
                self.fix = {"mode": 0}; self.devices = {}; self.seen = self.used = 0; self.systems = {}
                self.connected, self.error = False, str(e)[:120]
                if was: self.since_m = time.monotonic()
                self._push()
            await asyncio.sleep(3)

gps = GPS()

async def gps_log():
    """Once a minute, how the GPS is doing (no position): fix or not, satellites used / in view, their
    average signal, its own error estimate. Shows in the usage log whether the receiver's spot sees the sky."""
    while True:
        await asyncio.sleep(60)
        f = gps.fix; blips, gps.blips = gps.blips, 0
        ant = (gps_setup() or {}).get("antenna")              # (bin/hu-gps-setup.py: the Adafruit's own antenna or an external one)
        gmax = gps.gforce.take_peak()                          # (the highest g this minute: the g-meter's tuning)
        usage("gps", mode=f.get("mode") or 0, used=gps.used, seen=gps.seen, snr=gps.snr,
              eph=f.get("eph") and round(f["eph"]), speed=f.get("speed") and round(f["speed"]), blips=blips, **({"ant": ant} if ant else {}),
              **({"gmax": gmax} if gmax else {}))

# The Pi's temperature every 5 minutes (bin/hu_temp.py): now, the highest of those 5 minutes (read every 30 s),
# the fan's speed, the car's speed, and the Pi's heat-limit / undervoltage flags when set - so a bundle shows how
# hot it got through each drive, not just when the bundle was made.
import hu_temp
async def temp_log():
    every, step = float(C("TEMP_EVERY", str(hu_temp.EVERY))), float(C("TEMP_SAMPLE", str(hu_temp.SAMPLE)))
    thermal, loop, tl = C("THERMAL_FILE", hu_temp.THERMAL), asyncio.get_running_loop(), hu_temp.TempLog()
    def throttled():
        try: return subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout.strip() or None
        except (OSError, subprocess.SubprocessError): return None
    while True:
        last = time.monotonic()
        while time.monotonic() - last < every - 0.01:
            await asyncio.sleep(min(step, every))
            tl.sample(hu_temp.read_temp(thermal))
        sp = gps.fix.get("speed") if (gps.fix.get("mode") or 0) >= 2 else None
        rec = tl.take(hu_temp.read_temp(thermal), fan=hu_temp.fan_duty(C("FAN_STATUS", "/run/headunit-fan.json")),
                      speed=sp, throttled=await loop.run_in_executor(None, throttled))
        if rec: usage("temp", **rec)

async def gps_stream(request):
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
    await resp.prepare(request)
    q = asyncio.Queue(); gps.subscribers.add(q)
    try:
        await resp.write(f"data: {json.dumps(gps.info())}\n\n".encode())
        while True:
            try:
                data = await asyncio.wait_for(q.get(), timeout=15)
                await resp.write(f"data: {data}\n\n".encode())
            except asyncio.TimeoutError:
                await resp.write(b": keepalive\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        gps.subscribers.discard(q)
    return resp

# ---------------------------------------------------------------- routing (Valhalla)
_actor = None
_actor_mtime = 0
_actor_lock = threading.Lock()
_valhalla = threading.Lock()        # one Valhalla call at a time: its Actor isn't made to be used from two threads at once
def one_at_a_time(fn):
    def run(*a, **k):
        with _valhalla: return fn(*a, **k)
    return run

def get_actor():
    global _actor, _actor_mtime
    if not ROUTING_TAR.exists():
        return None
    mt = (ROUTING_TAR.stat().st_mtime, TRAFFIC.actor_extract())        # (traffic.tar: once it's made - bin/hu_traffic.py)
    with _actor_lock:
        if _actor is None or mt != _actor_mtime:
            from valhalla import Actor, get_config
            cfg = get_config(tile_extract=str(ROUTING_TAR), tile_dir="", verbose=False)
            cfg["service_limits"]["max_exclude_locations"] = 5000          # routes around plate cameras (bin/hu_cameras.py)
            if mt[1]: cfg["mjolnir"]["traffic_extract"] = mt[1]
            _actor = Actor(cfg); _actor_mtime = mt
            log.info("valhalla loaded %s", ROUTING_TAR)
    return _actor

# ---------------------------------------------------------------- traffic (bin/hu_traffic.py)
import hu_traffic
TRAFFIC_KEY = USER_DIR / "traffic-key"           # the TomTom key: its own file (never in settings.json, the API or diagnostics)
def _with_actor(fn):
    a = get_actor()
    if a is None: raise RuntimeError("no routing data")
    with _valhalla: return fn(a)
TRAFFIC = hu_traffic.Engine(DATA_DIR / "traffic", ROUTING_TAR, _with_actor, lambda: bool(settings().get("traffic", True)),
                            TRAFFIC_KEY, log=lambda m: log.info(m), usage=lambda e, **f: usage(e, **f),
                            status_file=Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "headunit-traffic.json", conf=CONF,
                            media_root=MEDIA_ROOT, manifest=MAPS_DIR / "manifest.json")
_traffic_check = {}
def traffic_on():
    return bool(settings().get("traffic", True)) and TRAFFIC.tar is not None and TRAFFIC.actor_extract() is not None
def traffic_label():
    c = TRAFFIC.counts or {}
    return "live" if c.get("live") else "predicted" if c.get("predicted") or c.get("closure") or c.get("incident") else "none"

async def traffic_watch():
    """Every 30 s (after the map is up): bin/hu_traffic.py's cycle - learn, ask online, write traffic.tar."""
    await map_up(float(C("TRAFFIC_START_WAIT", "60")))
    loop = asyncio.get_running_loop()
    last = [0.0]
    def to_traffic(f):                                  # (once a second: track mode's GPS gives ten)
        if time.monotonic() - last[0] < 0.9: return
        last[0] = time.monotonic(); TRAFFIC.fix(f.get("lon"), f.get("lat"), f.get("speed"))
    gps.on_fix = to_traffic
    while True:
        try: await loop.run_in_executor(None, TRAFFIC.cycle)
        except Exception as e: log.warning("traffic: %s", e)
        await asyncio.sleep(TRAFFIC.CYCLE)

async def traffic_api(request):
    """GET: what traffic the routes use now (counts). POST {op: key, key} / {op: forget_key} / {op: forget}."""
    loop = asyncio.get_running_loop()
    if request.method == "POST":
        b = await request.json(); op = b.get("op")
        if op == "key":
            k = str(b.get("key") or "").strip()
            if not (k.isalnum() and 16 <= len(k) <= 64): return web.json_response({"ok": False, "error": "bad_key"})
            hu_safe.write_atomic(TRAFFIC_KEY, k, mode=0o600); usage("setting", k="traffic_key", v="set")
        elif op == "forget_key":
            TRAFFIC_KEY.unlink(missing_ok=True); usage("setting", k="traffic_key", v="removed")
        elif op == "use_check":                     # the map switched to the route its traffic check found
            if _traffic_check.get("last"): TRAFFIC.set_route(*_traffic_check["last"])
        elif op == "forget":
            await loop.run_in_executor(None, TRAFFIC.forget); usage("traffic_forget")
        else:
            return web.json_response({"ok": False, "error": "op"})
    return web.json_response({"ok": True, **await loop.run_in_executor(None, TRAFFIC.status)})

def decode_polyline6(s):
    coords, idx, lat, lon = [], 0, 0, 0
    while idx < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[idx]) - 63; idx += 1
                result |= (b & 0x1F) << shift; shift += 5
                if b < 0x20: break
            d = ~(result >> 1) if result & 1 else (result >> 1)
            if which == 0: lat += d
            else: lon += d
        coords.append([lon / 1e6, lat / 1e6])
    return coords

def route_request(body):
    units = "miles" if settings().get("units") == "imperial" else "kilometers"
    return {"locations": [{"lon": body["from"][0], "lat": body["from"][1], **({"heading": body["heading"], "heading_tolerance": int(body.get("heading_tolerance") or 45)} if body.get("heading") is not None else {})},
                          {"lon": body["to"][0], "lat": body["to"][1]}],
            "costing": body.get("costing", "auto"), "units": units,
            "language": LANGS.get(settings().get("language"), {}).get("valhalla") or "en-US",
            "directions_options": {"units": units},
            # traffic (bin/hu_traffic.py): "now" makes Valhalla use the speeds in traffic.tar - live, else predicted
            **({"date_time": {"type": 0}} if traffic_on() else {}),
            # roads the driver asked to keep off, and the stretch ahead to go around (voice commands: bin/hu_route_avoid.py)
            **({"costing_options": {"auto": hu_route_avoid.costing(roads)}} if (roads := hu_route_avoid.clean(body.get("roads"))) else {}),
            **({"exclude_locations": around} if (around := hu_route_avoid.around_locations(body.get("around"))) else {})}

import hu_route_avoid

def route_payload(trip, shape, units, style, info, cams):
    """What the map needs to drive a route: the line, the turns, time and distance."""
    leg = trip["legs"][0]
    man = [{"instruction": m.get("instruction"), "verbal": m.get("verbal_pre_transition_instruction") or m.get("instruction"),
            "type": m.get("type"), "length": m.get("length"), "time": m.get("time"), "begin": m.get("begin_shape_index"),
            "end": m.get("end_shape_index"), "streets": m.get("street_names") or [], "exit": (m.get("sign") or {}).get("exit_number_elements")}
           for m in leg["maneuvers"]]
    s = trip["summary"]
    return {"shape": shape, "maneuvers": man, "summary": {"length": s["length"], "time": s["time"], "units": units}, "style": style, "styleInfo": info,
            "cameras": cams}

def hills_preset():
    """Less stops and hills (bin/hu_route_style.py HILLS): the saved strength - off, light, balanced (the
    default) or strong. Needs a routing map built with heights (maps/build-routing.py); without, no effect."""
    import hu_route_style
    return hu_route_style.preset(settings().get("hillStops", "balanced"))

LANDCOVER_FILE = MAPS_DIR / "landcover.bin"
_lc = {"obj": None, "mtime": None}
def landcover():
    """The land cover for scenic routes (maps/build-landcover.py -> landcover.bin, sent with the maps), or None.
    Opened again when a new file arrives."""
    import hu_landcover
    try: mt = LANDCOVER_FILE.stat().st_mtime
    except OSError: mt = None
    if mt != _lc["mtime"]:
        if _lc["obj"]: _lc["obj"].close()
        _lc["obj"] = hu_landcover.open_landcover(LANDCOVER_FILE) if mt else None; _lc["mtime"] = mt
    return _lc["obj"]

# the vehicle's scenic weights (bin/hu_route_scenic.py): balanced, or driver (twisty + hilly roads: the Miata)
SCENIC_STYLE = C("SCENIC_STYLE", "driver" if C("VEHICLE_ID", "") == "miata" else "balanced")

def do_route(body):
    actor = get_actor()
    if actor is None:
        return {"error": "no_routing_data", "message": "Routing data isn't installed yet. See README: Maps."}
    req = route_request(body); units = req["units"]
    # route style: fastest, "manual" - fewer stops for a stick shift, even if longer (bin/hu_route_style.py) -
    # or "scenic", the prettier way (bin/hu_route_scenic.py)
    style = body.get("style") or settings().get("routeStyle", "fastest")
    if not (style in ("manual", "scenic") and req["costing"] == "auto"): style = "fastest"
    calls = [0]
    roads = hu_route_avoid.clean(body.get("roads"))
    def route_fn(r):
        calls[0] += 1
        if style == "fastest" and "major" in roads and req["costing"] == "auto":
            t, i = hu_route_avoid.plan_major(actor, r, quick=bool(body.get("quick")) or calls[0] > 1)
        elif style == "manual":
            import hu_route_style                         # (a second try around cameras: the quick way)
            t, i = hu_route_style.plan(actor, r, quick=bool(body.get("quick")) or calls[0] > 1, hills=hills_preset())
        elif style == "scenic":
            import hu_route_scenic
            t, i = hu_route_scenic.plan(actor, r, quick=bool(body.get("quick")) or calls[0] > 1, style=SCENIC_STYLE, lc=landcover())
        else:
            raw = actor.route(json.dumps(r))
            t, i = (json.loads(raw) if isinstance(raw, str) else raw)["trip"], None
        return t, decode_polyline6(t["legs"][0]["shape"]), i
    # privacy (bin/hu_cameras.py): around the known license-plate cameras - Flock's, or all of them
    avoid = body["avoid"] if "avoid" in body else settings().get("avoidCameras", "off")
    def plan(r):
        if avoid in ("flock", "all"): return hu_cameras.avoid(route_fn, r, CAMERAS, avoid)
        return (*route_fn(r), None)
    around_failed = False
    try:
        trip, shape, info, cams = plan(req)
    except Exception:
        if "exclude_locations" not in req: raise
        # no way around the stretch ahead (the only road there): the route as it is, and the map says so
        around_failed = True; trip, shape, info, cams = plan({k: v for k, v in req.items() if k != "exclude_locations"})
    out = route_payload(trip, shape, units, style, info, cams)
    if roads or "exclude_locations" in req:
        out["avoidRoads"] = {"roads": roads, "around": len(req.get("exclude_locations") or []), "around_failed": around_failed,
                             **({"major": info.get("major")} if isinstance(info, dict) and "major" in info else {})}
    out["traffic"] = traffic_label() if "date_time" in req else None
    if body.get("drive", True): TRAFFIC.set_route(shape, trip["summary"]["time"])     # (live speeds asked for along it)
    else: _traffic_check["last"] = (shape, trip["summary"]["time"])           # (the map's traffic check: used if it switches)
    return out

def do_route_options(body):
    """Every route choice for the map to show side by side before Go: the fastest, Valhalla's other
    routes, Less stops (bin/hu_route_style.py) and - with plate-camera data - the one around the cameras
    (bin/hu_cameras.py). Each with its time, distance, stops, turns and cameras passed; routes that turn
    out the same are shown once with both names. "pick": the one the saved settings would choose."""
    import hu_route_style as S
    actor = get_actor()
    if actor is None:
        return {"error": "no_routing_data", "message": "Routing data isn't installed yet. See README: Maps."}
    req = route_request(body); units = req["units"]
    which = settings().get("avoidCamerasWhich", "flock") if settings().get("avoidCamerasWhich") in ("flock", "all") else "flock"
    have_cams = CAMERAS.status()["count"] > 0
    locs = req["locations"]; ends = [(locs[0]["lon"], locs[0]["lat"]), (locs[-1]["lon"], locs[-1]["lat"])]
    hills = hills_preset()
    cands = S.candidates(actor, req, hills=hills)
    opts = []                                            # (key, trip, counts, style, avoid)
    opts.append(("fastest", cands[0][0], cands[0][1], "fastest", "off"))
    m = S.best_manual(cands, hills); opts.append(("manual", m[0], m[1], "manual", "off"))
    for t, c, src in cands[1:]:
        if src == "alt": opts.append(("alt", t, c, "fastest", "off"))
    want_style = settings().get("routeStyle", "fastest"); scenic_info = None
    if want_style == "scenic" and req["costing"] == "auto":     # (worked out only when it's the saved style: it asks more)
        import hu_route_scenic
        try:
            t, scenic_info = hu_route_scenic.plan(actor, req, style=SCENIC_STYLE, lc=landcover())
            opts.insert(1, ("scenic", t, S.measure(actor, t), "scenic", "off"))
        except Exception as e:
            log.warning("route options: scenic: %s", e)
    if have_cams and req["costing"] == "auto":
        def fastest_fn(r):
            raw = actor.route(json.dumps(r)); t = (json.loads(raw) if isinstance(raw, str) else raw)["trip"]
            return t, decode_polyline6(t["legs"][0]["shape"]), None
        try:
            t, _, _, ci = hu_cameras.avoid(fastest_fn, req, CAMERAS, which)
            if ci.get("avoided"): opts.append(("cams", t, S.measure(actor, t), "fastest", which))
        except Exception as e:
            log.warning("route options: around the cameras: %s", e)
    out, seen = [], {}
    fastest_time = cands[0][0]["summary"]["time"]
    for key, t, c, style, avoid in opts:
        k = (round(t["summary"]["length"], 2), round(t["summary"]["time"]))
        if k in seen:
            o = out[seen[k]]
            if key not in o["labels"]: o["labels"].append(key)
            if avoid != "off": o["avoid"] = avoid
            if style in ("manual", "scenic"): o["style"] = style
            if style == "scenic": o["styleInfo"] = scenic_info
            continue
        if key == "alt" and sum(1 for o in out if "alt" in o["labels"]) >= 2: continue
        shape = decode_polyline6(t["legs"][0]["shape"])
        passed = len(sum(CAMERAS.on_route(shape, which, ends), [])) if have_cams else None
        seen[k] = len(out)
        out.append({**route_payload(t, shape, units, style, scenic_info if key == "scenic" else S.info_of(c), None), "labels": [key], "avoid": avoid,
                    "stops": S.stops(c), "turns": c["left"] + c["right"] + c["uturn"], "camsPassed": passed,
                    "extra": round(t["summary"]["time"] - fastest_time)})
    want_cams = settings().get("avoidCameras", "off") != "off"
    pick = next((i for i, o in enumerate(out) if want_cams and "cams" in o["labels"]), None)
    if pick is None: pick = next((i for i, o in enumerate(out) if want_style in ("manual", "scenic") and want_style in o["labels"]), 0)
    return {"options": out, "pick": pick, "cameras": {"which": which, "known": have_cams}}

# ---------------------------------------------------------------- diagnostics bundles (bin/hu-diag.sh --bundle)
DIAG_DIR = Path(C("DIAG_DIR", "/var/lib/headunit/diag"))
DIAG_CMD = C("DIAG_CMD", "sudo -n /opt/headunit/bin/hu-diag.sh --bundle")
_diag = {"busy": False, "last": None, "error": ""}
def diag_list():
    fs = sorted(DIAG_DIR.glob("headunit-diag-*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True) if DIAG_DIR.exists() else []
    return [{"name": f.name, "size": f.stat().st_size, "t": int(f.stat().st_mtime)} for f in fs]

def diag_collect(why):
    """One bundle at a time, at low priority; returns its file name (or None)."""
    if _diag["busy"]: return None
    _diag["busy"] = True; _diag["error"] = ""
    try:
        r = subprocess.run(DIAG_CMD.split() + [why], capture_output=True, text=True, timeout=600)
        path = (r.stdout.strip().splitlines() or [""])[-1]
        if r.returncode != 0 or not path.endswith(".tar.gz"):
            _diag["error"] = (r.stderr or r.stdout).strip()[-300:] or f"exit {r.returncode}"; return None
        _diag["last"] = Path(path).name; usage("diag_collected", why=why); upload_wake()
        log.info("diagnostics: %s (%s)", path, why); return _diag["last"]
    except Exception as e:
        _diag["error"] = str(e)[:300]; return None
    finally:
        _diag["busy"] = False

async def diag_api(request):
    """GET: the bundles on the head unit; POST {op: collect}: make one now (Settings > Developer);
    GET /api/diag/<name>: download one (from the head unit's own screen apps; the bridge only listens
    on the head unit itself, so over Wi-Fi tools/get-diag.sh fetches them with SSH)."""
    name = request.match_info.get("name")
    if name:
        f = DIAG_DIR / name
        if not re.fullmatch(r"headunit-diag-[\w.-]+\.tar\.gz", name) or not f.is_file(): raise web.HTTPNotFound()
        return web.FileResponse(f, headers={"Content-Disposition": f'attachment; filename="{name}"'})
    if request.method == "POST":
        body = await request.json()
        if body.get("op") != "collect": raise web.HTTPBadRequest(text="unknown op")
        if _diag["busy"]: return web.json_response({"ok": False, "busy": True})
        name = await asyncio.get_running_loop().run_in_executor(None, diag_collect, "settings")
        return web.json_response({"ok": bool(name), "name": name, "error": _diag["error"], "bundles": diag_list()})
    return web.json_response({"busy": _diag["busy"], "last": _diag["last"], "error": _diag["error"], "bundles": diag_list(),
                              "upload": await asyncio.get_running_loop().run_in_executor(None, UPLOADER.summary)})

# diagnostics to the developer's private GitHub repo, encrypted for the Mac (bin/hu_diag_upload.py)
import hu_diag_upload
UPLOADER = hu_diag_upload.Uploader(Path(C("DIAG_UPLOAD_DIR", "/var/lib/headunit/diag-upload")), DIAG_DIR, C("VEHICLE_ID", ""),
                                   allow_local=C("DIAG_UPLOAD_LOCAL", "0") == "1")
# The upload queue: diagnostics bundles and track sessions not sent yet wait on the head unit (through
# key-offs) and go up by themselves once it's on Wi-Fi - checked every CHECK_EVERY s, and right away after
# a new bundle / track session or Upload now. On a phone's hotspot only with Settings > Developer > Upload
# on the phone's hotspot (uploadHotspot), or Upload now. A failed upload waits RETRY_AFTER s (not Upload now).
_up = {"busy": False, "item": None, "waiting": 0, "retry_at": 0.0, "force": False, "wake": None, "loop": None, "link": {}, "error": ""}

def upload_wake(force=False):
    """Look at the queue now (force: Upload now - any connection, no waiting after an error)."""
    if force: _up["force"] = True
    ev, lp = _up["wake"], _up.get("loop")
    if ev and lp: lp.call_soon_threadsafe(ev.set)       # (from worker threads too: a new bundle, a track session)

def uploaders():
    return [(UPLOADER, "diag")] + ([(TRACK_UPLOADER, "track")] if settings().get("trackUpload") is not False else [])

def upload_waiting():
    n = sum(len(up.pending()) for up, _ in uploaders() if up.config())
    _up["waiting"] = n; return n

def upload_round(force=False):
    """One pass of the queue (in a worker thread). -> why it stopped: "", "empty", "not set up", "offline", "hotspot", "retry", "error"."""
    if not UPLOADER.config(): _up["waiting"] = 0; return "not set up"
    if not upload_waiting(): return "empty"
    if not force and time.time() < _up["retry_at"]: return "retry"
    link = hu_diag_upload.link(); _up["link"] = link
    if not link["up"]: return "offline"
    if link["hotspot"] and not force and not settings().get("uploadHotspot"): return "hotspot"
    _up["busy"] = True; _up["error"] = ""
    try:
        for up, what in uploaders():
            while True:
                r = up.upload(metered=link["hotspot"], log=log.info, on_item=lambda n: _up.__setitem__("item", n))
                if r.get("uploaded") or r.get("error"):
                    usage("diag_upload", what=what, n=r.get("uploaded"), pending=r.get("pending"), err=(r.get("error") or None) and r["error"][:80],
                          hotspot=link["hotspot"], forced=force or None)
                if r.get("error"):
                    _up["error"] = r["error"]; _up["retry_at"] = time.time() + float(C("DIAG_UPLOAD_RETRY", str(hu_diag_upload.RETRY_AFTER)))
                    return "error"
                if not r.get("uploaded") or not r.get("pending"): break
        _up["retry_at"] = 0.0; return ""
    finally:
        _up["busy"] = False; _up["item"] = None; upload_waiting()

async def diag_upload_watch():
    """The queue, once the map is on screen (so uploads never slow the start-up)."""
    _up["wake"], _up["loop"] = asyncio.Event(), asyncio.get_running_loop()
    await map_up(float(C("DIAG_UPLOAD_START_WAIT", "120")))
    loop = asyncio.get_running_loop()
    while True:
        _up["wake"].clear(); force, _up["force"] = _up["force"], False
        try:
            await loop.run_in_executor(None, upload_round, force)
        except Exception as e:
            _up["busy"] = False; log.warning("diagnostics upload: %s", e)
        try: await asyncio.wait_for(_up["wake"].wait(), timeout=float(C("DIAG_UPLOAD_EVERY", str(hu_diag_upload.CHECK_EVERY))))
        except asyncio.TimeoutError: pass

UPLOAD_NAME_RE = re.compile(r"^(headunit-diag|track)-[A-Za-z0-9._-]+\.tar\.gz$")
async def uploads_api(request):
    """Settings > Developer > Uploads. GET: the queue and the connection. POST {op: now} (Upload now),
    {op: skip|queue, kind: diag|track, name} (take one off the queue / put it back; the file stays)."""
    loop = asyncio.get_running_loop()
    if request.method == "POST":
        b = await request.json(); op = b.get("op")
        if op == "now":
            upload_wake(force=True); usage("upload_now", waiting=_up["waiting"]); return web.json_response({"ok": True})
        if op in ("skip", "queue"):
            name = str(b.get("name") or "")
            up = TRACK_UPLOADER if b.get("kind") == "track" else UPLOADER
            if not UPLOAD_NAME_RE.match(name): return web.json_response({"ok": False, "error": "name"}, status=400)
            try: await loop.run_in_executor(None, up.skip, name, op == "skip")
            except ValueError as e: return web.json_response({"ok": False, "error": str(e)}, status=400)
            usage("upload_" + op, what=up.kind); await loop.run_in_executor(None, upload_waiting)
            if op == "queue": upload_wake()
            return web.json_response({"ok": True})
        return web.json_response({"ok": False, "error": "op"}, status=400)
    def look():
        on = bool(UPLOADER.config())
        items = sorted(UPLOADER.items() + (TRACK_UPLOADER.items() if on else []), key=lambda i: -i["at"])[:20] if on else []
        st = UPLOADER.status()
        return {"on": on, "link": hu_diag_upload.link(), "hotspotOk": bool(settings().get("uploadHotspot")),
                "trackOk": settings().get("trackUpload") is not False, "busy": _up["busy"], "item": _up["item"],
                "waiting": upload_waiting() if on else 0, "error": _up["error"] or st.get("error", ""),
                "retryIn": max(0, int(_up["retry_at"] - time.time())) if _up["error"] else 0,
                "last": max(st.get("last") or 0, TRACK_UPLOADER.status().get("last") or 0) or None, "items": items}
    return web.json_response(await loop.run_in_executor(None, look))

# ---------------------------------------------------------------- track mode (bin/hu_track.py, apps/nav/track.js)
import hu_track
TRACKS = hu_track.Tracks(MAPS_DIR, DATA_DIR, C("VEHICLE_ID", ""))
TRACK_UPLOADER = hu_diag_upload.Uploader(Path(C("DIAG_UPLOAD_DIR", "/var/lib/headunit/diag-upload")), TRACKS.export_dir, C("VEHICLE_ID", ""),
                                         allow_local=C("DIAG_UPLOAD_LOCAL", "0") == "1", kind="track")
TRACKS.waiting = lambda: {p.name for p in TRACK_UPLOADER.pending()} if TRACK_UPLOADER.config() else set()
GPS_RATE_CMD = C("GPS_RATE_CMD", "sudo -n /opt/headunit/bin/hu-gps-setup.py --rate")
TRACK = {"on": False, "session": None, "since": 0, "emergency": False}

def track_emergency(call):
    """Is this call from one of Settings > Driving > Track mode > Emergency contacts? (by the caller's name as the
    phone's contacts give it - bin/hu_contacts.py caller; the numbers themselves are never saved)."""
    names = {str(n).strip().lower() for n in (settings().get("trackEmergency") or []) if n}
    who = {x.strip().lower() for x in str((call or {}).get("name") or "").split(" / ") if x.strip()}
    return bool(names & who)

def track_levels(levels):
    """The mixer while track mode is on: calls (ringing and talking) silent, unless it's an emergency contact."""
    return {**levels, "calls": 0} if TRACK["on"] and not TRACK["emergency"] else levels

def gps_rate(hz):
    try:
        r = subprocess.run(GPS_RATE_CMD.split() + [str(hz)], capture_output=True, text=True, timeout=30)
        log.info("gps rate %s: %s", hz, (r.stdout or r.stderr).strip()[-200:]); return r.returncode == 0
    except Exception as e:
        log.warning("gps rate: %s", e); return False

async def track_set(on, why="button"):
    """Track mode on / off: the GPS's fastest rate, calls and phone alerts quiet (emergency contacts excepted)."""
    if bool(on) == TRACK["on"]: return
    TRACK.update(on=bool(on), since=time.time(), emergency=False)
    loop = asyncio.get_running_loop()
    if AUDIO_ROUTE:
        try: await loop.run_in_executor(None, router.volumes, track_levels(mixer_levels()))
        except Exception as e: log.warning("track: calls level: %s", e)
    ok = await loop.run_in_executor(None, gps_rate, 10 if on else 1)
    usage("track_mode", on=bool(on), why=why, rate_ok=ok)

async def track_watch():
    """While track mode is on: a call from an emergency contact rings through (calls back up), then quiet again."""
    while True:
        await asyncio.sleep(1)
        if not TRACK["on"] or phone is None: continue
        try: call = phone.status().get("call") or {}
        except Exception: continue
        em = bool(call.get("state")) and track_emergency(call)
        if em != TRACK["emergency"]:
            TRACK["emergency"] = em
            if AUDIO_ROUTE: await asyncio.get_running_loop().run_in_executor(None, router.volumes, track_levels(mixer_levels()))
            if em: usage("track_emergency_call")

async def track_api(request):
    """GET /api/track: {on, session, near (with ?lon&lat), apps}. GET /api/track/place/<id>.
    POST /api/track {op: mode (on), start (place, name, mode), samples (session, samples), end (session, summary),
    place (id, ...: line, finish, splits, best, bestLap)}."""
    loop = asyncio.get_running_loop(); what = request.match_info.get("what", "")
    if request.method == "GET":
        if what.startswith("place/"):
            return web.json_response(await loop.run_in_executor(None, TRACKS.place, what[6:]))
        out = {"available": C("TRACK_MODE", "0") == "1", "on": TRACK["on"], "session": TRACK["session"], "apps": {k: {"name": v[0], "file": v[1], "confirmed": v[2]} for k, v in hu_track.APPS.items()},
               "tracks": len(await loop.run_in_executor(None, TRACKS.db))}
        q = request.query
        if q.get("stages"): out["stages"] = await loop.run_in_executor(None, TRACKS.stages)
        if q.get("tsd"): out["tsd"] = await loop.run_in_executor(None, TRACKS.tsd_routes, [str(d / "tsd") for d in tsd_usb_dirs()])
        if q.get("lon") and q.get("lat"):
            try: out["near"] = await loop.run_in_executor(None, TRACKS.near, float(q["lon"]), float(q["lat"]))
            except ValueError: out["near"] = None
        return web.json_response(out)
    b = await request.json(); op = b.get("op")
    try:
        if op == "mode":
            await track_set(bool(b.get("on")), b.get("why") or "button")
            if not b.get("on") and TRACK["session"]: TRACK["session"] = None
            return web.json_response({"ok": True, "on": TRACK["on"]})
        if op == "start":
            pid = str(b.get("place") or "")
            if not hu_track.ID_RE.match(pid): return web.json_response({"ok": False, "error": "place"}, status=400)
            mode = b.get("mode") if b.get("mode") in hu_track.MODES else "circuit"
            sid = await loop.run_in_executor(None, TRACKS.new_session, pid, str(b.get("name") or "")[:80], mode)
            TRACK["session"] = sid; usage("track_session", op="start", mode=b.get("mode"), kind=b.get("kind"))      # (no place or position)
            return web.json_response({"ok": True, "session": sid})
        if op == "samples":
            n = await loop.run_in_executor(None, TRACKS.append, b.get("session"), b.get("samples"))
            return web.json_response({"ok": True, "n": n})
        if op == "end":
            path = await loop.run_in_executor(None, TRACKS.finish, b.get("session"), b.get("summary") or {}, settings().get("trackApp") or "other")
            if TRACK["session"] == b.get("session"): TRACK["session"] = None
            upload_wake()                                  # (on Wi-Fi: up right away; otherwise it waits in the queue)
            laps = (b.get("summary") or {}).get("laps") or []
            usage("track_session", op="end", laps=len(laps), best=min((l["time"] for l in laps if l.get("time")), default=None))
            return web.json_response({"ok": True, "export": path.name})
        if op == "place":
            pid = str(b.get("id") or "")
            data = {k: b[k] for k in ("name", "kind", "mode", "start", "finish", "splits", "user", "best", "bestLap", "clear_best", "lastTime", "runs") if k in b}
            p = await loop.run_in_executor(None, TRACKS.save_place, pid, data)
            return web.json_response({"ok": True, "place": {k: v for k, v in p.items() if k not in ("bestLap", "line")}})
        if op in ("stage_new", "recce_done", "stage_note", "stage_delete", "stage_rename", "voice_set", "clip_start", "clip_stop", "clip_play", "clip_delete"):
            return web.json_response(await stage_op(op, b))
    except (ValueError, OSError) as e:
        return web.json_response({"ok": False, "error": str(e)[:160]}, status=400)
    return web.json_response({"ok": False, "error": "op"}, status=400)

# ---------------------------------------------------------------- stage rally: stages, pace notes, your voice notes
import hu_pacenotes
CLIPS = hu_track.ClipRecorder(record_cmd=C("CLIP_RECORD_CMD", "").split() or None)
_clip = {"stage": None, "cid": None}

def tsd_usb_dirs():
    """USB sticks with a tsd/ folder (TSD route files from the Mac)."""
    try: return [d for d in MEDIA_ROOT.iterdir() if (d / "tsd").is_dir()]
    except OSError: return []

def _stage(pid):
    st = TRACKS.places().get(str(pid))
    if not st or st.get("kind") != "stage": raise ValueError("no such stage")
    return st

async def stage_op(op, b):
    """Stage rally's changes (POST /api/track): a stage from the map or a recce, a note's grade, your voice notes."""
    loop = asyncio.get_running_loop(); pid = str(b.get("id") or "")
    def line_of(x):
        l = [[float(p[0]), float(p[1])] for p in (x or []) if isinstance(p, (list, tuple)) and len(p) >= 2][:20000]
        if len(l) < 2: raise ValueError("no line")
        return l
    if op == "stage_new":                                   # from the map: the road between the tapped start and finish
        line = line_of(b.get("line"))
        notes = await loop.run_in_executor(None, hu_pacenotes.notes, line)
        pid = await loop.run_in_executor(None, TRACKS.new_stage, str(b.get("name") or "")[:60], line, notes, "map")
        usage("stage", op="new", how="map", notes=len(notes), km=round(hu_pacenotes.length_m(line) / 1000, 1))
        return {"ok": True, "id": pid, "place": TRACKS.place(pid)}
    if op == "recce_done":                                  # the recce's own line: better notes; voice notes stay where they were said
        line = line_of(b.get("line"))
        notes = await loop.run_in_executor(None, lambda: hu_pacenotes.notes(line, smooth_m=15))
        if pid and pid in TRACKS.places():
            st = _stage(pid)
            voice = [{**v, "at": hu_pacenotes.along(line, [v["lon"], v["lat"]])} if v.get("lon") is not None else v for v in st.get("voice") or []]
            await loop.run_in_executor(None, TRACKS.save_place, pid, {"line": [[round(p[0], 6), round(p[1], 6)] for p in line], "notes": notes, "voice": voice,
                                                                     "length_m": round(hu_pacenotes.length_m(line))})
            with TRACKS.lock:
                pl = TRACKS.places(); pl[pid]["from"] = "recce"; TRACKS._save_places(pl)
        else:
            pid = await loop.run_in_executor(None, TRACKS.new_stage, str(b.get("name") or "")[:60], line, notes, "recce")
            if b.get("voice"):                              # (voice notes said during a recce of a new stage: their files move to it)
                voice = []
                for v in b["voice"]:
                    if not isinstance(v, dict) or v.get("lon") is None: continue
                    try: src, dst = TRACKS.clip_path("new", v.get("cid")), TRACKS.clip_path(pid, v.get("cid"))
                    except ValueError: continue
                    if not src.is_file(): continue
                    dst.parent.mkdir(parents=True, exist_ok=True); os.replace(src, dst)
                    voice.append({"cid": v["cid"], "ms": int(v.get("ms") or 0), "replace": False, "lon": float(v["lon"]), "lat": float(v["lat"]),
                                  "at": hu_pacenotes.along(line, [float(v["lon"]), float(v["lat"])])})
                await loop.run_in_executor(None, TRACKS.save_place, pid, {"voice": voice})
        usage("stage", op="recce", notes=len(notes))
        return {"ok": True, "id": pid, "place": TRACKS.place(pid)}
    st = _stage(pid) if op not in ("clip_start", "clip_stop") else None
    if op == "stage_delete":
        await loop.run_in_executor(None, TRACKS.delete_stage, pid); usage("stage", op="delete"); return {"ok": True}
    if op == "stage_rename":
        await loop.run_in_executor(None, TRACKS.save_place, pid, {"name": str(b.get("name") or "")[:60] or st.get("name")}); return {"ok": True}
    if op == "stage_note":                                  # the notes list: a grade up / down, or a note taken out
        notes = list(st.get("notes") or []); i = int(b.get("i", -1))
        if not 0 <= i < len(notes): raise ValueError("no such note")
        if b.get("delete"): notes.pop(i)
        else: notes[i] = hu_pacenotes.regrade(notes[i], b.get("grade", notes[i].get("grade", 3)))
        await loop.run_in_executor(None, TRACKS.save_place, pid, {"notes": notes}); return {"ok": True, "notes": notes}
    if op == "voice_set":                                   # a voice note adds to the auto note there, or replaces it
        voice = [{**v, "replace": bool(b.get("replace"))} if v.get("cid") == b.get("cid") else v for v in st.get("voice") or []]
        await loop.run_in_executor(None, TRACKS.save_place, pid, {"voice": voice}); return {"ok": True, "voice": voice}
    if op == "clip_start":                                  # hold the button on a recce: record from the microphone
        try: mic = await loop.run_in_executor(None, listen_mic)
        except Exception: mic = ""
        if mic is None: return {"ok": False, "error": "no_mic"}
        cid = f"c{int(time.time() * 1000) % 10 ** 12}"
        try: await loop.run_in_executor(None, CLIPS.start, TRACKS.clip_path(pid or "new", cid), mic or None)
        except FileNotFoundError: return {"ok": False, "error": "mic"}
        _clip.update(stage=pid or "new", cid=cid); return {"ok": True, "cid": cid}
    if op == "clip_stop":                                   # let go: kept (where it was said) if it's long enough
        got = await loop.run_in_executor(None, CLIPS.stop, True)
        cid, where = _clip["cid"], _clip["stage"]; _clip.update(stage=None, cid=None)
        if not got or not cid: return {"ok": False, "error": "short"}
        note = {"cid": cid, "ms": got["ms"], "at": float(b.get("at") or 0), "replace": False,
                **({"lon": round(float(b["lon"]), 7), "lat": round(float(b["lat"]), 7)} if b.get("lon") is not None else {})}
        if where != "new":
            st = _stage(where); await loop.run_in_executor(None, TRACKS.save_place, where, {"voice": (st.get("voice") or []) + [note]})
        usage("stage", op="voice_note", ms=got["ms"])        # (not what was said: the recording stays on the head unit)
        return {"ok": True, "note": note, "stage": where}
    if op == "clip_play":
        f = TRACKS.clip_path(pid, b.get("cid"))
        if not f.is_file(): raise ValueError("no such clip")
        data = await loop.run_in_executor(None, f.read_bytes)
        p = await asyncio.create_subprocess_exec(*voices.play_cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        asyncio.create_task(p.communicate(data)); return {"ok": True}
    if op == "clip_delete":
        TRACKS.clip_path(pid, b.get("cid")).unlink(missing_ok=True)
        voice = [v for v in st.get("voice") or [] if v.get("cid") != b.get("cid")]
        await loop.run_in_executor(None, TRACKS.save_place, pid, {"voice": voice}); return {"ok": True, "voice": voice}
    raise ValueError("op")

async def diag_watch():
    """By itself, once per start: a bundle when the map wasn't on screen 3 minutes after the bridge
    started (a slow or failed start is caught with its logs while they're fresh)."""
    await asyncio.sleep(float(C("DIAG_SLOW_START", "180")))
    if C("DIAG_AUTO", "1") == "1" and settings().get("startOnMap", True) and "map" not in hu_boot.marks():
        await asyncio.get_running_loop().run_in_executor(None, diag_collect, "slow-start")

# ---------------------------------------------------------------- start-up timeline (bin/hu_boot.py)
import hu_boot
BOOT_LOG = USER_DIR / "boot-times.json"
PRELOAD_STATUS = Path(C("PRELOAD_STATUS", "/run/headunit-preload.json"))
UPDATE_APPLIED = Path(C("UPDATE_APPLIED", "/run/headunit-update-applied.json"))   # (bin/hu-update.py apply)
async def map_up(limit):
    """Wait until the map is on screen this start (or `limit` seconds): background jobs that read a lot
    from the SD card or keep a CPU core busy start after it, so they don't slow the start down."""
    end = time.monotonic() + limit
    while time.monotonic() < end and "map" not in hu_boot.marks():
        await asyncio.sleep(1)
async def boot_api(request):
    """GET: this start's timeline and the last ones. POST {mark: "map"}: the map is on screen (the nav
    page, once its first picture is drawn) - this start is complete and goes into the history."""
    loop = asyncio.get_running_loop()
    if request.method == "POST":
        name = (await request.json()).get("mark")
        if name not in ("page", "drawn", "map"): raise web.HTTPBadRequest(text="unknown mark")
        first = name not in hu_boot.marks()                 # page: the map screen's code runs; drawn: first picture;
        hu_boot.mark(name)                                  # map: everything loaded
        if first and name == "map":
            s = await loop.run_in_executor(None, hu_boot.summary)
            pre = read_json(PRELOAD_STATUS, {})             # what the read-ahead did this start (bin/hu-preload.py)
            if pre.get("mode"): s["preload"] = pre["mode"]; s["preload_mb"] = pre.get("mb"); s["preload_s"] = pre.get("s")
            upd = read_json(UPDATE_APPLIED, {})             # a software update was installed first, before the screen
            if upd.get("version"): s["update"] = upd["version"]; s["update_s"] = upd.get("s")
            hist = [h for h in read_json(BOOT_LOG, []) if h.get("boot") != hu_boot.boot_id()][-19:]
            hist.append({"boot": hu_boot.boot_id(), "t": int(time.time()), "version": VERSION, **s})
            try: write_json(BOOT_LOG, hist)
            except OSError: pass
            usage("boot", **{k: v for k, v in s.items()})
        return web.json_response({"ok": True})
    now = await loop.run_in_executor(None, hu_boot.summary)
    return web.json_response({"now": now, "history": read_json(BOOT_LOG, []), "preload": read_json(PRELOAD_STATUS, {}),
                              "update": read_json(UPDATE_APPLIED, {})})

# ---------------------------------------------------------------- routing: fast first route
ROUTING_STATUS = ROUTING_TAR.parent / "index-status.json"
_routing_prep = {"mtime": None, "busy": False}
def routing_prepare():
    """In the background, after start-up and whenever new routing data arrives: (1) give a tar from an
    older map build an index.bin (bin/hu_valhalla_tar.py; without it Valhalla reads every tile header on
    the SD card before its first route), at low priority so the screens stay smooth; (2) load the router
    and work out a short route near where the car is, so the tiles around it are already in memory when
    you pick a destination."""
    if not ROUTING_TAR.exists() or _routing_prep["busy"]: return
    mt = ROUTING_TAR.stat().st_mtime
    if _routing_prep["mtime"] == mt: return
    _routing_prep["busy"] = True
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent)); import hu_valhalla_tar
        if not hu_valhalla_tar.has_index(ROUTING_TAR):
            log.info("routing: adding index.bin to %s (one time)", ROUTING_TAR)
            t = time.time()
            r = subprocess.run(["nice", "-n", "15", "ionice", "-c", "3", sys.executable, str(Path(__file__).resolve().parent / "hu_valhalla_tar.py"),
                                str(ROUTING_TAR)], env={**os.environ, "HU_INDEX_STATUS": str(ROUTING_STATUS)}, capture_output=True, text=True)
            log.info("routing index: %s (%.0f s)", (r.stdout or r.stderr).strip()[-200:], time.time() - t)
            usage("routing_index", ok=r.returncode == 0, s=int(time.time() - t))
        t = time.time(); actor = get_actor()
        if actor is None: return
        lat, lon, _ = sun_position()                        # GPS / last position / Home / time zone
        try:
            with _valhalla: actor.route(json.dumps({"locations": [{"lat": lat, "lon": lon}, {"lat": lat + 0.03, "lon": lon + 0.03}], "costing": "auto"}))
        except Exception:
            pass                                            # nothing routable there: the router is loaded anyway
        log.info("routing ready in %.1f s", time.time() - t); usage("routing_warm", ms=int((time.time() - t) * 1000))
        _routing_prep["mtime"] = ROUTING_TAR.stat().st_mtime if ROUTING_TAR.exists() else None
    except Exception as e:
        log.warning("routing prepare: %s", e)
    finally:
        _routing_prep["busy"] = False

async def routing_watch():
    loop = asyncio.get_running_loop()
    d = C("ROUTING_WARM_DELAY", "")                 # the screens first: the SD card and CPU are theirs until the map is up
    if d: await asyncio.sleep(float(d))
    else: await map_up(120); await asyncio.sleep(5)
    while True:
        await loop.run_in_executor(None, routing_prepare)
        await asyncio.sleep(60)

# the search's side index of places per square (bin/hu_search.py): made once per search data, in the
# background at low priority, after the map is up; searches use it as soon as it's there
SEARCH_GEO = USER_DIR / "search-geo.sqlite"
_search_geo = {"busy": False, "error": "", "s": None}
async def search_geo_watch():
    import hu_search
    d = C("SEARCH_GEO_DELAY", "")
    if d: await asyncio.sleep(float(d))
    else: await map_up(120); await asyncio.sleep(30)
    while True:
        if SEARCH_DB.exists() and not _search_geo["busy"]:
            g = hu_search.geo_ready(SEARCH_GEO, SEARCH_DB)
            if g is not None: g.close()
            else:
                _search_geo["busy"] = True; t0 = time.time()
                try:
                    p = await asyncio.create_subprocess_exec("nice", "-n", "15", sys.executable, str(Path(__file__).resolve().parent / "hu_search.py"),
                                                             "build-geo", str(SEARCH_DB), str(SEARCH_GEO),
                                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                    out = (await p.communicate())[0].decode(errors="replace").strip()
                    _search_geo.update(error="" if p.returncode == 0 else out[-200:], s=round(time.time() - t0))
                    log.info("search side index: %s", out[-200:])
                    usage("search_geo", ok=p.returncode == 0, s=round(time.time() - t0))
                finally:
                    _search_geo["busy"] = False
        await asyncio.sleep(600)

async def route(request):
    body = await request.json()
    t0 = time.time()
    try:
        out = await asyncio.get_running_loop().run_in_executor(None, one_at_a_time(do_route), body)
    except Exception as e:
        out = {"error": "route_failed", "message": str(e)[:300]}
    usage("route", ms=int((time.time() - t0) * 1000), ok="error" not in out, style=out.get("style"), roads=(out.get("avoidRoads") or {}).get("roads") or None,
          around=(out.get("avoidRoads") or {}).get("around") or None, around_failed=(out.get("avoidRoads") or {}).get("around_failed") or None,
          stops=(out.get("styleInfo") or {}).get("stops"), cams=(out.get("cameras") or {}).get("passed"),
          avoided=(out.get("cameras") or {}).get("avoided"), traffic=out.get("traffic"))
    return web.json_response(out)

def do_match(body):
    """Which road the car is on from its last fixes (bin/hu_match.py), before a reroute."""
    actor = get_actor()
    if actor is None: return {"ok": False, "why": "no_routing_data"}
    import hu_match
    return hu_match.match(actor, body.get("trail"))

async def match(request):
    body = await request.json(); t0 = time.time()
    try: out = await asyncio.get_running_loop().run_in_executor(None, one_at_a_time(do_match), body)
    except Exception as e: out = {"ok": False, "why": "error", "message": str(e)[:200]}
    if body.get("for") != "limit":                 # (focus mode's speed-limit look every few seconds isn't logged)
        usage("match", ms=int((time.time() - t0) * 1000), ok=bool(out.get("ok")), why=out.get("why"), off_m=out.get("off_m"), road_m=out.get("road_m"),
              **({"msg": out["message"][:120]} if out.get("why") == "error" else {}))   # (no positions)
    return web.json_response(out)

async def route_options(request):
    body = await request.json()
    t0 = time.time()
    try:
        out = await asyncio.get_running_loop().run_in_executor(None, one_at_a_time(do_route_options), body)
    except Exception as e:
        out = {"error": "route_failed", "message": str(e)[:300]}
    usage("route_options", ms=int((time.time() - t0) * 1000), ok="error" not in out, n=len(out.get("options", [])))
    return web.json_response(out)

# ---------------------------------------------------------------- offline search
class ZipCentres:
    """ZIP code centres for search data built before the builder stored them (areas table): worked out
    once in the background from the street addresses and kept next to the user settings."""
    def __init__(self): self.zips, self.stamp, self.busy = {}, None, False
    def get(self):
        try: st = SEARCH_DB.stat().st_mtime
        except OSError: return {}
        if self.stamp != st and not self.busy:
            self.busy = True; threading.Thread(target=self._load, args=(st,), daemon=True).start()
        return self.zips
    def _load(self, st):
        f = USER_DIR / "search-zips.json"
        try:
            c = read_json(f, {})
            if c.get("stamp") == st: self.zips = c.get("zips", {}); return
            con = sqlite3.connect(f"file:{SEARCH_DB}?mode=ro", uri=True)
            try:
                if con.execute("SELECT 1 FROM sqlite_master WHERE name='areas'").fetchone() or \
                   not con.execute("SELECT 1 FROM sqlite_master WHERE name='addr'").fetchone():
                    self.zips = {}
                else:
                    t = time.time()
                    acc = {}                         # streamed (no big sort in /tmp, even for the whole US)
                    for z, x, y in con.execute("SELECT zip, lon, lat FROM addr WHERE zip != ''"):
                        a = acc.get(z)
                        if a: a[0] += x; a[1] += y; a[2] += 1
                        else: acc[z] = [x, y, 1]
                    self.zips = {z: [round(a[0] / a[2], 5), round(a[1] / a[2], 5)] for z, a in acc.items()}
                    log.info("search: %d ZIP code centres worked out in %.0f s", len(self.zips), time.time() - t)
            finally:
                con.close()
            write_json(f, {"stamp": st, "zips": self.zips})
        except Exception as e:
            log.warning("search: ZIP centres: %s", e)
        finally:
            self.stamp, self.busy = st, False
ZIPS = ZipCentres()

def do_search(q, near):
    """Searches all of the search data (the whole state and its neighbours, Texas first unless another
    state is typed): street addresses first ("1234 N Main St, Conroe TX 77301", searched in the ZIP /
    city typed first: bin/hu_addr.py), then places, businesses and streets by name. Nothing found:
    options to pick from (similar spellings, the city / ZIP), marked "option"."""
    if not SEARCH_DB.exists() or not q.strip():
        return []
    terms = [re.sub(r'[^0-9A-Za-zÀ-ɏ]', '', t) for t in q.replace("&", " ").split()]
    terms = [t for t in terms if t]
    if not terms:
        return []
    import hu_addr, hu_search
    fts = hu_search.fts_query(terms)                  # ("heb" also finds H-E-B, stored as h e b)
    zips = ZIPS.get()
    con = sqlite3.connect(f"file:{SEARCH_DB}?mode=ro", uri=True); geo = None
    try:
        addrs = []
        try:
            addrs = hu_addr.lookup(con, q, near, zips=zips)
            if not addrs and re.match(r"^\s*\d", q):
                addrs = hu_addr.streets_by_name(con, q, near, zips)
        except Exception as e:
            log.warning("address search: %s", e)
        anchor, want, rest = hu_addr.place_anchor(con, q, near, zips)
        # Near you (or the city / ZIP typed), within Settings > Maps > Search radius, widening from 5
        # miles to the closest match (bin/hu_search.py); nothing within it: the closest farther away.
        rows, within, far = None, None, False
        if anchor:
            geo = hu_search.geo_ready(SEARCH_GEO, SEARCH_DB)
            nterms = [x for x in (re.sub(r'[^0-9A-Za-zÀ-ɏ]', '', w) for w in (rest if rest else terms)) if x] or terms
            got = hu_search.near_places(con, hu_search.fts_query(nterms), nterms, anchor,
                                        hu_search.radius_setting(settings().get("searchRadius")), geo=geo)
            if got is not None:
                rows, within, far = got
        if rows is None or far:                        # the plain search (no position, too common a word, or nothing near)
            allrows = con.execute("SELECT name, kind, detail, lon, lat FROM places WHERE places MATCH ? LIMIT 5000", (fts,)).fetchall()
            if not allrows and rest and not addrs:     # "walmart conroe": the store's data may not say Conroe
                allrows = con.execute("SELECT name, kind, detail, lon, lat FROM places WHERE places MATCH ? LIMIT 5000",
                                      (hu_search.fts_query([re.sub(r'[^0-9A-Za-zÀ-ɏ]', '', w) for w in rest if w]),)).fetchall()
            farther = None
            if far:                                    # the closest ones farther out (wider boxes, then anywhere)
                for wide in (100, 300):
                    got = hu_search.near_places(con, hu_search.fts_query(nterms), nterms, anchor, wide, limit=5, geo=geo)
                    if got is None: break
                    if got[0]: farther = got[0]; break
            if far and farther is None and allrows:
                farther = hu_search.beyond(allrows, terms, anchor)
            if far and farther:
                rows = farther
            else:
                rows = hu_addr._sort_places(allrows, want, anchor); within = None; far = False
        people = []
        try: people = contacts.search(q, near)            # "sean" -> Sean's house from the phone's contacts
        except Exception as e: log.warning("contact search: %s", e)
        mark = {"within": within} if within and not far else {"beyond": within or hu_search.radius_setting(settings().get("searchRadius"))} if far else {}
        res = people + addrs + [{"name": r[0], "kind": r[1], "detail": r[2], "lon": r[3], "lat": r[4], **mark} for r in rows[:25 - len(addrs) - len(people)]]
        if not res:
            res = hu_addr.suggest(con, q, near, zips)
        return res
    finally:
        con.close()
        if geo is not None: geo.close()

async def search(request):
    q = request.query.get("q", "")
    near = None
    if "near" in request.query:
        try: near = [float(x) for x in request.query["near"].split(",")]
        except ValueError: pass
    if fuel_query(q) and near:                     # "gas": the nearest gas stations, not businesses named Gas...
        FUEL.ensure()
        res = await asyncio.get_running_loop().run_in_executor(
            None, lambda: FUEL.nearest(near[0], near[1], 15, diesel_first=FUEL_TYPE == "diesel" or "diesel" in q.lower()))
        if res:
            usage("search", n=len(res), qlen=len(q), fuel=1)
            return web.json_response(res)
    res = await asyncio.get_running_loop().run_in_executor(None, do_search, q, near)
    usage("search", n=len(res), qlen=len(q))
    return web.json_response(res)

# ---------------------------------------------------------------- gas stations (bin/hu_fuel.py)
import hu_fuel
FUEL = hu_fuel.Fuel(SEARCH_DB, USER_DIR / "fuel-stations.json", log=log.info)
FUEL_TYPE = C("FUEL", "gasoline")                   # diesel: stations known to sell diesel come first
FUEL_WORDS = {"gas", "gas station", "gas stations", "gasoline", "fuel", "petrol", "diesel", "gas near me", "fuel station"}

def fuel_query(q):
    """Typing gas / fuel / diesel in Search: the nearest stations (diesel ones first for "diesel")."""
    q = " ".join(q.lower().split())
    return q in FUEL_WORDS or q.rstrip("s") in FUEL_WORDS

async def fuel_api(request):
    """GET ?bbox=w,s,e,n: the stations in the map's view (GeoJSON, for the gas icons).
    POST {near: [lon, lat], route: [[lon, lat], ...] (the rest of the route, optional)}: the nearest
    stations, or the ones along the road ahead - for Places > Gas."""
    FUEL.ensure()
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        try: w, s, e, n = [float(x) for x in request.query.get("bbox", "").split(",")]
        except ValueError: raise web.HTTPBadRequest(text="bbox=w,s,e,n")
        out = await loop.run_in_executor(None, FUEL.in_view, w, s, e, n)
        out["ready"] = FUEL.ready()
        return web.json_response(out)
    body = await request.json()
    near = body.get("near") or (gps.fix and [gps.fix.get("lon"), gps.fix.get("lat")]) or None
    diesel = FUEL_TYPE == "diesel" or bool(body.get("diesel"))
    out = {"ready": FUEL.ready(), "count": FUEL.count(), "fuel": FUEL_TYPE, "along": [], "near": []}
    route = body.get("route") or []
    if isinstance(route, list) and len(route) >= 2:
        out["along"] = await loop.run_in_executor(None, lambda: FUEL.along([p[:2] for p in route[:4000]], 12, diesel_first=diesel))
    if near and None not in near:
        out["near"] = await loop.run_in_executor(None, lambda: FUEL.nearest(float(near[0]), float(near[1]), 12, diesel_first=diesel))
    usage("fuel", along=len(out["along"]), near=len(out["near"]))
    return web.json_response(out)

# ---------------------------------------------------------------- license-plate cameras (bin/hu_cameras.py)
import hu_cameras
CAMERAS = hu_cameras.Cameras(SEARCH_DB, USER_DIR / "alpr-cameras.json", log=log.info)
CAMERAS_REFRESH = float(C("CAMERAS_REFRESH_DAYS", "7")) * 86400

def region_bbox():
    """The map region's box [w, s, e, n] (the maps' manifest, or the region in headunit.conf)."""
    bb = read_json(MAPS_DIR / "manifest.json", {}).get("bbox")
    if bb: return bb
    try: return json.loads((APP_DIR.parent / "maps" / "regions.json").read_text())[C("MAP_REGION", "texas-plus")]["bbox"]
    except Exception: return None

async def cameras_api(request):
    """GET ?bbox=w,s,e,n: the cameras in the map's view (GeoJSON; Flock's or all, as set); GET: what's
    known; POST {op: "update"}: download the region's cameras from OpenStreetMap now (Wi-Fi)."""
    loop = asyncio.get_running_loop()
    if request.method == "POST":
        bb = region_bbox()
        if not bb: return web.json_response({"ok": False, "error": "no_region"})
        if not CAMERAS.busy: loop.run_in_executor(None, CAMERAS.update, bb)
        usage("cameras_update")
        return web.json_response({"ok": True, **CAMERAS.status(), "busy": True})
    if "bbox" in request.query:
        try: w, s, e, n = [float(x) for x in request.query["bbox"].split(",")]
        except ValueError: raise web.HTTPBadRequest(text="bbox=w,s,e,n")
        which = request.query.get("which") or settings().get("avoidCameras", "off")
        return web.json_response(await loop.run_in_executor(None, CAMERAS.in_view, w, s, e, n, "all" if which == "all" else "flock"))
    return web.json_response(await loop.run_in_executor(None, CAMERAS.status))

async def cameras_watch():
    """While the privacy option is on: the camera list refreshed once a week (when there's internet)."""
    await map_up(180)
    while True:
        try:
            st = await asyncio.get_running_loop().run_in_executor(None, CAMERAS.status)
            if settings().get("avoidCameras", "off") != "off" and time.time() - (st.get("updated") or 0) > CAMERAS_REFRESH \
               and not st["busy"] and region_bbox():
                await asyncio.get_running_loop().run_in_executor(None, CAMERAS.update, region_bbox())
        except Exception as e:
            log.warning("plate cameras: %s", e)
        await asyncio.sleep(3600)

# ---------------------------------------------------------------- music (MPD; iPod and USB drives)
_mpd_lock = threading.Lock()
def mpd_call(fn):
    try:
        from mpd import MPDClient
    except ImportError:
        return {"error": "mpd_python_missing"}
    with _mpd_lock:
        c = MPDClient(); c.timeout = 10
        try:
            c.connect(C("MPD_HOST", "127.0.0.1"), int(C("MPD_PORT", "6600")))
            return fn(c)
        except Exception as e:
            return {"error": "mpd", "message": str(e)}
        finally:
            try: c.disconnect()
            except Exception: pass

def _tracks(items):
    out = []
    for t in items:
        if "file" not in t: continue
        out.append({"file": t["file"], "title": t.get("title") or Path(t["file"]).stem, "artist": t.get("artist", ""),
                    "album": t.get("album", ""), "track": t.get("track", ""), "time": float(t.get("duration", t.get("time", 0)) or 0)})
    return out

async def music(request):
    action = request.match_info["action"]
    q = request.query
    loop = asyncio.get_running_loop()
    if action == "artists":
        def f(c):
            names = {r.get("albumartist") for r in c.list("albumartist")} | {r.get("artist") for r in c.list("artist")}
            return sorted(names - {None, ""}, key=str.lower)
        res = await loop.run_in_executor(None, mpd_call, f)
    elif action == "albums":
        artist = q.get("artist")
        def f(c):
            if artist:
                rows = c.list("album", "albumartist", artist) + c.list("album", "artist", artist)
            else:
                rows = c.list("album")
            return sorted({r["album"] for r in rows if r.get("album")}, key=str.lower)
        res = await loop.run_in_executor(None, mpd_call, f)
    elif action == "tracks":
        def f(c):
            def num(v):
                try: return int(str(v).split("/")[0])
                except ValueError: return 0
            if q.get("album"):
                items = c.find("album", q["album"])
                if q.get("artist"):
                    items = [t for t in items if q["artist"] in (t.get("albumartist"), t.get("artist"))]
                items.sort(key=lambda t: (num(t.get("disc", 1)), num(t.get("track", 0))))
            elif q.get("artist"):
                items = c.find("artist", q["artist"]) or c.find("albumartist", q["artist"])
            else:
                items = [t for t in c.listallinfo() if "file" in t][:3000]
                items.sort(key=lambda t: (t.get("title") or t["file"]).lower())
            return _tracks(items)
        res = await loop.run_in_executor(None, mpd_call, f)
    elif action == "status":
        def f(c):
            st = c.status(); cur = c.currentsong()
            return {"state": st.get("state"), "elapsed": float(st.get("elapsed", 0) or 0), "duration": float(st.get("duration", 0) or 0),
                    "random": st.get("random") == "1", "volume": st.get("volume"), "updating": "updating_db" in st,
                    "song": _tracks([cur])[0] if cur else None, "sources": sources()}
        res = await loop.run_in_executor(None, mpd_call, f)
    else:
        return web.json_response({"error": "unknown"}, status=404)
    return web.json_response(res)

async def music_control(request):
    body = await request.json()
    a = body.get("action")
    def f(c):
        if a == "play_files":
            c.clear()
            for fn in body.get("files", []): c.add(fn)
            c.play(int(body.get("start", 0)))
        elif a == "toggle":
            st = c.status().get("state")
            c.pause(1) if st == "play" else c.play()
        elif a == "pause": c.pause(1)
        elif a == "play": c.play()
        elif a == "next": c.next()
        elif a == "prev": c.previous()
        elif a == "shuffle": c.random(0 if c.status().get("random") == "1" else 1)
        elif a == "seek": c.seekcur(float(body.get("pos", 0)))
        elif a == "rescan": c.update()
        return {"ok": True}
    if a in ("play_files", "play", "toggle"):
        await radio.stop()   # one audio source at a time
    res = await asyncio.get_running_loop().run_in_executor(None, mpd_call, f)
    usage("music", action=a)
    return web.json_response(res)

def sources():
    out = []
    if MEDIA_ROOT.exists():
        for d in sorted(MEDIA_ROOT.iterdir()):
            if d.is_dir() and os.path.ismount(d):
                out.append({"name": d.name, "ipod": (d / "iPod_Control").exists() or (d / "IPOD_CONTROL").exists()})
    return out

async def media_watch(app):
    """Rescan MPD when an iPod or USB drive is plugged in or removed; import map packs from USB."""
    last = None
    while True:
        cur = json.dumps(sources())
        if cur != last:
            if last is not None:
                usage("media_change", sources=json.loads(cur))
                await asyncio.get_running_loop().run_in_executor(None, mpd_call, lambda c: c.update())
                await asyncio.get_running_loop().run_in_executor(None, import_map_pack)
            last = cur
        await asyncio.sleep(4)

def import_map_pack():
    """A USB drive with a HEADUNIT_MAPS folder (made by maps/build-routing.py) is copied in automatically,
    and so are voice packs in a HEADUNIT_VOICES folder."""
    for d in MEDIA_ROOT.iterdir() if MEDIA_ROOT.exists() else []:
        try:
            got = voices.import_from(d / "HEADUNIT_VOICES")
            if got: usage("voice_import", packs=got); log.info("voice packs imported: %s", got)
        except Exception as e:
            log.warning("voice pack import: %s", e)
        pack = d / "HEADUNIT_MAPS"
        man = pack / "manifest.json"
        if not man.exists():
            continue
        m = read_json(man, {})
        stamp = DATA_DIR / "maps" / "imported.json"
        if read_json(stamp, {}).get("built") == m.get("built"):
            continue
        log.info("importing map pack %s", pack)
        r = subprocess.run(["sudo", "-n", "/opt/headunit/bin/hu-import-maps.sh", str(pack)], capture_output=True, text=True)
        usage("map_import", ok=r.returncode == 0, region=m.get("region"), err=r.stderr[-300:])

# ---------------------------------------------------------------- radio (RTL-SDR: AM via rtl_fm, FM via rtl_fm wbfm)
class Radio:
    def __init__(self):
        self.proc = None; self.band = None; self.freq = None
        self.ant = None
        if ANT_GPIO:
            try:
                from gpiozero import OutputDevice
                self.ant = OutputDevice(int(ANT_GPIO), active_high=True, initial_value=False)
            except Exception as e:
                log.warning("antenna GPIO unavailable: %s", e)
    async def tune(self, band, freq):
        await self.stop()
        if not shutil.which("rtl_fm"):
            return {"error": "rtl_fm_missing", "message": "RTL-SDR tools aren't installed (tier 3 / RADIO=1)."}
        if band == "AM":
            # freq in kHz. The RTL-SDR Blog V4 switches its HF upconverter on automatically below 28.8 MHz.
            rtl = f"rtl_fm -M am -f {int(freq)*1000} -s 12k -r 48k -A fast -l 0 -E dc -"
        else:
            rtl = f"rtl_fm -M fm -f {int(freq)*1000} -s 200k -r 48k -A fast -l 0 -E deemp -"
        play = "pw-cat --playback --rate 48000 --channels 1 --format s16 -"
        self.proc = await asyncio.create_subprocess_shell(f"{rtl} 2>/dev/null | {play}", start_new_session=True)
        self.band, self.freq = band, freq
        if self.ant: self.ant.on()
        s = settings(); s.setdefault("radio", {})[band] = freq; s["radio"]["band"] = band
        write_json(USER_DIR / "settings.json", s)
        await asyncio.get_running_loop().run_in_executor(None, mpd_call, lambda c: c.pause(1))
        usage("radio_tune", band=band, freq=freq)
        return {"ok": True, "band": band, "freq": freq}
    async def stop(self):
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                await asyncio.wait_for(self.proc.wait(), 3)
            except Exception:
                pass
        self.proc = None
        if self.ant: self.ant.off()
        return {"ok": True}
    def status(self):
        on = bool(self.proc and self.proc.returncode is None)
        return {"playing": on, "band": self.band, "freq": self.freq, "available": bool(shutil.which("rtl_fm"))}

radio = Radio()

async def radio_api(request):
    a = request.match_info["action"]
    if a == "status":
        return web.json_response({**radio.status(), "settings": settings().get("radio")})
    body = await request.json() if request.can_read_body else {}
    if a == "tune":
        return web.json_response(await radio.tune(body.get("band", "FM"), body["freq"]))
    if a == "stop":
        return web.json_response(await radio.stop())
    if a == "presets":
        s = settings(); s["radio"]["presets"] = body.get("presets", s["radio"].get("presets", {}))
        write_json(USER_DIR / "settings.json", s); return web.json_response({"ok": True})
    return web.json_response({"error": "unknown"}, status=404)

# ---------------------------------------------------------------- voice prompts
_voices = None
def voice_for(lang):
    """First espeak-ng voice for the language that is actually installed (falls back to US English)."""
    global _voices
    if _voices is None:
        try:
            out = subprocess.run(["espeak-ng", "--voices"], capture_output=True, text=True, timeout=10).stdout
            _voices = {l.split()[1] for l in out.splitlines()[1:] if len(l.split()) > 1}
        except Exception:
            _voices = set()
    for v in LANGS.get(lang, LANGS["en"])["voice"]:
        if v in _voices: return v
    return "en-us"

# Voice packs (bin/hu_voice.py, voices/README.md): who speaks, and with which lines.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from hu_voice import Voices
voices = Voices(APP_DIR.parent / "voices", DATA_DIR / "voices")

async def say(request):
    """{text, key?, vars?, pack?, answer?}: key = greet | route_started | rerouting | arrived | in_dist | turn | sample.
    pack (Settings' Play sample) speaks that pack even with voice directions off; so does answer (the reply
    to a voice command - it was asked for)."""
    body = await request.json()
    s = settings(); key = str(body.get("key", ""))[:30]
    text = str(body.get("text", ""))[:300]
    vars = {k: str(v)[:200] for k, v in (body.get("vars") or {}).items() if isinstance(k, str)}
    pack = str(body.get("pack") or s.get("voicePack", "standard"))
    if not body.get("pack") and not body.get("answer") and not s.get("voice", True):
        return web.json_response({"ok": False})
    if key == "greet":                                       # once per start, only if the pack has a greeting
        if voices.greeted: return web.json_response({"ok": False})
        voices.greeted = True
    lang = s.get("language", "en")
    asyncio.create_task(voices.say(pack, key, text, vars, lang, voice_for(lang)))
    return web.json_response({"ok": True})

# ---------------------------------------------------------------- voice commands (bin/hu_listen.py)
import hu_listen
LISTEN = C("LISTEN", "1") == "1"
listener = hu_listen.Listener(DATA_DIR / "listen", engine=C("LISTEN_ENGINE", "commands"), max_s=float(C("LISTEN_MAX_S", "8")))
_listen_dl = {"task": None, "error": ""}

def listen_mic():
    """The microphone to listen with: the one Settings > Sound uses (never a monitor or dummy), or None."""
    if not AUDIO_ROUTE: return ""                         # (PipeWire's default source)
    mics, cur = router.microphones()
    names = [m["name"] for m in mics]
    return cur if cur in names else (names[0] if names else None)

async def listen_api(request):
    """GET: {on, state: ready|downloading|missing, engine}. POST: listen for one command -> {text, cmd} or
    {error}. POST /api/listen/stop: stop listening now (the button tapped again)."""
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        return web.json_response({"on": LISTEN, "state": listener.state(), "engine": listener.engine_name, "error": _listen_dl["error"]})
    if request.match_info.get("what") == "stop":
        listener.stop(); return web.json_response({"ok": True})
    if not LISTEN: return web.json_response({"error": "off"})
    if listener.state() != "ready":
        start_listen_download(); return web.json_response({"error": "downloading" if listener.downloading else "no_model"})
    try: mic = await loop.run_in_executor(None, listen_mic)
    except Exception: mic = ""
    if mic is None: return web.json_response({"error": "no_mic"})
    async def cue(wav):
        p = await asyncio.create_subprocess_exec(*voices.play_cmd, stdin=asyncio.subprocess.PIPE,
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await p.communicate(wav)
    if voices.on_speak_start:                             # music / CarPlay audio dips while it listens
        try: voices.on_speak_start()
        except Exception: pass
    try:
        try: await loop.run_in_executor(None, listener.engine.prepare)   # (the model, before the beep: the first time ~1-2 s)
        except Exception as e: log.warning("speech model: %s", e)
        try: await cue(hu_listen.tone(880, rise=True))
        except Exception: pass
        out = await loop.run_in_executor(None, listener.listen, mic or None)
        if "error" not in out:
            try: await cue(hu_listen.tone(660, ms=90))
            except Exception: pass
    finally:
        if voices.on_speak_end:
            try: voices.on_speak_end()
            except Exception: pass
    cmd = out.get("cmd") or {}
    # (the words go in the log only with the commands engine: then they can only be command phrases)
    usage("voice_cmd", ok=bool(out.get("cmd")), do=cmd.get("do"), what=cmd.get("what") or cmd.get("style") or cmd.get("roads"),
          ahead=cmd.get("ahead"), ms=out.get("ms"), err=out.get("error"), heard=out.get("text") if listener.engine_name == "commands" else None)
    return web.json_response(out)

def start_listen_download():
    t = _listen_dl["task"]
    if not LISTEN or listener.state() == "ready" or (t and not t.done()): return
    async def run():
        listener.downloading = True
        try:
            await asyncio.get_running_loop().run_in_executor(None, lambda: hu_listen.download(DATA_DIR / "listen", url=C("LISTEN_MODEL_URL", "") or None))
            _listen_dl["error"] = ""; usage("listen_model", ok=True); log.info("speech model ready")
        except Exception as e:
            _listen_dl["error"] = str(e)[:120]; log.info("speech model download: %s", e)
        finally:
            listener.downloading = False
    _listen_dl["task"] = asyncio.create_task(run())

async def listen_watch():
    """The speech model, fetched once whenever there's internet (checked every 10 minutes); the model let go
    after 10 minutes unused (it takes ~150 MB)."""
    await asyncio.sleep(90)
    while True:
        try:
            start_listen_download(); listener.idle()
        except Exception as e: log.warning("voice commands: %s", e)
        await asyncio.sleep(600 if listener.state() != "ready" else 60)

async def say_prepare(request):
    """{items: [{key, text, vars}]}: the next turns' prompts, spoken ahead of time into the cache (bin/hu_voice.py),
    so each starts the moment it's due."""
    body = await request.json(); s = settings()
    if not s.get("voice", True) and not body.get("answer"): return web.json_response({"ok": False})   # (answer: stage rally's pace notes)
    lang = s.get("language", "en")
    n = voices.prepare(s.get("voicePack", "standard"), body.get("items") or [], lang, voice_for(lang))
    return web.json_response({"ok": True, "queued": n})

async def voices_api(request):
    what = request.match_info.get("what", "")
    if request.method == "POST" and what == "download":
        start_voice_downloads(); return web.json_response({"ok": True})
    if request.method == "POST" and what == "test":         # Settings > Driving > Voice > Test drive
        body = await request.json() if request.can_read_body else {}
        s = settings(); pack = str(body.get("pack") or s.get("voicePack", "standard")); lang = s.get("language", "en")
        if _voice_test.get("task") and not _voice_test["task"].done(): return web.json_response({"ok": False, "busy": True})
        _voice_test["task"] = asyncio.create_task(voice_test_drive(pack, lang))
        return web.json_response({"ok": True})
    return web.json_response({"packs": voices.status(settings().get("voicePack", "standard")), "language": settings().get("language", "en")})

# A short drive's worth of prompts, one after another, so a voice can be judged the way it sounds in the car
TEST_DRIVE = [("greet", "", {}),
              ("route_started", "Head north on Main St.", {"then": "Head north on Main St."}),
              ("in_dist", "In 0.5 miles, Turn right onto N Frazier St.", {"dist": "0.5 miles", "text": "Turn right onto N Frazier St."}),
              ("turn", "Turn right onto N Frazier St.", {}),
              ("in_dist", "In 1000 feet, Turn left onto Davis St, then turn right onto Oak Ave.",
               {"dist": "1000 feet", "text": "Turn left onto Davis St, then turn right onto Oak Ave."}),
              ("turn", "Take exit 87B toward I-45 S/US-59/Downtown/Houston.", {}),
              ("rerouting", "Rerouting.", {}),
              ("in_dist", "In 1000 feet, Your destination is on the right.", {"dist": "1000 feet", "text": "Your destination is on the right."}),
              ("arrived", "You have arrived at your destination.", {})]
_voice_test = {"task": None}
async def voice_test_drive(pack, lang):
    fb = voice_for(lang)
    for key, text, vars in TEST_DRIVE if lang == "en" else [("sample", "", {})]:
        await voices.say(pack, key, text, vars, lang, fb)
        await asyncio.sleep(0.7)
    usage("voice_test", pack=pack)

def voice_preload():
    """The chosen voice's most common lines, made once in the background and kept (bin/hu_voice.py preload)."""
    s = settings(); lang = s.get("language", "en")
    try: return voices.preload(s.get("voicePack", "standard"), lang, voice_for(lang), s.get("units", "imperial"))
    except Exception as e: log.warning("voice preload: %s", e); return 0

_voice_dl = {"task": None}
def start_voice_downloads():
    t = _voice_dl["task"]
    if t and not t.done(): return
    async def run():
        from aiohttp import ClientSession, ClientTimeout
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=20, sock_read=60)) as cs:
            await voices.download_models(cs, first=settings().get("voicePack"))
        voice_preload()                              # a model that just arrived: its common lines next
    _voice_dl["task"] = asyncio.create_task(run())

async def voice_watch():
    """Fetch missing Piper voice models whenever there's internet (checked every 10 minutes)."""
    await asyncio.sleep(60)
    while True:
        try: start_voice_downloads()
        except Exception as e: log.warning("voice downloads: %s", e)
        await asyncio.sleep(600)

# ---------------------------------------------------------------- settings / favorites / theme sync
async def settings_api(request):
    if request.method == "GET":
        return web.json_response(settings())
    body = await request.json()
    s = settings(); old_theme = s.get("theme"); old_start = s.get("startOnMap")
    if "theme" in body and not ({"dayTheme", "nightTheme"} & set(body)) and {**s, **body}.get("dayNight"):
        # a skin picked while day/night skins are on becomes the skin for the part of the day it is now
        body = {**body, ("nightTheme" if sun_info()["night"] else "dayTheme"): body["theme"]}
    for k, v in body.items():
        if k not in DEFAULT_SETTINGS: continue
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k] = {**DEFAULT_SETTINGS[k], **s[k], **v} if isinstance(DEFAULT_SETTINGS[k], dict) else {**s[k], **v}
        else:
            s[k] = v
    if "display" in body:
        usage("display", **{k: s["display"].get(k) for k in ("level", "auto", "day", "night")})
    if s.get("dayNight") and {"dayNight", "dayTheme", "nightTheme"} & set(body):
        s["theme"] = day_night_theme(s)                       # switch right away to the skin for now
    write_json(USER_DIR / "settings.json", s)
    if "voicePack" in body:
        start_voice_downloads()
        lang = s.get("language", "en")
        voices.prepare_lines(s.get("voicePack", "standard"), lang, voice_for(lang)); voice_preload()
                              # the chosen voice first
    if s.get("startOnMap") != old_start:   # Hudiy's first screen: offline map or its own dashboard
        subprocess.Popen([sys.executable, "/opt/headunit/bin/hu-hudiy-start.py", "--config"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if s.get("theme") != old_theme:
        theme_changed(s, old_theme, "settings")
    elif {"dayNight", "dayTheme", "nightTheme"} & set(body) and s.get("syncHudiyColors"):
        # Hudiy's light / dark sections hold the day / night skins: rewrite them when the pair changes
        subprocess.Popen([sys.executable, "/opt/headunit/bin/hu-hudiy-theme.py", s["theme"], "--live"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if {"btDriver", "btCarToo", "mic"} & set(body) and not _bt["busy"]:     # Settings > Sound: the sound moves right away
        asyncio.get_running_loop().run_in_executor(None, audio_apply)
    if {"uploadHotspot", "trackUpload"} & set(body):
        upload_wake()
    if "btLowDelay" in body and AUDIO_ROUTE:
        asyncio.create_task(low_delay_changed(bool(s.get("btLowDelay"))))
    return web.json_response(s)

def theme_changed(s, old_theme, why):
    usage("theme_change", theme=s["theme"], prev=old_theme, why=why)
    if s.get("syncHudiyColors"):   # skin Hudiy too: colors right away, backgrounds at its next start
        subprocess.Popen([sys.executable, "/opt/headunit/bin/hu-hudiy-theme.py", s["theme"], "--live"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# ---------------------------------------------------------------- day / night skins (sunrise and sunset)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hu_sun
SUN_POS = USER_DIR / "sun-position.json"          # the last GPS position, kept across restarts
_last_pos = {"pos": None, "saved": 0}

def tz_name():
    tz = os.environ.get("TZ", "").lstrip(":")
    if tz: return tz
    try: return Path("/etc/timezone").read_text().strip()
    except OSError: pass
    try: return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]
    except (OSError, IndexError): return ""

def sun_position():
    """Where to work out sunrise/sunset: GPS now, else the last GPS position (kept on disk), else your Home
    place, else the time zone's populated middle, else the map region's middle (only for one state -
    the middle of 'United States' is in the Pacific). Returns (lat, lon, source)."""
    f = gps.fix
    if f.get("mode", 0) >= 2 and f.get("lat") is not None and f.get("lon") is not None:
        pos = (round(f["lat"], 3), round(f["lon"], 3)); _last_pos["pos"] = pos
        if time.time() - _last_pos["saved"] > 600:
            _last_pos["saved"] = time.time()
            try: write_json(SUN_POS, {"lat": pos[0], "lon": pos[1], "t": int(time.time())})
            except OSError: pass
        return f["lat"], f["lon"], "gps"
    if _last_pos["pos"]: return (*_last_pos["pos"], "gps")
    sp = read_json(SUN_POS, None)
    if sp and sp.get("lat") is not None: return sp["lat"], sp["lon"], "last"
    lp = settings().get("lastPos")
    if lp: return lp[1], lp[0], "last"
    try:
        home = next((p for p in places.places() if p.get("label") == "home"), None)
        if home: return home["lnglat"][1], home["lnglat"][0], "home"
    except Exception:
        pass
    tzp = hu_sun.tz_position(tz_name())
    if tzp: return tzp[0], tzp[1], "timezone"
    try:
        region = C("MAP_REGION", "texas-plus")
        w, so, e, n = json.loads((APP_DIR.parent / "maps" / "regions.json").read_text())[region]["bbox"]
        if e - w < 25 and n - so < 25:
            return (so + n) / 2, (w + e) / 2, "region"
    except Exception:
        pass
    return 31.0, -97.5, "default"

_clock = {}
def sun_now():
    """The time for sunrise / sunset: the Pi's clock, or the GPS's when the clock is off (hu_sun.corrected_now)."""
    old = _clock.get("off", 0)
    t, off = hu_sun.corrected_now(gps.fix, time.time(), _clock)
    if off and abs(off - old) > 60:
        log.warning("day/night skins: the clock is %+.0f min off; using GPS time", off / 60)
    return t

def clock_trusted(t):
    """Not when the clock says it's years ago (no clock battery, no internet, no GPS yet)."""
    return t > 1_735_689_600        # 2025-01-01

def sun_info(t=None):
    t = sun_now() if t is None else t
    lat, lon, src = sun_position()
    rise, sett = hu_sun.rise_set(lat, lon, hu_sun.local_midnight(t))
    night = hu_sun.is_night(lat, lon, t)
    nxt = None
    for x in sorted(v for v in (rise, sett) if v):
        if x > t: nxt = x; break
    if nxt is None:                                          # after today's sunset: tomorrow's sunrise
        nxt = hu_sun.rise_set(lat, lon, hu_sun.local_midnight(t) + 86400 + 3600)[0]
    return {"night": night, "sunrise": rise, "sunset": sett, "next": nxt, "source": src, "clock_ok": clock_trusted(t),
            "gps_clock": bool(_clock.get("off")), "lat": round(lat, 2), "lon": round(lon, 2)}

def day_night_theme(s):
    sun = sun_info()
    if not sun["clock_ok"]: return s.get("theme")          # don't guess with a clock that isn't set
    if not _clk["ok"] and not _clock.get("off"): return s.get("theme")   # (nor with last night's time, before it's set)
    return s.get("nightTheme") if sun["night"] else s.get("dayTheme")

async def day_night_watch():
    """With day/night skins on, switch the skin at sunrise and sunset (checked every 30 s)."""
    while True:
        try:
            s = settings()
            if s.get("dayNight"):
                want = await asyncio.get_running_loop().run_in_executor(None, day_night_theme, s)
                if want and want != s.get("theme"):
                    s = settings()                            # fresh: Settings may have saved something meanwhile
                    old = s.get("theme"); s["theme"] = want
                    write_json(USER_DIR / "settings.json", s)
                    log.info("day/night skins: %s -> %s", old, want)
                    theme_changed(s, old, "sun")
        except Exception as e:
            log.warning("day/night skins: %s", e)
        await asyncio.sleep(30)

def night_now():
    """(night, from) - the one rule for the screen dimmer (bin/hu-dimmer.py night_now), the map's "Dim light skins
    at night" shade and Settings > Display: the dash-light wire once it has been seen working, before that the
    sun. (Until 1.2.91 the map's shade went by the wire alone, so before the CarPiHAT it never came on, and
    Settings showed the wire while the dimmer had dimmed for the sun.)"""
    st = read_json(STATE_FILE, {})
    if st.get("illum_seen"): return bool(st.get("illum", False)), "lights"
    try: sun = sun_info()
    except Exception: return False, "none"
    return bool(sun["night"]) and sun["clock_ok"], "sun"

def map_shade():
    """The map's extra shade for light skins at night (Settings > "Dim light skins at night"): only when the screen
    dimmer isn't already dimming the whole screen for the night (Display > "Auto-dim with headlights" on). With
    both, the map got the dimmer's night level and the shade on top - darker than the menus around it with the
    headlights on and the day skin (Miata, Dec 28). The shade is for a fixed brightness, where a white map would
    glare at night."""
    s = settings()
    if not s.get("nightAuto"): return False
    disp = {**DEFAULT_SETTINGS["display"], **(s.get("display") or {})}
    return night_now()[0] and not disp.get("auto")

async def sun_api(request):
    return web.json_response(await asyncio.get_running_loop().run_in_executor(None, sun_info))

# ---------------------------------------------------------------- Places (address book; bin/hu_places.py)
from hu_places import Places
places = Places(USER_DIR)

# ---------------------------------------------------------------- contacts' addresses (phone over Bluetooth)
import hu_contacts, hu_addr as _hu_addr
contacts = hu_contacts.Contacts(USER_DIR / "contacts", SEARCH_DB, bus=hu_contacts.Bus(C("BUSCTL", "busctl")), log=log,
                                lookup=_hu_addr.lookup, zips=lambda: ZIPS.zips)
_contacts_importing = threading.Event(); _contacts_report = []
_contacts_in_places = {}                     # phone -> the contacts update its starred contacts were checked against
def contacts_to_places():
    """After every sync from a phone (each time it connects): a starred contact (Places, at most 3)
    whose address changed on the phone is replaced with the phone's. Nothing else goes into Places:
    the phone's contacts are listed in the Address book."""
    for d in contacts.saved():
        stamp = (d["updated"], d.get("placed"))             # (placed again with new search data counts too)
        if _contacts_in_places.get(d["address"]) == stamp: continue
        n = places.update_contacts(d["address"], d["contacts"])
        _contacts_in_places[d["address"]] = stamp
        if n: usage("fav_contacts_updated", n=n); log.info("contacts: %d starred contact(s) moved to the phone's new address", n)

async def contacts_watch():
    """Phones on the head unit's Bluetooth share their contacts (bin/hu_contacts.py)."""
    if C("CONTACTS", "1") != "1" or not shutil.which(C("BUSCTL", "busctl")):
        return
    loop = asyncio.get_running_loop()
    await map_up(float(C("CONTACTS_START_WAIT", "45")))        # not while Hudiy and the map are starting
    while True:
        try:
            await loop.run_in_executor(None, contacts.tick)
            if await loop.run_in_executor(None, contacts.relocate):      # new search data: placed again
                usage("contacts_relocated")
            await loop.run_in_executor(None, contacts_to_places)
        except Exception as e: log.warning("contacts: %s", e)
        await asyncio.sleep(float(C("CONTACTS_EVERY", "20")))

# ---------------------------------------------------------------- Bluetooth headphones / speakers, the microphone (Settings > Sound)
import hu_btspeaker, hu_audio_route
speakers = hu_btspeaker.Speakers(busctl=C("BUSCTL", "busctl"))
router = hu_audio_route.Router(USER_DIR / "audio-route.json", USER_DIR, log=log.info)
AUDIO_ROUTE = C("AUDIO_ROUTE", "1") == "1"
_bt = {"busy": None, "name": None, "error": None, "found": [], "searched": False, "at": 0, "user_off": set(), "route": {}}

def bt_saved(s=None):
    """The saved headphones / speakers [{address, name}] (1.2.52 kept one, as btSpeaker)."""
    s = s or settings()
    out = list(s.get("btSpeakers") or [])
    if s.get("btSpeaker") and not any(d["address"] == s["btSpeaker"]["address"] for d in out): out.append(s["btSpeaker"])
    return out

def bt_save(add=None, remove=None):
    s = settings(); saved = [d for d in bt_saved(s) if d["address"] not in (remove, (add or {}).get("address"))]
    if add: saved.append(add)
    s["btSpeakers"] = saved; s["btSpeaker"] = None
    if remove and s.get("btDriver") == remove: s["btDriver"] = "car"
    write_json(USER_DIR / "settings.json", s)

def audio_apply():
    """Where the sound goes (bin/hu_audio_route.py), from Settings; the map's voice follows the driver."""
    s = settings()
    if not AUDIO_ROUTE: voices.play_cmd = narrator_cmd(s); return {}
    r = router.apply(car_too=bool(s.get("btCarToo")), driver=s.get("btDriver") or "car", mic=s.get("mic") or "auto")
    voices.play_cmd = narrator_cmd(s)
    try: r["streams"] = router.volumes(track_levels(mixer_levels(s))); master_sync(r.get("car"))
    except Exception as e: log.warning("audio: volumes: %s", e)
    _bt["route"] = r
    return r

# ---------------------------------------------------------------- the Sound panel's mixer (map: Sound)
MIXER_DEFAULT = {"music": 100, "narrator": 100, "calls": 100}
def mixer_levels(s=None):
    return {**MIXER_DEFAULT, **((s or settings()).get("mixer") or {})}

def master_sync(car, value=None, save=True):
    """Master the same at every start and on every output (bin/hu_audio_route.py outputs_level): the saved
    level; Hudiy's own volume buttons (the default output changed since we set it) become the new saved level."""
    s = settings(); saved = (s.get("mixer") or {}).get("master")
    if value is not None: saved = value
    else:
        now, before = router.outputs_level(None, car)                     # (reads only, and the headphones at 100 %)
        if now is not None and (saved is None or (before is not None and abs(now - before) > 1)): saved = now
    if save and saved != (s.get("mixer") or {}).get("master"):
        s["mixer"] = {**(s.get("mixer") or {}), "master": saved}; write_json(USER_DIR / "settings.json", s)
    router.outputs_level(saved, car)
    return saved

def narrator_cmd(s=None):
    """The map's voice: pw-play to the driver's headphones when there are; its level (the Narrator slider)
    goes into the samples themselves (hu_voice.scale_wav), on the same curve as PipeWire's volumes."""
    voices.gain = (mixer_levels(s)["narrator"] / 100) ** 3
    return ["pw-play", *([f"--target={router.voice_target}"] if router.voice_target else []), "-"]

async def mixer_api(request):
    """GET: {master, music, narrator, calls} (0-100). POST {key, value}: master is the head unit's volume
    (the same as Hudiy's volume buttons); the others are kept in Settings and set on every stream of that kind."""
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        lv = mixer_levels()
        master = lv.get("master")
        if master is None and AUDIO_ROUTE: master = await loop.run_in_executor(None, router.master)
        return web.json_response({**lv, "master": master})
    body = await request.json(); key = body.get("key")
    try: value = max(0, min(100, int(round(float(body.get("value"))))))
    except (TypeError, ValueError): return web.json_response({"ok": False, "error": "value"}, status=400)
    final = bool(body.get("final"))                      # (dragging: applied at once, saved to the SD card once, at the end)
    if key == "master":
        if AUDIO_ROUTE: await loop.run_in_executor(None, lambda: master_sync((_bt["route"] or {}).get("car"), value, save=final))
    elif key in MIXER_DEFAULT:
        s = settings(); s["mixer"] = {**mixer_levels(s), key: value}
        if final: write_json(USER_DIR / "settings.json", s)
        voices.play_cmd = narrator_cmd(s)
        if AUDIO_ROUTE: await loop.run_in_executor(None, router.volumes, track_levels(s["mixer"]))
    else:
        return web.json_response({"ok": False, "error": "key"}, status=400)
    if body.get("final"): usage("mixer", k=key, v=value)
    return web.json_response({"ok": True, "key": key, "value": value})

def bt_job(op, address=None):
    """One Settings action at a time (in a thread): find / connect / disconnect / forget."""
    _bt.update(error=None, at=time.time())
    try:
        if op == "find":
            _bt["busy"] = "finding"; _bt["found"] = [d["address"] for d in speakers.find(float(C("BT_SCAN_S", "15")))]; _bt["searched"] = True
            usage("bt_speaker_find", n=len(_bt["found"]))
        elif op == "connect":
            d = next((x for x in speakers.devices(fresh=True) if x["address"] == address), None) \
                or next((x for x in speakers.speakers() if x["address"] == address), {"name": address})   # (or one the scan found)
            _bt.update(busy="pairing" if not d.get("paired") else "connecting", name=d["name"])
            name = speakers.connect(address, progress=lambda step: _bt.update(busy=step))
            bt_save(add={"address": address, "name": name}); _bt["user_off"].discard(address)
            usage("bt_speaker", op="connect", ok=True, name=name)
        elif op == "disconnect":
            _bt["busy"] = "disconnecting"; speakers.disconnect(address); _bt["user_off"].add(address)
            usage("bt_speaker", op="disconnect")
        elif op == "forget":
            _bt["busy"] = "forgetting"; speakers.forget(address); bt_save(remove=address)
            usage("bt_speaker", op="forget")
        elif op == "phone":                                   # Reconnect phone (Sound panel)
            _bt.update(busy="connecting", name=next((p["name"] for p in speakers.phones() if p["address"] == address), address))
            ok = speakers.reconnect_phone(address, progress=lambda step: _bt.update(busy=step))
            usage("phone_reconnect", how="tap", ok=ok)
            if not ok: raise RuntimeError("Host is down")
        audio_apply()
    except Exception as e:
        code = "sound" if str(e) == "no_sink" else hu_btspeaker.friendly(e)
        _bt["error"] = code; log.warning("bluetooth %s: %s", op, e)
        if op == "connect": usage("bt_speaker", op="connect", ok=False, error=code)
    finally:
        _bt["busy"] = None; _bt["at"] = time.time()

async def bt_speaker_api(request):
    loop = asyncio.get_running_loop()
    if request.method == "POST":
        body = await request.json(); op = body.get("op"); address = str(body.get("address") or "").upper()
        if op not in ("find", "connect", "disconnect", "forget", "phone") or (op != "find" and not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", address)):
            return web.json_response({"ok": False, "error": "bad_request"}, status=400)
        if _bt["busy"]: return web.json_response({"ok": False, "error": "busy"})
        _bt["busy"] = "starting"; loop.run_in_executor(None, bt_job, op, address or None)
        return web.json_response({"ok": True})
    s = settings()
    try:
        path, powered = await loop.run_in_executor(None, speakers.adapter)
        everything = request.query.get("all") == "1"                 # (Settings: "Show every device found")
        devs = await loop.run_in_executor(None, speakers.speakers, everything) if path else []
    except Exception as e:
        log.warning("bluetooth: %s", e)                     # (not "no Bluetooth": it didn't answer this time)
        return web.json_response({"available": None, "error": hu_btspeaker.friendly(e), "busy": _bt["busy"], "devices": [],
                                  "saved": bt_saved(s), "playing": [], "driver": s.get("btDriver") or "car", "route": _bt["route"]})
    saved = bt_saved(s); mine = {d["address"] for d in saved}
    shown = [{k: d[k] for k in ("address", "name", "paired", "connected", "audio")} | {"new": not d["paired"], "saved": d["address"] in mine}
             for d in devs]
    by = {d["address"]: d for d in shown}
    try: phones = await loop.run_in_executor(None, speakers.phones) if path else []
    except Exception: phones = []
    yours = [{"address": d["address"], "name": by.get(d["address"], {}).get("name") or d["name"],
              "connected": bool(by.get(d["address"], {}).get("connected")), "paired": bool(by.get(d["address"], {}).get("paired"))} for d in saved]
    return web.json_response({"available": bool(path), "powered": powered, "busy": _bt["busy"], "name": _bt["name"],
                              "error": _bt["error"], "saved": saved, "auto": s.get("btSpeakerAuto", True),
                              "playing": [d["name"] for d in shown if d["connected"] and d["saved"]], "devices": shown,
                              "searched": _bt["searched"], "yours": yours, "driver": s.get("btDriver") or "car", "carToo": bool(s.get("btCarToo")),
                              "lowDelay": s.get("btLowDelay", True), "route": _bt["route"], "phones": phones})

async def mics_api(request):
    """Settings > Sound > Microphone: the microphones there are, and the one in use."""
    if not AUDIO_ROUTE: return web.json_response({"mics": [], "current": None, "setting": "auto"})
    try: mics, cur = await asyncio.get_running_loop().run_in_executor(None, router.microphones)
    except Exception as e: return web.json_response({"mics": [], "current": None, "error": str(e)[:120]})
    return web.json_response({"mics": mics, "current": cur, "setting": settings().get("mic") or "auto"})

async def low_delay_changed(on):
    """Settings > Sound > Low delay: the Bluetooth codec choice, then WirePlumber restarted to use it."""
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, router.set_low_delay, on):
        p = await asyncio.create_subprocess_exec("systemctl", "--user", "restart", "wireplumber",
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await p.wait(); usage("bt_low_delay", on=on)

_phone = {"was": {}, "lost": {}, "tries": {}, "last": 0.0}
async def phone_watch(loop):
    """A phone that was connected this start and dropped (the Bluetooth link broke, e.g. after the radio
    garbled frames) is brought back by itself: after PHONE_LOST_S s, every PHONE_RETRY_S s, PHONE_TRIES
    times (Hudiy tries once; the Pi's Bluetooth sometimes needs the link rebuilt, or itself restarted).
    Each try is short - a phone in the car answers in a second or two."""
    if _bt["busy"] or time.monotonic() - _phone["last"] < float(C("PHONE_CHECK_S", "15")): return
    _phone["last"] = now = time.monotonic()
    for p in await loop.run_in_executor(None, speakers.phones):
        a = p["address"]
        if p["connected"]:
            _phone["was"][a] = True; _phone["lost"].pop(a, None); _phone["tries"].pop(a, None); continue
        if not _phone["was"].get(a): continue                                  # (not one that was here this start)
        lost = _phone["lost"].setdefault(a, now); n = _phone["tries"].get(a, 0)
        if now - lost < float(C("PHONE_LOST_S", "45")) or n >= int(C("PHONE_TRIES", "6")): continue
        if n and now - lost < n * float(C("PHONE_RETRY_S", "90")): continue
        _phone["tries"][a] = n + 1
        _bt.update(busy="connecting", name=p["name"])
        try:
            ok = await loop.run_in_executor(None, lambda: speakers.reconnect_phone(a, progress=lambda step: _bt.update(busy=step), restart=False))
            log.info("bluetooth: %s %s", p["name"], "reconnected" if ok else "not reconnected"); usage("phone_reconnect", how="auto", ok=ok, n=n + 1)
        except Exception as e:
            log.info("bluetooth: %s not reconnected (%s)", p["name"], e); usage("phone_reconnect", how="auto", ok=False, n=n + 1)
        finally:
            _bt["busy"] = None

def in_call():
    """A phone call ringing or going on (Hudiy, through the phone link)."""
    try: return bool(phone is not None and phone_link_up() and (getattr(phone, "call", None) or {}).get("state"))
    except Exception: return False

async def bt_speaker_watch():
    """Every few seconds: the sound where Settings says (audio_apply); and the saved headphones /
    speakers reconnected (Reconnect by itself): soon after start, then every BT_RETRY_S seconds for the
    first 5 minutes and every 2 minutes up to BT_RETRY_FOR seconds after start. Not one you tapped
    Disconnect on, until it's connected from Settings again or the head unit restarts.
    Never while one of them is connected: looking for one that's off (the speaker left at home) keeps the
    Bluetooth radio calling out for about 5 s each time, and the headphones that are playing stutter for
    it - music and the directions alike. The quick menu / Settings still connect one by hand.
    Nor during a phone call (the radio calling out for the earbuds left at home tried twice in the middle
    of one, 1.2.70): the next try comes once the call has ended."""
    loop = asyncio.get_running_loop()
    await map_up(float(C("BT_START_WAIT", "30")))
    if AUDIO_ROUTE:
        try: await loop.run_in_executor(None, router.set_low_delay, settings().get("btLowDelay", True))   # (used from the next WirePlumber start)
        except Exception as e: log.warning("audio: %s", e)
    if AUDIO_ROUTE and shutil.which("pw-dump") and C("AUDIO_WATCH", "1") == "1":
        router.watch = hu_audio_route.PwWatch(log=log.info).start()        # PipeWire tells us what changes
    started, last_try, last_apply = time.monotonic(), 0.0, 0.0
    while True:
        w = router.watch
        if w:                                                              # wake on a change (or every few seconds for reconnecting)
            woke = await loop.run_in_executor(None, w.changed.wait, float(C("AUDIO_EVERY", "5")))
            if woke: w.changed.clear(); await asyncio.sleep(0.4)          # (a burst of changes: look once)
        else:
            woke = True; await asyncio.sleep(float(C("AUDIO_EVERY", "10")))
        try:
            if AUDIO_ROUTE and not _bt["busy"] and (woke or time.monotonic() - last_apply > 120):
                last_apply = time.monotonic(); await loop.run_in_executor(None, audio_apply)
        except Exception as e:
            log.warning("audio: %s", e)
        try: await phone_watch(loop)
        except Exception as e: log.warning("bluetooth: phone: %s", e)
        every = float(C("BT_RETRY_S", "30")) if time.monotonic() - started < 300 else 120
        s = settings()
        if shutil.which(C("BUSCTL", "busctl")) and s.get("btSpeakerAuto", True) and not _bt["busy"] and time.monotonic() - last_try >= every \
                and time.monotonic() - started < float(C("BT_RETRY_FOR", "900")) and not in_call():    # (after that: by hand)
            last_try = time.monotonic()
            try:
                devs = {d["address"]: d for d in await loop.run_in_executor(None, speakers.devices, True)}
                saved = [d["address"] for d in bt_saved(s)]
                if any(devs.get(a, {}).get("connected") for a in saved): continue          # one is playing: leave the radio to it
                for a in saved:
                    d = devs.get(a)
                    if not d or d["connected"] or a in _bt["user_off"] or _bt["busy"]: continue
                    _bt.update(busy="reconnecting", name=d["name"])
                    try:
                        await loop.run_in_executor(None, lambda: speakers.connect(a))
                        usage("bt_speaker", op="auto", ok=True); await loop.run_in_executor(None, audio_apply)
                    except Exception as e:
                        log.info("bluetooth: %s not reconnected (%s)", d["name"], hu_btspeaker.friendly(e))
                    finally:
                        _bt["busy"] = None
            except Exception as e:
                log.warning("bluetooth: %s", e)

async def contacts_api(request):
    if request.method == "GET" and request.match_info.get("what") == "book":
        return web.json_response(contacts.book())
    if request.method == "GET":
        busy = any(p.get("phase") in ("connecting", "downloading", "placing") and time.time() - p.get("at", 0) < 400
                   for p in contacts.progress.values())
        return web.json_response({"phones": contacts.status(), "progress": list(contacts.progress.values()), "busy": busy,
                                  "report": _contacts_report, "importing": _contacts_importing.is_set()})
    body = await request.json()
    if body.get("op") == "import":                     # Settings > Developer > Import contacts now
        if not _contacts_importing.is_set():
            _contacts_importing.set(); _contacts_report.clear()
            def run():
                try: _contacts_report.extend(contacts.force_import()); contacts_to_places()
                except Exception as e: _contacts_report.append({"ok": False, "key": "import_failed", "vars": {"phone": "", "error": str(e)[:200]}})
                finally: _contacts_importing.clear(); usage("contacts_import", ok=all(r["ok"] for r in _contacts_report))
            threading.Thread(target=run, daemon=True).start()
        return web.json_response({"ok": True, "started": True})
    if body.get("op") == "check":
        _contacts_report[:] = await asyncio.get_running_loop().run_in_executor(None, contacts.diagnose)
        return web.json_response({"ok": True, "report": _contacts_report})
    if body.get("op") == "forget":
        n = contacts.forget(body.get("address")); usage("contacts_forget", n=n)
        places.remove_contacts(body.get("address")); _contacts_in_places.clear()   # out of the address book too
        return web.json_response({"ok": True, "forgotten": n})
    raise web.HTTPBadRequest(text="unknown op")

async def contact_names_api(request):
    """Settings > Track mode > Emergency contacts: the names in the phone's contacts (from memory: numbers aren't kept)."""
    names = sorted({n for _, idx in list(contacts.numbers.values()) for ns in idx.values() for n in ns}, key=str.lower)
    return web.json_response({"names": names})

async def places_api(request):
    if request.method == "GET":
        return web.json_response(places.summary())
    b = await request.json(); op = b.get("op")
    try:
        if op == "save":
            p = places.save(b.get("label", "favorite"), b.get("name", ""), b.get("lnglat"), b.get("sub", ""))
            usage("place_saved", label=p["label"])
        elif op == "remove": places.remove(str(b.get("id", "")))
        elif op == "fav_contact":                         # starred in the Address book (at most 3)
            p = places.favorite_contact(b.get("src", ""), b.get("name", ""), b.get("ctype", ""), b.get("sub", ""), b.get("lnglat"), b.get("phone", ""))
            usage("fav_contact", n=len(places.fav_contacts()))
        elif op == "rename": places.rename(str(b.get("id", "")), str(b.get("name", "")))
        elif op in ("route", "arrive"): places.record(op, b.get("lnglat"), b.get("name", ""))
        elif op == "clear_history": places.clear_history(); usage("place_history_cleared")
        else: return web.json_response({"ok": False, "error": "unknown op"}, status=400)
    except ValueError as e:
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    return web.json_response({"ok": True, **places.summary()})

async def parked_watch():
    """Where the car starts from = where it was parked: remembered so places you stop at often (even
    without using the map to get there) are offered for saving. One record per start."""
    end = time.monotonic() + 600
    while time.monotonic() < end:
        f = gps.fix
        if f.get("mode", 0) >= 2 and f.get("lat") is not None and (f.get("speed") or 0) < 2:
            places.record("parked", [f["lon"], f["lat"]]); return
        await asyncio.sleep(5)

async def favorites_api(request):
    p = USER_DIR / "favorites.json"
    if request.method == "GET":
        return web.json_response(read_json(p, []))
    favs = await request.json()
    write_json(p, favs[:50]); usage("favorites_saved", n=len(favs))
    return web.json_response({"ok": True})

async def log_api(request):
    body = await request.json()
    events = body if isinstance(body, list) else [body]
    for e in events[:50]:
        if isinstance(e, dict) and "event" in e:
            if e.get("event") == "route_end": TRAFFIC.end_route()
            usage(str(e.pop("event"))[:40], **{k: e[k] for k in list(e)[:12]})
    return web.json_response({"ok": True})

async def status(request):
    man = read_json(MAPS_DIR / "manifest.json", {})
    st = read_json(STATE_FILE, {})
    return web.json_response({
        "maps": {"basemap": (MAPS_DIR / "basemap.pmtiles").exists(), "routing": ROUTING_TAR.exists(), "search": SEARCH_DB.exists(),
                 "landcover": LANDCOVER_FILE.exists(), **man,
                 "routingPrep": read_json(ROUTING_STATUS, {}) if ROUTING_TAR.exists() else {}},
        "gps": {**gps.info(), "plugged": usb_gps_plugged(C("SYS_USB", "/sys/bus/usb/devices")),
                "setup": gps_setup()}, "power": st, "radio": radio.status(), "sources": sources(), "theme": settings().get("theme"),
        "vehicle": C("VEHICLE_NAME", ""), "fuel": FUEL_TYPE, "night": night_now()[0], "mapShade": map_shade(), "version": VERSION,
        "dayNight": settings().get("dayNight", False), "contactsSync": contacts_sync_now(), "uploads": _up["waiting"],
        "audio": {"lead": round(router.lead, 2) if AUDIO_ROUTE else 0, "bt": _bt["route"].get("bt", [])}})

def contacts_sync_now():
    """The contact import running now (or just finished), for the map's progress chip."""
    now = time.time()
    act = [p for p in contacts.progress.values() if (p.get("phase") in ("connecting", "downloading", "placing") and now - p.get("at", 0) < 400)
           or (p.get("phase") in ("done", "error") and now - p.get("at", 0) < 8)]
    return act[0] if act else None


# ---------------------------------------------------------------- maps update + log summary
async def maps_update(request):
    r = subprocess.run(["sudo", "-n", "systemctl", "start", "--no-block", "headunit-update-maps.service"], capture_output=True, text=True)
    usage("maps_update_request", ok=r.returncode == 0)
    if r.returncode != 0:
        return web.json_response({"ok": False, "message": "Couldn't start the updater: " + (r.stderr.strip()[-160:] or "unknown error")})
    return web.json_response({"ok": True, "message": "Map update started. It keeps going in the background."})

async def maps_update_status(request):
    """Progress for Settings > Maps (written by hu-update-maps.sh / hu-maps-progress.py), plus whether the
    updater is still running, so a download cut off by a reboot shows as stopped, not stuck at 87%."""
    st = read_json(MAPS_DIR / "update-status.json", {"message": ""})
    r = await asyncio.create_subprocess_exec("systemctl", "is-active", "headunit-update-maps.service", "headunit-maps-firstrun.service",
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await r.communicate()
    st["running"] = any(x in ("active", "activating", "reloading") for x in out.decode().split())
    return web.json_response(st)

# ---------------------------------------------------------------- region & language, developer tools
SYSTEM_HELPER = "/opt/headunit/bin/hu-system.sh"

def run_helper(*args, timeout=180, input=None):
    """Run the root helper through sudo (allowed in /etc/sudoers.d/headunit). Returns its JSON. `input`
    goes in on stdin (a Wi-Fi password: never an argument, sudo logs those)."""
    try:
        r = subprocess.run(["sudo", "-n", SYSTEM_HELPER, *args], capture_output=True, text=True, timeout=timeout, input=input)
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"ok": False, "error": (r.stderr.strip() or "no answer")[-160:]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}

# ---------------------------------------------------------------- Settings > Developer > Wi-Fi
_wifi = {"busy": None, "last": None}
async def wifi_api(request):
    """GET: connected to what (?scan=1: and the networks around). POST {op: connect, ssid, password,
    hidden} / {op: forget, name}. Passwords go to the helper on stdin and are never logged."""
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        st = await loop.run_in_executor(None, lambda: run_helper("wifi", "status", timeout=20))
        out = {"status": st, "busy": _wifi["busy"], "last": _wifi["last"]}
        if request.query.get("scan") == "1":
            out.update(await loop.run_in_executor(None, lambda: run_helper("wifi", "scan", timeout=60)))
        return web.json_response(out)
    body = await request.json(); op = body.get("op")
    if _wifi["busy"]: return web.json_response({"ok": False, "error": "busy"})
    if op == "connect":
        ssid = str(body.get("ssid") or "")[:64]
        req = json.dumps({"ssid": ssid, "password": str(body.get("password") or ""), "hidden": bool(body.get("hidden"))})
        _wifi.update(busy="connecting", last=None)
        try: r = await loop.run_in_executor(None, lambda: run_helper("wifi", "connect", timeout=120, input=req))
        finally: _wifi["busy"] = None
        _wifi["last"] = {"ssid": ssid, "ok": bool(r.get("ok")), "error": r.get("error"), "at": time.time()}
        usage("wifi_connect", ok=bool(r.get("ok")), error=r.get("error"))
        return web.json_response({k: v for k, v in r.items() if k != "detail"} | ({"detail": r["detail"]} if r.get("detail") and "psk" not in r["detail"].lower() else {}))
    if op == "forget":
        r = await loop.run_in_executor(None, lambda: run_helper("wifi", "forget", str(body.get("name") or "")[:64], timeout=30))
        usage("wifi_forget", ok=bool(r.get("ok"))); return web.json_response(r)
    return web.json_response({"ok": False, "error": "bad_request"}, status=400)

def countries():
    out = []
    try:
        for line in Path("/usr/share/zoneinfo/iso3166.tab").read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                code, name = line.split("\t", 1); out.append({"code": code, "name": name})
    except OSError:
        out = [{"code": "US", "name": "United States"}]
    return sorted(out, key=lambda c: (c["code"] != "US", c["name"]))

US_ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Phoenix", "America/Los_Angeles",
            "America/Anchorage", "Pacific/Honolulu", "America/Puerto_Rico"]
def timezones():
    zones = set()
    try:
        for line in Path("/usr/share/zoneinfo/tzdata.zi").read_text().splitlines():
            if line.startswith("Z "): zones.add(line.split()[1])
            elif line.startswith("L "): zones.add(line.split()[2])
    except OSError:
        pass
    zones = sorted(z for z in zones if "/" in z and not z.startswith(("Etc/", "SystemV/", "US/", "posix", "right")))
    return US_ZONES + [z for z in zones if z not in US_ZONES]

def addresses():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout.split()
        return [a for a in out if ":" not in a] or out
    except Exception:
        return []

async def system_api(request):
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        st = await loop.run_in_executor(None, run_helper, "status")
        return web.json_response({**st, "language": settings().get("language", "en"), "countries": countries(),
                                  "timezones": timezones(), "hostname": os.uname().nodename, "addresses": addresses(),
                                  "version": VERSION})
    body = await request.json()
    out = {"ok": True}
    if "rotate" in body:                                  # Settings > Display > Screen rotation
        try: deg = int(body["rotate"])
        except (TypeError, ValueError): deg = -1
        if deg not in (0, 90, 180, 270): return web.json_response({"ok": False, "error": "use 0, 90, 180 or 270"})
        r = await loop.run_in_executor(None, run_helper, "rotate", str(deg))
        usage("system_set", key="rotate", ok=bool(r.get("ok")), deg=deg)
        if not r.get("ok"): return web.json_response(r)
        if r.get("restart"): return web.json_response({"ok": True, "restart": True})   # the DSI screen turns at the next start
        r2 = await loop.run_in_executor(None, rotate_now, deg)
        return web.json_response({"ok": True, **r2})
    for key in ("country", "timezone", "language", "ssh"):
        if key not in body: continue
        val = str(body[key])
        if key == "language":
            if val not in LANGS: return web.json_response({"ok": False, "error": "unknown language"})
            s = settings(); s["language"] = val; write_json(USER_DIR / "settings.json", s)   # the apps switch right away
            # The system locale (desktop, Hudiy) changes in the background; it needs locale files built first.
            loop.run_in_executor(None, run_helper, "language", val)
            usage("language", lang=val); out["restart"] = True; continue
        if key == "ssh": val = "on" if body[key] in (True, "on", 1) else "off"
        r = await loop.run_in_executor(None, run_helper, key, val)
        usage("system_set", key=key, ok=bool(r.get("ok")))
        if not r.get("ok"): return web.json_response(r)
    return web.json_response(out)

def rotate_now(deg):
    """Turn the running desktop's screen now (the setting itself is kept by hu-system.sh rotate). Touch
    turns with it: labwc maps it to the screen (setup.d/20-display.sh)."""
    env = session_env(); t = {0: "normal", 90: "90", 180: "180", 270: "270"}[deg]
    try:
        outs = json.loads(subprocess.run(["wlr-randr", "--json"], env=env, capture_output=True, text=True, timeout=10).stdout or "[]")
        done = []
        for o in outs:
            if o.get("enabled"):
                subprocess.run(["wlr-randr", "--output", o["name"], "--transform", t], env=env, capture_output=True, timeout=10)
                done.append(o["name"])
        labwc_reconfigure(env)                            # touch turns with it (the new calibration matrix)
        return {"rotated": done}
    except Exception as e:
        return {"rotated": [], "note": str(e)[:160]}

def labwc_reconfigure(env=None):
    """labwc reads rc.xml again - and applies a new touch calibration matrix at once."""
    try: subprocess.run(["labwc", "--reconfigure"], env=env or session_env(), capture_output=True, timeout=10)
    except Exception as e: log.warning("labwc --reconfigure: %s", e)

# ---------------------------------------------------------------- touch test (Settings > Developer)
import hu_touch
LABWC_RC = Path(C("LABWC_RC", str(Path.home() / ".config/labwc/rc.xml")))
TOUCH_TEST = USER_DIR / "touch-test.json"

async def touch_api(request):
    """GET: the touch devices, the calibration in use and the last test. POST {points, width, height}:
    where the taps were meant to go and where they landed -> what's wrong and the fixed calibration
    (bin/hu_touch.py); POST {apply: [six numbers] | "reset"}: keep it (hu-system.sh touch), labwc
    reads it at once. Results go to the diagnostics (touch-test.json) - positions on the screen only."""
    loop = asyncio.get_running_loop()
    if request.method == "GET":
        return web.json_response({"matrix": hu_touch.current_matrix(LABWC_RC), "devices": hu_touch.input_devices(),
                                  "last": read_json(TOUCH_TEST, None)})
    body = await request.json()
    if "apply" in body:
        m = None if body["apply"] == "reset" else hu_touch.parse(",".join(str(x) for x in body["apply"]) if isinstance(body["apply"], list) else body["apply"])
        if body["apply"] != "reset" and not m: return web.json_response({"ok": False, "error": "six numbers"})
        r = await loop.run_in_executor(None, run_helper, "touch", "reset" if m is None else hu_touch.fmt(m, ","))
        usage("touch_fix", ok=bool(r.get("ok")), reset=m is None)
        if not r.get("ok"): return web.json_response(r)
        await loop.run_in_executor(None, labwc_reconfigure)
        t = read_json(TOUCH_TEST, {}) or {}; t["applied"] = {"at": int(time.time()), "matrix": m or "reset"}; write_json(TOUCH_TEST, t)
        return web.json_response({"ok": True, "matrix": hu_touch.current_matrix(LABWC_RC)})
    w, h = int(body.get("width") or 1280), int(body.get("height") or 400)
    res = hu_touch.analyse(body.get("points") or [], hu_touch.current_matrix(LABWC_RC), w, h)
    write_json(TOUCH_TEST, {"at": int(time.time()), "screen": [w, h], **res,
                            "points": [{k: round(p[k], 3) for k in ("tx", "ty", "ox", "oy") if isinstance(p.get(k), (int, float))} for p in body.get("points") or []][:12],
                            "devices": hu_touch.input_devices()})
    usage("touch_test", verdict=res.get("verdict"), miss=res.get("miss_px"), taps=res.get("taps"))
    return web.json_response(res)

def session_env():
    """Environment for starting a window in the head unit's desktop session (labwc)."""
    env = dict(os.environ)
    run = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    env["XDG_RUNTIME_DIR"] = str(run)
    if not env.get("WAYLAND_DISPLAY"):
        socks = sorted(p.name for p in run.glob("wayland-[0-9]") if p.is_socket())
        env["WAYLAND_DISPLAY"] = socks[0] if socks else "wayland-0"
    return env

async def dev_api(request):
    action = request.match_info["action"]
    if action == "terminal":
        term = shutil.which("lxterminal") or shutil.which("x-terminal-emulator")
        if not term: return web.json_response({"ok": False, "error": "no terminal program installed"})
        subprocess.Popen([term, "--working-directory=" + str(Path.home())] if term.endswith("lxterminal") else [term],
                         env=session_env(), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        usage("dev_terminal"); return web.json_response({"ok": True})
    if action == "keyboard":   # Raspberry Pi OS's on-screen keyboard (squeekboard)
        r = subprocess.run(["busctl", "call", "--user", "sm.puri.OSK0", "/sm/puri/OSK0", "sm.puri.OSK0", "SetVisible", "b", "true"],
                           env=session_env(), capture_output=True, text=True, timeout=5)
        return web.json_response({"ok": r.returncode == 0, "error": r.stderr.strip()[-160:]})
    if action == "reboot":     # Settings > Developer > Restart: the usage log and settings flushed first
        usage("dev_reboot"); hu_safe.flush()
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: run_helper("reboot", timeout=30))
        return web.json_response({"ok": bool(r.get("ok")), "error": r.get("error")})
    return web.json_response({"ok": False, "error": "unknown action"}, status=404)

# ---------------------------------------------------------------- software updates (bin/hu-update.py)
UPDATE_DIR = Path("/var/lib/headunit/update")

async def update_status(request):
    st = read_json(UPDATE_DIR / "status.json", {})
    st["version"] = VERSION
    st["pending"] = read_json(UPDATE_DIR / "state.json", {}).get("pending")
    st["enabled"] = C("UPDATES", "1") != "0"
    st["older"] = older_versions()
    return web.json_response(st)

RELEASES_DIR = Path("/opt/headunit-releases")
VER_RE = re.compile(r"^\d+\.\d+\.\d+$")
def older_versions():
    """Earlier versions still kept on the head unit, which Settings > Updates can go back to."""
    vt = lambda v: tuple(int(x) for x in v.split("."))
    if not VER_RE.match(VERSION): return []
    out = []
    for p in RELEASES_DIR.iterdir() if RELEASES_DIR.exists() else []:
        if p.is_dir() and VER_RE.match(p.name) and vt(p.name) < vt(VERSION) and (p / "VERSION").exists() and (p / "setup.sh").exists():
            out.append(p.name)
    return sorted(out, key=vt, reverse=True)

async def update_goback(request):
    v = (await request.json()).get("version", "")
    if v not in older_versions():
        return web.json_response({"ok": False, "message": f"Version {v} isn't on this head unit"}, status=400)
    r = subprocess.run(["sudo", "-n", "systemctl", "start", "--no-block", f"headunit-update-goback@{v}.service"], capture_output=True, text=True)
    usage("update_goback", version=v, ok=r.returncode == 0)
    if r.returncode != 0:
        return web.json_response({"ok": False, "message": "Couldn't start: " + (r.stderr.strip()[-160:] or "unknown error")})
    return web.json_response({"ok": True, "message": f"Going back to version {v}. The head unit restarts in a minute or two."})

async def update_check(request):
    r = subprocess.run(["sudo", "-n", "systemctl", "start", "--no-block", "headunit-update-now.service"], capture_output=True, text=True)
    usage("update_check_request", ok=r.returncode == 0)
    if r.returncode != 0:
        return web.json_response({"ok": False, "message": "Couldn't start the update check: " + (r.stderr.strip()[-160:] or "unknown error")})
    return web.json_response({"ok": True, "message": "Checking for updates…"})

async def display_status(request):
    st = read_json(USER_DIR / "display-status.json", {})
    if "night" not in st:                                    # (the dimmer's own verdict, when it has given one)
        st["night"], st["from"] = night_now()
    st["settings"] = {**DEFAULT_SETTINGS["display"], **settings().get("display", {})}
    return web.json_response(st)

async def logs_summary(request):
    files = sorted(LOG_DIR.glob("*.jsonl"))
    events = 0
    for f in files[-30:]:
        with open(f, "rb") as fh:
            events += sum(1 for _ in fh)
    return web.json_response({"days": len(files), "events": events, "bytes": sum(f.stat().st_size for f in files)})

async def export_watch(app):
    """Copy usage logs to a USB stick labeled HUEXPORT (mounted read-write by the udev rule)."""
    done = set()
    while True:
        for d in MEDIA_ROOT.glob("HUEXPORT*") if MEDIA_ROOT.exists() else []:
            if os.path.ismount(d) and str(d) not in done:
                dest = d / "headunit-logs" / (C("VEHICLE_ID", "car") + time.strftime("-%Y%m%d-%H%M"))
                try:
                    dest.mkdir(parents=True, exist_ok=True)
                    for f in LOG_DIR.glob("*.jsonl"): shutil.copy2(f, dest / f.name)
                    for f in (USER_DIR / "settings.json", MAPS_DIR / "manifest.json"):
                        if f.exists(): shutil.copy2(f, dest / f.name)
                    for b in diag_list()[:3]:                # the newest diagnostics bundles too
                        shutil.copy2(DIAG_DIR / b["name"], dest / b["name"])
                    tdir = d / "headunit-track"                 # every track session (tools/get-track.sh --usb reads them)
                    for f in sorted(TRACKS.export_dir.glob("track-*.tar.gz")) if TRACKS.export_dir.exists() else []:
                        tdir.mkdir(parents=True, exist_ok=True)
                        if not (tdir / f.name).exists(): shutil.copy2(f, tdir / f.name)
                    subprocess.run(["sync"]); usage("logs_exported", to=str(dest))
                except Exception as e:
                    usage("logs_export_failed", err=str(e)[:200])
                done.add(str(d))
        done = {x for x in done if os.path.ismount(x)}
        await asyncio.sleep(5)

# ---------------------------------------------------------------- app
@web.middleware
async def nocache(request, handler):
    """Caching that's quick and can't mix versions: /api never cached; screen files with ?v=<version>
    (every script through the import map, every css/js in the pages) kept for good - a new version has
    new addresses - so the map opens without re-reading and re-compiling 1.6 MB of map code each time;
    other /apps files (styles, sprites, fonts, the pages themselves) checked with the bridge each time,
    which answers "not modified" when they haven't changed."""
    resp = await handler(request)
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    elif request.path.startswith("/apps/"):
        if request.query.get("v") == VERSION and resp.status == 200 and not request.path.endswith(".html"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif request.path.endswith(".html"):
            resp.headers["Cache-Control"] = "no-store"
        else:
            resp.headers["Cache-Control"] = "no-cache"
    return resp

async def index(request):
    raise web.HTTPFound("/apps/nav/index.html")

# Every app page is sent with its scripts and styles addressed by version (nav.js?v=1.2.12) plus an
# import map that does the same for every module they import. A web view can then never mix in a copy
# of a file it kept from an older version (that showed up as nav.app_map labels and dead buttons).
_pages = {}
_ASSET_RE = re.compile(r'(\s(?:src|href)=")(?!https?:|/|data:|#)([^"?#]+\.(?:m?js|css))(")')
def _importmap():
    files = sorted(p for p in APP_DIR.rglob("*") if p.suffix in (".js", ".mjs") and p.is_file())
    imports = {"/apps/" + p.relative_to(APP_DIR).as_posix(): "/apps/" + p.relative_to(APP_DIR).as_posix() + "?v=" + VERSION
               for p in files}
    return '<script type="importmap">' + json.dumps({"imports": imports}) + "</script>"

async def app_page(request):
    rel = request.match_info["path"]
    f = (APP_DIR / rel).resolve()
    if not str(f).startswith(str(APP_DIR.resolve()) + os.sep) or not f.is_file():
        raise web.HTTPNotFound()
    html = _pages.get(rel)
    if html is None:
        html = f.read_text(encoding="utf-8")
        html = _ASSET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}?v={VERSION}{m.group(3)}", html)
        im = _importmap()
        html = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + im, html, count=1) if "<head" in html else im + html
        _pages[rel] = html
    return web.Response(text=html, content_type="text/html")

def hudiy_hotspot_guard():
    """Hudiy turns its own Wi-Fi hotspot on by default, which stops the Pi joining home Wi-Fi / the phone
    hotspot (needed for updates). With PI_WIFI=client, switch it back off in Hudiy's config; Hudiy reads
    it the next time it starts. hu-hudiy-config.py does the edit (and keeps the Drive menu)."""
    if C("PI_WIFI", "client") != "client":
        return
    cfg = read_json(Path.home() / ".hudiy" / "share" / "config" / "main_configuration.json", None)
    def on(o):
        if isinstance(o, dict):
            return any((k == "hotspot" and isinstance(v, dict) and v.get("enabled")) or on(v) for k, v in o.items())
        return False
    if cfg and on(cfg):
        r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "hu-hudiy-config.py")], capture_output=True, text=True)
        usage("hudiy_hotspot_off", ok=r.returncode == 0)

async def on_start(app):
    voices.play_cmd = narrator_cmd()                    # (the Narrator level from the first prompt, before the sound routing starts)
    app["clock"] = asyncio.create_task(clock_watch())
    app["gps"] = asyncio.create_task(gps.run())
    app["gpslog"] = asyncio.create_task(gps_log())
    app["templog"] = asyncio.create_task(temp_log())
    app["media"] = asyncio.create_task(media_watch(app))
    app["export"] = asyncio.create_task(export_watch(app))
    app["daynight"] = asyncio.create_task(day_night_watch())
    app["traffic"] = asyncio.create_task(traffic_watch())
    app["voices"] = asyncio.create_task(voice_watch())
    app["listen"] = asyncio.create_task(listen_watch())
    app["parked"] = asyncio.create_task(parked_watch())
    app["contacts"] = asyncio.create_task(contacts_watch())
    app["bt_speaker"] = asyncio.create_task(bt_speaker_watch())
    app["routing"] = asyncio.create_task(routing_watch())
    app["search_geo"] = asyncio.create_task(search_geo_watch())
    app["diag"] = asyncio.create_task(diag_watch())
    app["diag_upload"] = asyncio.create_task(diag_upload_watch())
    app["track"] = asyncio.create_task(track_watch())
    try: TRACKS.recover()                              # (a session a power cut left open: exported with what it has)
    except Exception as e: log.warning("track sessions: %s", e)
    app["cameras"] = asyncio.create_task(cameras_watch())
    try: hu_boot.mark("bridge")                     # start-up timeline (Settings > Developer)
    except Exception: pass
    async def later():                               # ZIP centres for older search data: after the map is up
        await map_up(120); ZIPS.get(); FUEL.ensure()
        s = settings()                               # the voice's greetings / rerouting / arrived lines, ready ahead of time
        if s.get("voice", True): voices.prepare_lines(s.get("voicePack", "standard"), s.get("language", "en"), voice_for(s.get("language", "en")))
        if str(s.get("voicePack", "")).endswith("-hd"):   # the HD voices are gone (1.2.38): back to the same personality
            s["voicePack"] = s["voicePack"][:-3]; write_json(USER_DIR / "settings.json", s)
        await asyncio.get_running_loop().run_in_executor(None, voices.tidy)
        voice_preload()                              # and its most common lines, kept (once per voice)
    app["zips"] = asyncio.create_task(later())
    usage("bridge_start", vehicle=C("VEHICLE_ID", ""))
    if _clk["ok"] and _clk["how"]: usage("clock_ok", how=_clk["how"], at_start=True)    # (right before the bridge started: how)
    asyncio.get_running_loop().run_in_executor(None, hudiy_hotspot_guard)
    if C("PHONE_LINK", "1") == "1":
        try: start_phone_link()
        except Exception as e: log.warning("phone link off: %s", e)

# ---------------------------------------------------------------- phone (CarPlay / Android Auto through Hudiy)
phone = None
phone_link_up = lambda: False
def start_phone_link():
    """Listen to Hudiy for the phone's next turn, now playing and calls, and keep the offline map in front
    when a phone connects (Settings > Driving > When a phone connects). See bin/hu_phone.py."""
    global phone
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import hu_hudiy_api as H
    from hu_phone import PhoneState
    link = None
    def dispatch(action):
        return bool(link and link.action(action))
    global phone_link_up
    phone_link_up = lambda: link is not None and link.ready
    phone = PhoneState(dispatch, lambda: "carplay" if settings().get("phoneScreen") == "carplay" else "map", log=log,
                       caller=contacts.caller, call_screen=lambda: "hudiy" if settings().get("callScreen") == "hudiy" else "map")
    duck = C("DUCK_AUDIO", "1") == "1"
    link = H.HudiyLink("headunit-phone", port=H.api_port(), on_message=phone.handle,
                       subscriptions=[H.SUB_PROJECTION, H.SUB_MEDIA, H.SUB_NAVIGATION, H.SUB_PHONE, H.SUB_CURRENT_MENU_ACTION],
                       audio_focus=("headunit-voice", H.CATEGORY_COMMUNICATION, 100) if duck else None)
    if duck:                                     # voice prompts lower the music / CarPlay audio while they play
        voices.on_speak_start, voices.on_speak_end = link.duck, link.release

async def phone_api(request):
    what = request.match_info.get("what", "")
    if phone is None:
        return web.json_response({"connected": False, "error": "hudiy_link_off"})
    if request.method == "GET":
        if what in ("icon", "cover"):
            data, typ = phone.image(what)
            if not data: raise web.HTTPNotFound()
            return web.Response(body=data, content_type=typ, headers={"Cache-Control": "max-age=3600"})
        st = phone.status()
        if TRACK["on"] and (st.get("call") or {}).get("state"): st["call"]["emergency"] = track_emergency(st["call"])
        return web.json_response({**st, "track": TRACK["on"]})
    if what == "show":
        usage("phone_show", source=phone.show_phone()); return web.json_response({"ok": True})
    if what in ("toggle", "next", "previous"):
        return web.json_response({"ok": phone.media_key(what)})
    if what in ("answer", "end", "open"):                    # the call bubble on the map
        ok = phone.call_action(what); usage("call_" + what, ok=ok); return web.json_response({"ok": ok})
    raise web.HTTPNotFound()

HUDIY_ACTIONS = {"go_home", "go_back", "hu_navigation"}
async def hudiy_action_api(request):
    """Settings' Back to map / Exit: ask Hudiy to go home (the map when Start on the map is on)."""
    action = (await request.json()).get("action")
    if action not in HUDIY_ACTIONS:
        raise web.HTTPBadRequest(text="unknown action")
    if phone is not None and phone_link_up():
        ok = phone.dispatch(action)
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import hu_hudiy_api as H
        ok = await asyncio.get_running_loop().run_in_executor(
            None, lambda: H.send_once("headunit-settings", [(H.DISPATCH_ACTION, H.dispatch_action(action))], port=H.api_port()))
    usage("hudiy_action", action=action, ok=ok)
    return web.json_response({"ok": bool(ok)})

async def on_stop(app):
    await radio.stop()
    router.stop()
    hu_safe.flush()

def make_app():
    app = web.Application(middlewares=[nocache], client_max_size=2 * 1024 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/phone", phone_api)
    app.router.add_get("/api/sun", sun_api)
    app.router.add_get("/api/traffic", traffic_api)
    app.router.add_post("/api/traffic", traffic_api)
    app.router.add_route("*", "/api/voices", voices_api)
    app.router.add_route("*", "/api/voices/{what}", voices_api)
    app.router.add_post("/api/hudiy/action", hudiy_action_api)
    app.router.add_route("*", "/api/phone/{what}", phone_api)
    app.router.add_get("/api/gps/stream", gps_stream)
    app.router.add_post("/api/route", route)
    app.router.add_post("/api/route/options", route_options)
    app.router.add_post("/api/match", match)
    app.router.add_route("*", "/api/mixer", mixer_api)
    app.router.add_get("/api/touch", touch_api); app.router.add_post("/api/touch", touch_api)
    app.router.add_get("/api/search", search)
    app.router.add_route("*", "/api/fuel", fuel_api)
    app.router.add_route("*", "/api/cameras", cameras_api)
    app.router.add_get("/api/music/{action}", music)
    app.router.add_post("/api/music/control", music_control)
    app.router.add_route("*", "/api/radio/{action}", radio_api)
    app.router.add_post("/api/say", say)
    app.router.add_post("/api/say/prepare", say_prepare)
    app.router.add_route("*", "/api/listen", listen_api)
    app.router.add_route("*", "/api/track", track_api)
    app.router.add_get("/api/track/{what:place/[A-Za-z0-9._-]+}", track_api)
    app.router.add_get("/api/contacts/names", contact_names_api)
    app.router.add_post("/api/listen/{what}", listen_api)
    app.router.add_route("*", "/api/settings", settings_api)
    app.router.add_route("*", "/api/favorites", favorites_api)
    app.router.add_route("*", "/api/places", places_api)
    app.router.add_route("*", "/api/contacts", contacts_api)
    app.router.add_route("*", "/api/bt-speaker", bt_speaker_api)
    app.router.add_get("/api/audio/mics", mics_api)
    app.router.add_route("*", "/api/wifi", wifi_api)
    app.router.add_route("*", "/api/boot", boot_api)
    app.router.add_route("*", "/api/diag", diag_api)
    app.router.add_get("/api/diag/{name}", diag_api)
    app.router.add_route("*", "/api/uploads", uploads_api)
    app.router.add_get("/api/contacts/{what}", contacts_api)
    app.router.add_post("/api/log", log_api)
    app.router.add_post("/api/maps/update", maps_update)
    app.router.add_get("/api/maps/update-status", maps_update_status)
    app.router.add_get("/api/logs/summary", logs_summary)
    app.router.add_get("/api/display/status", display_status)
    app.router.add_get("/api/update/status", update_status)
    app.router.add_route("*", "/api/system", system_api)
    app.router.add_post("/api/dev/{action}", dev_api)
    app.router.add_post("/api/update/check", update_check)
    app.router.add_post("/api/update/goback", update_goback)
    app.router.add_get(r"/apps/{path:[A-Za-z0-9_/.-]+\.html}", app_page)     # before the static files
    app.router.add_static("/apps", APP_DIR, follow_symlinks=False)
    MAPS_DIR.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/maps", MAPS_DIR, follow_symlinks=True)
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app

if __name__ == "__main__":
    web.run_app(make_app(), host=C("BRIDGE_HOST", "127.0.0.1"), port=PORT, access_log=None)
