"""Power cuts without a shutdown (key-off with no CarPiHAT yet): settings files are written whole or not at
all (bin/hu_safe.py), the usage log reaches the SD card within seconds, the system flushes written data
within ~3 s and repairs its file system at the next start (setup.d/23-power-safe.sh), and the boot-time
diagnostics report goes onto the FAT boot partition in one quick copy."""
import os, re, stat, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_safe as S
T = Path(tempfile.mkdtemp())

# 1) write_atomic: flushed file + folder, permissions kept, nothing left behind, the old file kept on failure
synced = []
real_fsync = os.fsync
os.fsync = lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real_fsync(fd))[1]
p = T / "settings.json"
S.write_atomic(p, '{"a": 1}'); assert p.read_text() == '{"a": 1}' and synced == [False, True], synced
os.chmod(p, 0o640); S.write_atomic(p, b'{"a": 2}')
assert p.read_text() == '{"a": 2}' and stat.S_IMODE(p.stat().st_mode) == 0o640, "keeps its permissions"
link = T / "link.json"; link.symlink_to(p); S.write_atomic(link, "x"); assert link.is_symlink() and p.read_text() == "x"
def boom(fd): raise OSError("card pulled")
os.fsync = boom
try: S.write_atomic(p, "half"); raise AssertionError("should fail")
except OSError: pass
os.fsync = real_fsync
assert p.read_text() == "x" and sorted(f.name for f in T.iterdir()) == ["link.json", "settings.json"], list(T.iterdir())
print("1) settings files: written whole or not at all, flushed with their folder, permissions kept")

# 2) append-only logs: flushed within SYNC_S by a background thread; zero bytes from a power cut skipped
done = []; real = os.fdatasync
os.fdatasync = lambda fd: (done.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))[1]
S.SYNC_S = 0.2
log = T / "2026-11-29.jsonl"
with open(log, "a") as f: f.write('{"t": 1}\n')
S.sync_soon(log); t0 = time.time()
while not done and time.time() - t0 < 3: time.sleep(0.05)
os.fdatasync = real
assert done == [str(log)], done
log.write_bytes(b'{"t": 1}\n' + b"\0" * 120 + b'{"t": 2}\n{"t": 3')
assert S.read_lines(log) == ['{"t": 1}', '{"t": 2}', '{"t": 3'], S.read_lines(log)
print("2) usage log: on the card within seconds without holding anything up; a power cut's zero bytes skipped")

# 3) every program that rewrites a file the next start needs does it through hu_safe
plain = re.compile(r"(?<!_)\b(write_text|write_bytes)\(")
WHO = {"bin/hu-bridge.py": ["def write_json", "hu_safe.sync_soon(path)", "hu_safe.flush()"],
       "bin/hu-hudiy-config.py": ["hu_safe.write_atomic(CFG / name"], "bin/hu-hudiy-theme.py": ["hu_safe.write_atomic(CFG, after)"],
       "bin/hu-desktop-start.py": ["hu_safe.write_atomic(rc,"], "bin/hu-preload.py": ["hu_safe.write_atomic(LIST"],
       "bin/hu_audio_route.py": ["hu_safe.write_atomic(self.state_file", "hu_safe.write_atomic(path, text)", "hu_safe.write_atomic(p, text)"],
       "bin/hu-swc.py": ["hu_safe.write_atomic(MAP_FILE"]}
for f, needles in WHO.items():
    src = (ROOT / f).read_text()
    for n in needles: assert n in src, (f, n)
for f, ok in [("bin/hu-hudiy-config.py", 0), ("bin/hu-desktop-start.py", 0), ("bin/hu-swc.py", 0), ("bin/hu_audio_route.py", 0)]:
    assert len(plain.findall((ROOT / f).read_text())) == ok, (f, plain.findall((ROOT / f).read_text()))
bridge = (ROOT / "bin/hu-bridge.py").read_text()
wj = bridge[bridge.index("def write_json"):bridge.index("def settings")]
assert "hu_safe.write_atomic" in wj and "open(" not in wj
assert "fh.flush(); os.fsync(fh.fileno())" in (ROOT / "bin/hu_contacts.py").read_text()
subprocess.run([sys.executable, "-m", "py_compile", *[str(ROOT / f) for f in WHO]], check=True)
print("3) the bridge's settings, Hudiy's settings, the desktop's, the read-ahead list, sound routing, steering-wheel buttons")

# 4) setup stage 23 on stand-in system files (twice: nothing doubles)
boot = T / "boot"; boot.mkdir(); (boot / "cmdline.txt").write_text("console=tty1 root=PARTUUID=abc rootfstype=ext4 rootwait quiet\n")
lib = T / "lib"; lib.mkdir(); sysroot = T / "sys"; sysroot.mkdir()
common = (ROOT / "lib/common.sh").read_text().replace("BOOT_CMDLINE=/boot/firmware/cmdline.txt", f"BOOT_CMDLINE={boot}/cmdline.txt") \
    .replace("HU_LOG=/var/log/headunit-setup.log", f"HU_LOG={T}/setup.log").replace("HU_ROOT=/opt/headunit", f"HU_ROOT={ROOT}")
(lib / "common.sh").write_text(common + f"\nexport HU_SYSROOT={sysroot}\n")
stage = T / "setup.d"; stage.mkdir(); (stage / "23-power-safe.sh").write_text((ROOT / "setup.d/23-power-safe.sh").read_text())
for _ in range(2):
    r = subprocess.run(["bash", str(stage / "23-power-safe.sh")], capture_output=True, text=True); assert r.returncode == 0, r.stderr
conf = (sysroot / "etc/sysctl.d/60-headunit-power-safe.conf").read_text()
assert "vm.dirty_expire_centisecs = 300" in conf and "vm.dirty_writeback_centisecs = 100" in conf
cmd = (boot / "cmdline.txt").read_text(); assert cmd.count("fsck.repair=yes") == 1 and cmd.count("\n") == 1, cmd
assert "SyncIntervalSec=15s" in (ROOT / "setup.d/95-finish.sh").read_text() and "`23-power-safe`" in (ROOT / "README.md").read_text()
print("4) system: written data on the card within ~3 s, the log flushed every 15 s, the file system repaired at the next start")

# 5) the boot-time report: put together off the card, then one quick copy onto the FAT boot partition
diag = (ROOT / "bin/hu-diag.sh").read_text()
boot_part = diag[diag.index('if [ "${1:-}" != "--bundle" ]'):diag.index("# ---- a bundle for debugging")]
assert 'report 2>&1 | redact > "$R"' in boot_part and '> "$OUT' not in boot_part and 'cp "$R" "$OUT.tmp"' in boot_part
assert 'cp "$DIAG/$NAME.tar.gz" "$B/diag/$NAME.part"' in diag and 'mv "$B/diag/$NAME.part" "$B/diag/$NAME.tar.gz"' in diag
subprocess.run(["bash", "-n", str(ROOT / "bin/hu-diag.sh")], check=True)
print("5) the diagnostics report and bundles land on the boot partition whole")
print("power safe: all tests passed")
