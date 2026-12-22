"""The usage log and a clock that's set after the start (no clock chip, no internet: the Pi starts from the
time it last shut down). Events wait in pending.jsonl until the clock is right - the receiver's own clock
(bin/hu-gps-time.py gps_rtc), a fix, internet time, or a jump of the clock against the Pi's running time -
then go to the right day with times worked out from the running time. Events from a start that never got
a right clock go in as they are, marked clock="unset". (1.2.70: a morning's first minutes were filed under
the evening before, at 20:43.)"""
import json, os, subprocess, sys, tempfile, threading, time as _time, types
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_safe
T = Path(tempfile.mkdtemp())
br = (ROOT / "bin/hu-bridge.py").read_text()
code = br[br.index("# ---------------------------------------------------------------- usage log"):br.index("# ---------------------------------------------------------------- GPS (gpsd)")]

class Clock:                                   # time.time() = the running time + an offset that can jump
    def __init__(self, off): self.off = off
    def monotonic(self): return _time.monotonic()
    def time(self): return _time.monotonic() + self.off
    def strftime(self, f, t=None): return _time.strftime(f, t) if t is not None else _time.strftime(f, _time.localtime(self.time()))
    def localtime(self, t=None): return _time.localtime(self.time() if t is None else t)
    def __getattr__(self, k): return getattr(_time, k)
LAST_NIGHT = _time.mktime((2026, 12, 3, 20, 43, 18, 0, 0, -1)); REAL = _time.mktime((2026, 12, 4, 7, 9, 0, 0, 0, -1))
ntp = {"v": "no"}
def fake_run(cmd, **kw): return types.SimpleNamespace(stdout=ntp["v"] + "\n", returncode=0)

def load(log_dir, clock, boot="aaaa1111", conf=None):
    conf = {"CLOCK_FILE": str(T / "clock.json"), "RTC_DEV": str(T / "no-rtc"), **(conf or {})}
    g = {"Path": Path, "json": json, "threading": threading, "time": clock, "hu_safe": hu_safe, "LOG_DIR": log_dir,
         "C": lambda k, d="": conf.get(k, d), "read_json": lambda p, d: json.loads(Path(p).read_text()) if Path(p).exists() else d,
         "subprocess": types.SimpleNamespace(run=fake_run, SubprocessError=subprocess.SubprocessError), "asyncio": None}
    real_read = Path.read_text
    Path.read_text = lambda self, *a, **k: boot + "-x\n" if str(self) == "/proc/sys/kernel/random/boot_id" else real_read(self, *a, **k)
    try: exec(code, g)
    finally: Path.read_text = real_read
    return g
def day(log_dir, d): return [json.loads(l) for l in hu_safe.read_lines(log_dir / f"{d}.jsonl")]

# 1) last night's time at the start: held; the receiver's own clock sets it -> today, at the real times
L = T / "u1"; L.mkdir(); clk = Clock(LAST_NIGHT - _time.monotonic())
g = load(L, clk)
assert not g["_clk"]["ok"]
g["usage"]("bridge_start"); g["usage"]("route_ok", miles=35.2)
assert (L / "pending.jsonl").exists() and not list(L.glob("2026-*.jsonl"))
clk.off = REAL - _time.monotonic()                                             # hu-gps-time.py set the clock
(T / "clock.json").write_text(json.dumps({"action": "waiting", "gps_rtc": {"action": "set", "off_s": 37542}}))
how = g["clock_known"](); assert how == "gps_clock", how
g["clock_settled"](how)
recs = day(L, "2026-12-04"); assert [r["event"] for r in recs] == ["bridge_start", "route_ok", "clock_ok"], recs
assert all(abs(r["t"] - REAL) < 5 for r in recs) and "mono" not in recs[0] and "boot" not in recs[0], recs
assert recs[-1]["how"] == "gps_clock" and recs[-1]["held"] == 2 and abs(recs[-1]["off_s"] - (REAL - LAST_NIGHT)) < 5, recs[-1]
assert not (L / "pending.jsonl").exists() and not (L / "2026-12-03.jsonl").exists()
g["usage"]("gps", mode=3); assert day(L, "2026-12-04")[-1]["event"] == "gps"
print("1) held while the clock says last night; moved to today at the real times when the GPS sets it")

