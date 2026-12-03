"""The cooling fan (bin/hu-fan.py, setup.d/47-fan.sh): 30 % (always moving the air) up to 50 C, faster to
100 % at 70 C, no hunting; 25 kHz on the Pi's PWM hardware (sysfs, a stand-in here); the tach read back and
a fan that doesn't spin reported; setup loads the pwm overlay for GPIO19 once, FAN=0 removes it."""
import importlib.util, json, subprocess, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("hufan", ROOT / "bin/hu-fan.py"); F = importlib.util.module_from_spec(spec); spec.loader.exec_module(F)
T = Path(tempfile.mkdtemp())
assert [F.curve(t) for t in (30, 50, 55, 60, 69, 70, 85, None)] == [30, 30, 48, 65, 96, 100, 100, 50]
print("1) 30 % up to 50 C (air always moving), straight up to 100 % at 70 C; no temperature yet: 50 %")

chip = T / "pwm" / "pwmchip0"; chip.mkdir(parents=True); (chip / "export").write_text("")
ch = chip / "pwm1"; ch.mkdir()
for f in ("enable", "period", "duty_cycle", "polarity"): (ch / f).write_text("")
p = F.PWM(1, root=str(T / "pwm"))
assert (ch / "period").read_text() == "40000" and (ch / "enable").read_text() == "1", "25 kHz, on"
p.set(30); assert (ch / "duty_cycle").read_text() == "12000"
print("2) the Pi's PWM channel 1 (GPIO19) at 25 kHz through sysfs")

class Tach:
    def __init__(s, seq): s.seq = list(seq); s.seen = True
    def rpm(s): return s.seq.pop(0)
class Clock:
    t = 0.0
    def __call__(s): return s.t
duties, clock = [], Clock()
class P:
    def set(s, d): duties.append(d)
temps = iter([40, 41, 52, 52.5, 75, 75] + [45] * 20)
st = T / "fan.json"
def sleep(s): clock.t += s
F.run({}, P(), Tach([900] * 6 + [0] * 20), temp=lambda: next(temps), sleep=sleep, clock=clock, status=str(st), loops=6)
assert duties == [30, 37, 100], duties                  # (41 C: no change; 52 -> 37; 52.5 -> 39: under 3 % - kept; 75 -> 100)
s = json.loads(st.read_text()); assert s["duty"] == 100 and s["rpm"] == 900 and s["ok"] is True
t2 = Tach([0] * 20); t2.seen = True                    # (a fan that turned before)
F.run({}, P(), t2, temp=lambda: next(temps), sleep=sleep, clock=clock, status=str(st), loops=15)
s = json.loads(st.read_text()); assert s["ok"] is False and "not spinning" in s["why"], s
t3 = Tach([0] * 20); t3.seen = False                   # no fan wired at all: said so, not an alarm
F.run({}, P(), t3, temp=lambda: 45, sleep=sleep, clock=clock, status=str(st), loops=15)
s = json.loads(st.read_text()); assert s["ok"] is None and "no fan seen" in s["why"], s
print("3) small changes skipped; the tach read back; a fan that stops while asked to turn is reported")

boot = T / "boot"; boot.mkdir(); (boot / "config.txt").write_text("[all]\n")
lib = T / "lib"; lib.mkdir(); conf = T / "hu.conf"; conf.write_text("FAN=1\n")
common = (ROOT / "lib/common.sh").read_text().replace("BOOT_CFG=/boot/firmware/config.txt", f"BOOT_CFG={boot}/config.txt") \
    .replace("HU_LOG=/var/log/headunit-setup.log", f"HU_LOG={T}/setup.log").replace("HU_ROOT=/opt/headunit", f"HU_ROOT={ROOT}") \
    .replace("/etc/headunit/headunit.conf", str(conf))
(lib / "common.sh").write_text(common + f"\nexport HU_SYSROOT={T}/sys\nsystemctl() {{ echo \"$*\" >> {T}/sc.log; }}\n")
st_d = T / "setup.d"; st_d.mkdir(); (st_d / "47-fan.sh").write_text((ROOT / "setup.d/47-fan.sh").read_text())
for _ in range(2): subprocess.run(["bash", str(st_d / "47-fan.sh")], check=True, capture_output=True)
cfg = (boot / "config.txt").read_text()
assert cfg.count("dtoverlay=pwm,pin=19,func=2") == 1 and (T / "sys/etc/systemd/system/headunit-fan.service").exists(), cfg
assert "enable headunit-fan.service" in (T / "sc.log").read_text()
conf.write_text("FAN=0\n"); subprocess.run(["bash", str(st_d / "47-fan.sh")], check=True, capture_output=True)
assert "dtoverlay=pwm" not in (boot / "config.txt").read_text() and "disable --now headunit-fan.service" in (T / "sc.log").read_text()
conf.write_text("FAN=1\nFAN_GPIO=13\n"); subprocess.run(["bash", str(st_d / "47-fan.sh")], check=True, capture_output=True)
assert "dtoverlay=pwm,pin=13,func=4" in (boot / "config.txt").read_text()
assert "cooling fan" in (ROOT / "bin/hu-diag.sh").read_text() and "`47-fan`" in (ROOT / "README.md").read_text()
print("4) setup: the pwm overlay for the fan's pin once, the service on; FAN=0 takes both away")
print("fan: all tests passed")
