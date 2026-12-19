"""Diagnostics to the developer's private repo (bin/hu_diag_upload.py): set-up (the head unit's own deploy
key, GitHub's pinned host keys, the Mac's age key), bundles encrypted and added one commit each without a copy
of the repo on the Pi, two cars pushing at once, only adding, a metered connection, oversized bundles, the
bridge's watch, and tools/get-diag.sh --github decrypting them on the Mac. A local bare repo stands in for GitHub."""
import json, os, shutil, subprocess, sys, tarfile, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_diag_upload as D
if not (shutil.which("age") and shutil.which("git") and shutil.which("ssh-keygen")):
    print("diag upload: skipped (needs age, git, ssh-keygen)"); sys.exit(0)
T = Path(tempfile.mkdtemp())
git = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

# the Mac's key, the "GitHub" repo (filters allowed, as GitHub does)
key = T / "mac-key.txt"; subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
recipient = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
hub = T / "hub.git"; git("init", "-q", "--bare", "-b", "main", str(hub)); git("config", "uploadpack.allowFilter", "true", cwd=hub)
git("config", "receive.denyNonFastForwards", "true", cwd=hub)

SEQ = iter(range(100000))
def bundle(diag, vehicle, n, size=0):
    k = next(SEQ)          # (every bundle its own name, as the time stamp gives them on the head unit)
    w = T / f"w{vehicle}{n}-{k}"; (w / "x").mkdir(parents=True); (w / "x" / "report.txt").write_text(f"report {vehicle} {n}\n" + "z" * size)
    name = f"headunit-diag-{vehicle}-1.2.78-2026121{n}-{k:06d}-manual.tar.gz"
    with tarfile.open(diag / name, "w:gz") as tf: tf.add(w / "x", arcname=name[:-7])
    return diag / name