# 2) how the clock is known: a clock chip, a fix, internet time, a jump; nothing yet
(T / "clock.json").unlink()
clk2 = Clock(LAST_NIGHT - _time.monotonic()); g = load(T, clk2); assert g["clock_known"]() is None
(T / "clock.json").write_text(json.dumps({"action": "set", "off_s": 37521})); assert g["clock_known"]() == "gps"
(T / "clock.json").write_text(json.dumps({"action": "none", "why": "already right"})); assert g["clock_known"]() == "gps"
(T / "clock.json").write_text(json.dumps({"action": "waiting", "gps_rtc": {"action": "none", "why": "1980"}})); assert g["clock_known"]() is None
ntp["v"] = "yes"; assert g["clock_known"]() == "internet"; ntp["v"] = "no"
clk2.off += 3600; assert g["clock_known"]() == "jump"
(T / "rtc0").write_text(""); chip = {"RTC_DEV": str(T / "rtc0"), "RTC_HCTOSYS": str(T / "hctosys")}
(T / "hctosys").write_text("1\n")
assert load(T, Clock(REAL - _time.monotonic()), conf=chip)["_clk"]["ok"], "the kernel set the clock from the chip at boot"
assert not load(T, Clock(0), conf=chip)["_clk"]["ok"], "a clock chip that lost its battery (year 2000)"
(T / "hctosys").write_text("0\n")
assert not load(T, Clock(LAST_NIGHT - _time.monotonic()), conf=chip)["_clk"]["ok"], \
    "a chip the kernel couldn't read: the time is the last shutdown's, not the chip's (1.2.88: 4.5 h behind, taken as right)"
(T / "hctosys").unlink()
assert not load(T, Clock(LAST_NIGHT - _time.monotonic()), conf=chip)["_clk"]["ok"], "no word from the kernel: not trusted"
(T / "clock.json").unlink()
print("2) right by: a working clock chip, the GPS (its own clock or a fix), internet time, a jump of the clock")

# 3) a power cut before the clock was set: at the next start those go in as they are, marked unset;
#    a bridge restart in the same start keeps its own waiting
L = T / "u3"; L.mkdir(); clk = Clock(LAST_NIGHT - _time.monotonic())
g = load(L, clk, boot="bbbb"); g["usage"]("bridge_start"); g["usage"]("tap", id="x")
g2 = load(L, clk, boot="bbbb"); assert len(hu_safe.read_lines(L / "pending.jsonl")) == 2, "same start: still waiting"
g3 = load(L, Clock(LAST_NIGHT + 600 - _time.monotonic()), boot="cccc")
old = day(L, "2026-12-03"); assert [r["event"] for r in old] == ["bridge_start", "tap"] and all(r["clock"] == "unset" for r in old), old
assert not (L / "pending.jsonl").exists()
# never set within CLOCK_WAIT: in as they are
g3["usage"]("boot"); g3["clock_settled"](None, unset=True)
assert day(L, "2026-12-03")[-1]["event"] == "boot" and day(L, "2026-12-03")[-1]["clock"] == "unset"
print("3) an earlier start's waiting events (power cut before the clock was set) go in marked clock=unset")

assert 'app["clock"] = asyncio.create_task(clock_watch())' in br and "if not _clk[\"ok\"] and not _clock.get(\"off\"): return s.get(\"theme\")" in br
assert 'usage("clock_ok", how=_clk["how"], at_start=True)' in br, "how the clock was set, also when it was right before the bridge started"
# waits at start-up go by the Pi's running time: the clock is set hours forward a few seconds into a start
for f, needle in [("bin/hu-update.py", "deadline = time.monotonic() + float(E(\"HU_VERIFY_SECONDS\""), ("bin/hu-gps-setup.py", "end = time.monotonic() + seconds"),
                  ("bin/hu-bridge.py", "end = time.monotonic() + limit"), ("bin/hu-preload.py", "deadline = time.monotonic()"),
                  ("bin/hu-hudiy-start.py", "time.monotonic() + wait"), ("bin/hu_hudiy_api.py", "deadline = time.monotonic() + timeout")]:
    assert needle in (ROOT / f).read_text(), (f, needle)
print("4) the bridge watches for the clock (and says how it was set); the day/night skins wait for it; start-up waits ignore the jump")
print("clock log: all tests passed")
