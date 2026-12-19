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

def bundle(diag, vehicle, n, size=0):
    w = T / f"w{vehicle}{n}"; (w / "x").mkdir(parents=True); (w / "x" / "report.txt").write_text(f"report {vehicle} {n}\n" + "z" * size)
    name = f"headunit-diag-{vehicle}-1.2.78-2026121{n}-000000-manual.tar.gz"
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
assert 'app["diag_upload"] = asyncio.create_task(diag_upload_watch())' in br and 'C("DIAG_UPLOAD_METERED", "1") == "1"' in br
assert '"upload": await asyncio.get_running_loop().run_in_executor(None, UPLOADER.summary)' in br
assert "/var/lib/headunit/diag-upload" in (ROOT / "setup.d/80-nav.sh").read_text() and "install -d -m 700" in (ROOT / "setup.d/80-nav.sh").read_text()
assert "  age " in (ROOT / "setup.d/10-packages.sh").read_text() and "\nage\n" in (ROOT / "config/packages.txt").read_text()
assert "diag-upload/config.json" in diagsh and "id_ed25519" not in diagsh
print("6) the bridge uploads in the background after the map is up; set-up folder private; age installed; diagnostics show the state, never the key")
print("diag upload: all tests passed")