# 1) set-up: validates what it's given; the deploy key is made here; GitHub's host keys pinned
up = D.Uploader(T / "up", T / "diag", "miata")
for bad in (("https://github.com/a/b.git", recipient), ("git@github.com:a/b.git", "age1short"), ("git@evil.com:a/b.git", recipient)):
    try: up.configure(*bad, ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"]); raise AssertionError(bad)
    except ValueError: pass
try: up.configure("git@github.com:frozenframework/headunit-diag.git", recipient, ["junk"]); raise AssertionError("no host keys")
except ValueError: pass
c = up.configure("git@github.com:frozenframework/headunit-diag.git", recipient, ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl", "bogus line"])
assert c == {"repo": "git@github.com:frozenframework/headunit-diag.git", "recipient": recipient, "vehicle": "miata"}
pub = up.public_key(); assert pub.startswith("ssh-ed25519 ") and pub.endswith("miata-headunit diagnostics upload") and pub == up.public_key(), "made once"
assert oct((T / "up").stat().st_mode & 0o777) == "0o700" and oct((T / "up" / "id_ed25519").stat().st_mode & 0o777) == "0o600"
kh = (T / "up" / "known_hosts").read_text().splitlines()
assert kh == ["github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
              "[ssh.github.com]:443 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"], kh
captured = []
up.run = lambda cmd, **k: (captured.append(k.get("env")), subprocess.run(cmd, **k))[1]
try: up._git(T, "--version")
finally: up.run = subprocess.run
ssh = captured[0]["GIT_SSH_COMMAND"]
assert "StrictHostKeyChecking=yes" in ssh and f"UserKnownHostsFile={T / 'up' / 'known_hosts'}" in ssh and "IdentitiesOnly=yes" in ssh and "BatchMode=yes" in ssh
print("1) set-up: a GitHub SSH repo and an age key only; the head unit's own deploy key (private, made once); GitHub's host keys pinned")

# 2) uploading: encrypted, one commit per bundle under the vehicle's folder; nothing kept on the Pi
diag = T / "diag"; diag.mkdir()
m = D.Uploader(T / "m", diag, "miata", allow_local=True); m.configure(str(hub), recipient, [])
assert m.upload(metered=True, allow_metered=False) == {"uploaded": 0, "pending": 0, "error": "", "skipped": "metered"}
b1 = bundle(diag, "miata", 1); time.sleep(0.01); b2 = bundle(diag, "miata", 2)
r = m.upload(metered=True, allow_metered=False); assert r["skipped"] == "metered" and r["pending"] == 2, "hotspot: waits (DIAG_UPLOAD_METERED=0)"
r = m.upload(); assert r == {"uploaded": 2, "pending": 0, "error": ""}, r
files = git("--git-dir", str(hub), "ls-tree", "-r", "--name-only", "main").splitlines()
assert files == [f"miata/{b1.name}.age", f"miata/{b2.name}.age"], files
assert git("--git-dir", str(hub), "rev-list", "--count", "main") == "2"
raw = subprocess.run(["git", "--git-dir", str(hub), "show", f"main:miata/{b1.name}.age"], capture_output=True).stdout
assert raw.startswith(b"age-encryption.org/v1") and b"report miata" not in raw, "encrypted"
assert subprocess.run(["age", "-d", "-i", str(key)], input=raw, capture_output=True).stdout == b1.read_bytes(), "the Mac's key opens it"
assert m.upload() == {"uploaded": 0, "pending": 0, "error": ""}, "each bundle once"
s = m.status(); assert set(s["uploaded"]) == {b1.name, b2.name} and s["error"] == "" and s["last"]
print("2) bundles encrypted for the Mac, one commit each under miata/; waits on a hotspot when told to; each once")

# 3) another car pushing at the same time; only adding (the history before is kept); an oversized bundle stays
f = D.Uploader(T / "f", diag2 := T / "diag2", "f250", allow_local=True); diag2.mkdir(); f.configure(str(hub), recipient, [])
before = git("--git-dir", str(hub), "rev-parse", "main")
fb = bundle(diag2, "f250", 3)
real_git = f._git; raced = {"n": 0}
def racing(cwd, *a, check=True):
    if a[:1] == ("push",) and not raced["n"]:                 # the Miata's next bundle lands between this car's fetch and push
        raced["n"] = 1; bundle(diag, "miata", 4); m.upload()
    return real_git(cwd, *a, check=check)
f._git = racing
r = f.upload()
assert raced["n"] == 1
assert r["uploaded"] == 1, r
files = git("--git-dir", str(hub), "ls-tree", "-r", "--name-only", "main").splitlines()
assert f"f250/{fb.name}.age" in files and len(files) == 4, files
assert git("--git-dir", str(hub), "merge-base", "--is-ancestor", before, "main") == "", "history kept"
big = bundle(diag2, "f250", 5, size=0); os.truncate(big, D.MAX_MB * 1024 * 1024 + 1)
r = f.upload(); assert r["uploaded"] == 0 and "over 50 MB" in f.status()["error"] and f.pending() == []
print("3) two cars at once: the second fetches again and adds on top; nothing rewritten; a bundle over 50 MB stays on the head unit")

# 4) the repo can't be reached: said, and tried again next time
bad = D.Uploader(T / "bad", diag3 := T / "diag3", "frontier", allow_local=True); diag3.mkdir(); bad.configure(str(T / "nowhere.git"), recipient, [])
bundle(diag3, "frontier", 6); r = bad.upload()
assert r["uploaded"] == 0 and r["pending"] == 1 and r["error"] and bad.status()["error"], r
assert D.Uploader(T / "none", diag3).upload()["error"] == "not set up"
assert D.metered(lambda *a, **k: type("R", (), {"stdout": "GENERAL.METERED:yes (guessed)\nGENERAL.METERED:no\n"})()) is True
assert D.metered(lambda *a, **k: type("R", (), {"stdout": "GENERAL.METERED:no\n"})()) is False
assert D.metered(lambda *a, **k: (_ for _ in ()).throw(OSError())) is None
print("4) the repo out of reach: the error kept, the bundle waits; a hotspot told apart by NetworkManager's metered flag")

# 5) the Mac: tools/get-diag.sh --github decrypts and unpacks; per vehicle
mac = T / "mac"; shutil.copytree(ROOT / "tools", mac / "tools")
e = {**os.environ, "HU_DIAG_AGE_KEY": str(key), "HU_DIAG_REPO_URL": str(hub)}
out = subprocess.run(["bash", str(mac / "tools/get-diag.sh"), "--github", "miata"], cwd=mac, env=e, capture_output=True, text=True, check=True).stdout.split()
assert len(out) == 3 and all(o.startswith("diag/headunit-diag-miata-") and o.endswith("/report.txt") for o in out), out
assert (mac / out[0]).read_text().startswith("report miata")
out2 = subprocess.run(["bash", str(mac / "tools/get-diag.sh"), "--github"], cwd=mac, env=e, capture_output=True, text=True, check=True).stdout.split()
assert len(out2) == 4 and any("f250" in o for o in out2), out2
nope = subprocess.run(["bash", str(mac / "tools/get-diag.sh"), "--github", "frontier"], cwd=mac, env=e, capture_output=True, text=True)
assert nope.returncode == 1 and "No uploaded bundles for frontier" in nope.stdout
print("5) the Mac: --github pulls the repo, decrypts with its key, unpacks into diag/ (one vehicle, or all)")

# 5b) age 1.4 on the Mac makes post-quantum keys by default (age1pq1..., ~2000 characters), which the head
# units' Debian age can't encrypt to. A stand-in age-keygen behaves like 1.4: post-quantum unless -pq=false.
fake = T / "age14"; fake.mkdir(); real = shutil.which("age-keygen")
PQ_REC = "age1pq1" + "q" * 1950
(fake / "age-keygen").write_text(f"""#!/usr/bin/env bash
if [ "$1" = -y ]; then grep -q PQ-FAKE "$2" && {{ echo {PQ_REC}; exit 0; }}; exec {real} "$@"; fi
if [ "$1" = -pq=false ]; then shift; exec {real} "$@"; fi
[ "$1" = -o ] && {{ [ -e "$2" ] && exit 1; printf '# public key: {PQ_REC}\nAGE-SECRET-KEY-PQ-FAKE\n' > "$2"; }}
""")
(fake / "age-keygen").chmod(0o755)
e14 = {**e, "PATH": f"{fake}:{os.environ['PATH']}", "HU_DIAG_AGE_KEY": str(T / "k14" / "key.txt")}
gd = lambda *a: subprocess.run(["bash", str(mac / "tools/get-diag.sh"), *a], cwd=mac, env=e14, capture_output=True, text=True)
r = gd("--github", "nobody"); assert "Made this Mac's diagnostics key" in r.stdout, r.stdout + r.stderr
rec = subprocess.run(["age-keygen", "-y", e14["HU_DIAG_AGE_KEY"]], capture_output=True, text=True, check=True).stdout.strip()
assert D.RECIPIENT_RE.match(rec), "a new key is classic even with age 1.4"
# a post-quantum key left by an earlier run: kept (renamed, never deleted) and replaced by a classic one
(T / "k14" / "key.txt").rename(T / "k14" / "classic-keep.txt")
(T / "k14" / "key.txt").write_text(f"# public key: {PQ_REC}\nAGE-SECRET-KEY-PQ-FAKE\n")
r = gd("--github", "nobody"); assert "earlier one was a post-quantum key" in r.stdout, r.stdout + r.stderr
assert "PQ-FAKE" in (T / "k14" / "key.pq-unused.txt").read_text()
assert D.RECIPIENT_RE.match(subprocess.run(["age-keygen", "-y", str(T / "k14" / "key.txt")], capture_output=True, text=True, check=True).stdout.strip())
# the head unit says plainly why a post-quantum key is refused
try: D.Uploader(T / "up14", T / "diag").configure("git@github.com:a/b.git", PQ_REC, ["ssh-ed25519 AAAA"]); raise AssertionError("pq accepted")
except ValueError as x: assert "post-quantum" in str(x)
print("5b) age 1.4 on the Mac: keys are made classic (-pq=false); a post-quantum one from an earlier run is kept aside and replaced")

# 6) wiring: the bridge's watch, set-up dirs, packages, the diagnostics line (never the key)
br = (ROOT / "bin/hu-bridge.py").read_text(); diagsh = (ROOT / "bin/hu-diag.sh").read_text()
assert 'app["diag_upload"] = asyncio.create_task(diag_upload_watch())' in br and '"uploadHotspot": C("DIAG_UPLOAD_METERED", "0") == "1"' in br
assert '"upload": await asyncio.get_running_loop().run_in_executor(None, UPLOADER.summary)' in br
assert "/var/lib/headunit/diag-upload" in (ROOT / "setup.d/80-nav.sh").read_text() and "install -d -m 700" in (ROOT / "setup.d/80-nav.sh").read_text()
assert "  age " in (ROOT / "setup.d/10-packages.sh").read_text() and "\nage\n" in (ROOT / "config/packages.txt").read_text()
assert "diag-upload/config.json" in diagsh and "id_ed25519" not in diagsh
print("6) the bridge uploads in the background after the map is up; set-up folder private; age installed; diagnostics show the state, never the key")

# 7) the queue: which connection (Wi-Fi, or a phone's hotspot), what's waiting, skip / put back, pruning
def nm(status, show):
    def run(cmd, **k):
        out = status if cmd[-2:] == ["dev", "status"] else show.get(cmd[-1], "")
        return type("R", (), {"stdout": out, "returncode": 0})()
    return run
home = nm("lo:loopback:connected (externally):lo\nwlan0:wifi:connected:Home: Net\np2p-dev-wlan0:wifi-p2p:disconnected:\n",
          {"wlan0": "GENERAL.METERED:no (guessed)\nIP4.GATEWAY:192.168.1.1\n"})
assert D.link(home) == {"up": True, "hotspot": False, "ssid": "Home: Net", "type": "wifi"}, D.link(home)
android = nm("wlan0:wifi:connected:Pixel\n", {"wlan0": "GENERAL.METERED:yes (guessed)\nIP4.GATEWAY:10.71.3.1\n"})
iphone = nm("wlan0:wifi:connected:Robert's iPhone\n", {"wlan0": "GENERAL.METERED:no (guessed)\nIP4.GATEWAY:172.20.10.1\n"})
bt = nm("bnep0:bt:connected:Phone Network\n", {"bnep0": "GENERAL.METERED:unknown\n"})
usb = nm("usb0:ethernet:connected:Wired connection 2\n", {"usb0": "GENERAL.METERED:no\nIP4.GATEWAY:192.168.42.129\n"})
wired = nm("eth0:ethernet:connected:Shop\nwlan0:wifi:connected:Pixel\n", {"eth0": "GENERAL.METERED:no\n", "wlan0": "GENERAL.METERED:yes\n"})
for run, hot in ((android, True), (iphone, True), (bt, True), (usb, True), (wired, False)):
    l = D.link(run); assert l["up"] and l["hotspot"] is hot, (l, hot)
assert D.link(nm("wlan0:wifi:disconnected:\nlo:loopback:connected (externally):lo\n", {}))["up"] is False
assert D.link(lambda *a, **k: (_ for _ in ()).throw(OSError()))["up"] is False
q = D.Uploader(T / "q", qd := T / "qd", "miata", allow_local=True); qd.mkdir(); q.configure(str(hub), recipient, [])
qs = []
for n in range(1, 6): qs.append(bundle(qd, "miata", n)); os.utime(qs[-1], (1000 + n, 1000 + n))
assert [i["name"] for i in q.items()] == [b.name for b in reversed(qs)] and {i["state"] for i in q.items()} == {"waiting"}
q.skip(qs[0].name); assert [p.name for p in q.pending()] == [b.name for b in qs[1:]] and q.items()[-1]["state"] == "skipped"
seen = []; r = q.upload(limit=2, on_item=seen.append)
assert r == {"uploaded": 2, "pending": 2, "error": ""} and seen == [qs[1].name, qs[2].name], (r, seen)
q.skip(qs[0].name, on=False); assert q.pending()[0] == qs[0], "put back on the queue"
try: q.skip("../etc/passwd"); raise AssertionError("bad name")
except ValueError: pass
st = {i["name"]: i["state"] for i in q.items()}; assert st[qs[1].name] == "uploaded" and st[qs[3].name] == "waiting"
# pruning: the newest KEEP stay; older uploaded ones go; older waiting ones stay (up to KEEP_WAITING in all)
pd = T / "pd"; pd.mkdir(); pq = D.Uploader(T / "pqd", pd, "miata", allow_local=True); pq.configure(str(hub), recipient, [])
names = []
for n in range(14):
    f = pd / f"headunit-diag-miata-1.2.83-202612{n:02d}-000000-manual.tar.gz"; f.write_bytes(b"x"); os.utime(f, (2000 + n, 2000 + n)); names.append(f.name)
s2 = pq.status(); s2["uploaded"] = {names[0]: 1, names[1]: 1}; pq._save(s2)          # the 2 oldest uploaded, 12 waiting
gone = pq.prune(keep=10, keep_waiting=12)
assert gone == [names[1], names[0]], gone                                              # the waiting ones all stay
gone = pq.prune(keep=10, keep_waiting=10); assert gone == [names[3], names[2]], gone   # past keep_waiting: the oldest go
nq = D.Uploader(T / "nq", pd); assert len(nq.prune(keep=3)) == 7, "not set up: just the newest"
r = subprocess.run(["bash", "-n", str(ROOT / "bin/hu-diag.sh")]); assert r.returncode == 0
assert 'hu_diag_upload.py" prune "$DIAG"' in diagsh and "tail -n +11" in diagsh, "hu-diag.sh prunes through the queue (old way if that fails)"
import hu_track as HT
tk = HT.Tracks(T / "tmaps", T / "tdata", "miata"); tk.export_dir.mkdir(parents=True)
for n in range(45):
    f = tk.export_dir / f"track-miata-s{n:02d}.tar.gz"; f.write_bytes(b"x"); os.utime(f, (3000 + n, 3000 + n))
tk.waiting = lambda: {"track-miata-s00.tar.gz", "track-miata-s03.tar.gz"}
sid = tk.new_session("", "test", "circuit"); tk.finish(sid, {})
left = sorted(p.name for p in tk.export_dir.glob("track-*.tar.gz"))
assert "track-miata-s00.tar.gz" in left and "track-miata-s03.tar.gz" in left and "track-miata-s01.tar.gz" not in left and len(left) == 42, len(left)
print("7) the queue: Wi-Fi told from a phone's hotspot (Android, iPhone, Bluetooth, USB); skip / put back; waiting files never pruned away")

# 8) the bridge: waits on the hotspot, Upload now, by itself on Wi-Fi, the setting, the map's count
import socket, urllib.request
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
fb_ = T / "fakebin"; fb_.mkdir(); NM = T / "nm-now"
(fb_ / "nmcli").write_text(f"""#!/usr/bin/env bash
case "$*" in *"dev status"*) sed -n 1p {NM} | tr '|' '\\n' ;; *"dev show"*) sed -n 2p {NM} | tr '|' '\\n' ;; esac
""")
(fb_ / "nmcli").chmod(0o755)
hot = "wlan0:wifi:connected:Robert's iPhone\nGENERAL.METERED:no|IP4.GATEWAY:172.20.10.1\n"
wifi = "wlan0:wifi:connected:Home\nGENERAL.METERED:no|IP4.GATEWAY:192.168.1.1\n"
NM.write_text(hot)
bd = T / "bdiag"; bd.mkdir(); bup = T / "bup"; bdata = T / "bdata"; (bdata / "track" / "export").mkdir(parents=True)
D.Uploader(bup, bd, "miata", allow_local=True).configure(str(hub), recipient, [])
bb = [bundle(bd, "miata", n) for n in (1, 2, 3)]
for d in ("user", "usage", "run"): (T / "b" / d).mkdir(parents=True, exist_ok=True)
(T / "b" / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nLISTEN=0\n"
                                 f"VEHICLE_ID=miata\nDIAG_DIR={bd}\nDIAG_UPLOAD_DIR={bup}\nDIAG_UPLOAD_LOCAL=1\nDIAG_UPLOAD_START_WAIT=0\nDIAG_UPLOAD_EVERY=0.5\n")
benv = {**os.environ, "PATH": f"{fb_}:{os.environ['PATH']}", "HU_CONF": str(T / "b" / "hu.conf"), "USER_DIR": str(T / "b" / "user"), "DATA_DIR": str(bdata),
        "APP_DIR": str(ROOT / "apps"), "USAGE_LOG_DIR": str(T / "b" / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "b" / "st.json"),
        "HOME": str(T / "b"), "XDG_RUNTIME_DIR": str(T / "b" / "run")}
def call(pth, body=None):
    rq = urllib.request.Request(f"http://127.0.0.1:{port}{pth}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(rq, timeout=60).read())
def until(f, s=20):
    end = time.time() + s
    while time.time() < end:
        v = f()
        if v: return v
        time.sleep(0.25)
    raise AssertionError("timed out")
in_hub = lambda: set(git("--git-dir", str(hub), "ls-tree", "-r", "--name-only", "main").splitlines())
bproc = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=benv, stdout=open(T / "b" / "b.log", "a"), stderr=subprocess.STDOUT)
try:
    def up_yet():
        try: return call("/api/settings")
        except OSError: return None
    until(up_yet)
    until(lambda: call("/api/status")["uploads"] == 3)                       # the map's count
    u = call("/api/uploads")
    assert u["on"] and u["link"]["hotspot"] and not u["hotspotOk"] and u["waiting"] == 3 and [i["state"] for i in u["items"]] == ["waiting"] * 3, u
    time.sleep(1.5); assert call("/api/uploads")["waiting"] == 3, "on the hotspot: waits"
    assert call("/api/uploads", {"op": "skip", "kind": "diag", "name": bb[0].name})["ok"]
    until(lambda: call("/api/status")["uploads"] == 2)
    assert call("/api/uploads", {"op": "now"})["ok"]                         # Upload now: the hotspot too
    until(lambda: {f"miata/{bb[1].name}.age", f"miata/{bb[2].name}.age"} <= in_hub())
    until(lambda: call("/api/uploads")["waiting"] == 0)
    assert f"miata/{bb[0].name}.age" not in in_hub(), "skipped: stays on the head unit"
    NM.write_text(wifi); b4 = bundle(bd, "miata", 4)                          # on Wi-Fi: by itself
    until(lambda: f"miata/{b4.name}.age" in in_hub())
    until(lambda: (lambda u: not u["busy"] and u["waiting"] == 0)(call("/api/uploads")))   # (that round over, before the network changes)
    NM.write_text(hot); b5 = bundle(bd, "miata", 5); time.sleep(1.5)
    assert f"miata/{b5.name}.age" not in in_hub() and call("/api/uploads")["waiting"] == 1
    call("/api/settings", {"uploadHotspot": True})                            # the setting: the hotspot is fine
    until(lambda: f"miata/{b5.name}.age" in in_hub())
    assert call("/api/uploads", {"op": "queue", "kind": "diag", "name": bb[0].name})["ok"]
    until(lambda: f"miata/{bb[0].name}.age" in in_hub())
    u = call("/api/uploads"); assert u["waiting"] == 0 and not u["error"] and {i["state"] for i in u["items"]} == {"uploaded"} and u["last"], u
    try: call("/api/uploads", {"op": "skip", "kind": "diag", "name": "../../etc/passwd"}); raise AssertionError("bad name")
    except urllib.error.HTTPError as e: assert e.code == 400
    logs = "".join(p.read_text() for p in (T / "b" / "usage").glob("*.jsonl"))
    assert '"upload_now"' in logs and '"diag_upload"' in logs and "Home" not in logs and "iPhone" not in logs, "no network names in the log"
finally:
    bproc.terminate(); bproc.wait(5)
print("8) the bridge: on the phone's hotspot it waits (Upload now or the setting send it); on Wi-Fi by itself; skip / put back; the map's count")
for k in ("upInfo", "upNow", "uploadHotspot", "upList"): assert f'id="{k}"' in (ROOT / "apps/theme/index.html").read_text(), k
th = (ROOT / "apps/theme/theme.js").read_text(); nv = (ROOT / "apps/nav/nav.js").read_text()
assert "'uploadHotspot']) {" in th and "/api/uploads" in th and "uploadBadge(st.uploads)" in nv
print("diag upload: all tests passed")
