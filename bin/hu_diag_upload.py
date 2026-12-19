"""
Diagnostics bundles to a private GitHub repo, encrypted so only the developer's Mac can read them.

Each bundle the head unit makes (bin/hu-diag.sh --bundle: Settings > Developer, a slow start by itself,
tools/get-diag.sh) is uploaded the next time there's internet, and read on the Mac with
`tools/get-diag.sh --github [vehicle]`.

  encrypted  with age (age-encryption.org) to the Mac's public key (an "age1..." recipient): the private
             key never leaves the Mac, so neither the repo, GitHub nor anyone holding a head unit can
             open a bundle. (Bundles already leave out passwords, Wi-Fi keys, contacts and positions.)
  pushed     over SSH with this head unit's own deploy key - made here, on the Pi; its public half is
             added to that one repo's Deploy keys (write). No GitHub token anywhere. GitHub's host keys
             are pinned (known_hosts written at set-up from api.github.com/meta), never learned on the fly.
  added to   <vehicle>/<bundle>.tar.gz.age, one commit each, on the repo's main branch - only adding:
             nothing here ever rewrites or deletes. No copy of the repo is kept on the Pi: each upload
             fetches just the newest commit's folder list (no files), adds the one file and pushes.
  when       every UPLOAD_EVERY s while there's internet; on a metered connection (a phone hotspot, as
             NetworkManager tells) only with DIAG_UPLOAD_METERED=1 (the default). Bundles over MAX_MB
             are left on the Pi.

Set up from the Mac (tools/get-diag.sh --setup-upload <head unit>): /var/lib/headunit/diag-upload/
  config.json   {"repo": "git@github.com:<owner>/<repo>.git", "recipient": "age1...", "vehicle": "miata"}
  id_ed25519    the deploy key (+ .pub)            known_hosts   GitHub's host keys
  status.json   {"uploaded": {bundle: unix time}, "last": ..., "error": ...}
"""
import json, os, re, shutil, subprocess, tempfile, time
from pathlib import Path

MAX_MB = 50
UPLOAD_EVERY = 300
PER_RUN = 5
BUNDLE_RE = re.compile(r"^headunit-diag-[A-Za-z0-9._-]+\.tar\.gz$")
TRACK_RE = re.compile(r"^track-[A-Za-z0-9._-]+\.tar\.gz$")
RECIPIENT_RE = re.compile(r"^age1[0-9a-z]{58}$")
REPO_RE = re.compile(r"^(git@github\.com:|ssh://git@ssh\.github\.com:443/)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git$")
VEHICLE_RE = re.compile(r"^[a-z0-9_-]{1,30}$")

class Uploader:
    def __init__(self, folder, diag_dir, vehicle="", run=subprocess.run, allow_local=False, kind="diag"):
        """kind "diag": diagnostics bundles to <vehicle>/; "track": track sessions (bin/hu_track.py) to <vehicle>/track/
        - the same repo, key and Mac; their own list of what's been sent."""
        self.dir, self.diag = Path(folder), Path(diag_dir)
        self.vehicle, self.run, self.allow_local = vehicle, run, allow_local
        self.glob, self.pat, self.sub, self.status_name = (("track-*.tar.gz", TRACK_RE, "track/", "status-track.json") if kind == "track"
                                                           else ("headunit-diag-*.tar.gz", BUNDLE_RE, "", "status.json"))
        self.key, self.kh = self.dir / "id_ed25519", self.dir / "known_hosts"

    # ---------------------------------------------------------------- set-up (from the Mac, over SSH)
    def config(self):
        try: c = json.loads((self.dir / "config.json").read_text())
        except (OSError, ValueError): return None
        if not isinstance(c, dict): return None
        repo_ok = REPO_RE.match(str(c.get("repo", ""))) or (self.allow_local and str(c.get("repo", "")).startswith("/"))
        if not repo_ok or not RECIPIENT_RE.match(str(c.get("recipient", ""))): return None
        c["vehicle"] = c.get("vehicle") if VEHICLE_RE.match(str(c.get("vehicle", ""))) else (self.vehicle or "headunit")
        return c

    def public_key(self):
        """This head unit's deploy key (made the first time): the line to add to the repo's Deploy keys."""
        self.dir.mkdir(parents=True, exist_ok=True); os.chmod(self.dir, 0o700)
        if not self.key.exists():
            self.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{self.vehicle or 'headunit'}-headunit diagnostics upload",
                      "-f", str(self.key)], check=True, capture_output=True)
        return (self.key.with_suffix(".pub")).read_text().strip()

    def configure(self, repo, recipient, host_keys, vehicle=None):
        """Save where to upload, who can read it, and GitHub's host keys (["ssh-ed25519 AAAA...", ...])."""
        if not (REPO_RE.match(repo) or (self.allow_local and repo.startswith("/"))): raise ValueError("repo must be git@github.com:<owner>/<repo>.git")
        if recipient.startswith("age1pq1"): raise ValueError("post-quantum age keys (age1pq1...) can't be used yet: this head unit's age is too old. Rerun tools/get-diag.sh --setup-upload from the latest project, which makes a classic key")
        if not RECIPIENT_RE.match(recipient): raise ValueError("recipient must be a classic age public key (age1 + 58 characters)")
        keys = [k.strip() for k in host_keys if re.match(r"^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]+$", k.strip())]
        if not keys and not self.allow_local: raise ValueError("no GitHub host keys")
        self.public_key()
        self.kh.write_text("".join(f"github.com {k}\n[ssh.github.com]:443 {k}\n" for k in keys))
        c = {"repo": repo, "recipient": recipient, "vehicle": vehicle or self.vehicle or "headunit"}
        tmp = self.dir / "config.json.tmp"; tmp.write_text(json.dumps(c)); os.replace(tmp, self.dir / "config.json")
        return c

    # ---------------------------------------------------------------- status
    def status(self):
        try: s = json.loads((self.dir / self.status_name).read_text())
        except (OSError, ValueError): s = {}
        return s if isinstance(s, dict) else {}

    def _save(self, s):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / (self.status_name + ".tmp"); tmp.write_text(json.dumps(s)); os.replace(tmp, self.dir / self.status_name)

    def pending(self):
        done = self.status().get("uploaded") or {}
        fs = [p for p in self.diag.glob(self.glob) if self.pat.match(p.name) and p.name not in done]
        return sorted(fs, key=lambda p: p.stat().st_mtime)

    def summary(self):
        c, s = self.config(), self.status()
        return {"on": bool(c), "repo": c and c["repo"], "vehicle": c and c["vehicle"], "pending": len(self.pending()) if c else 0,
                "uploaded": len(s.get("uploaded") or {}), "last": s.get("last"), "error": s.get("error", "")}

    # ---------------------------------------------------------------- uploading
    def _git(self, cwd, *args, check=True):
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
               "GIT_SSH_COMMAND": f"ssh -i {self.key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile={self.kh} "
                                  "-o BatchMode=yes -o ConnectTimeout=20",
               "GIT_AUTHOR_NAME": "head unit", "GIT_AUTHOR_EMAIL": "headunit@localhost",
               "GIT_COMMITTER_NAME": "head unit", "GIT_COMMITTER_EMAIL": "headunit@localhost"}
        r = self.run(["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
        if check and r.returncode != 0: raise RuntimeError((r.stderr or r.stdout or "git failed").strip().splitlines()[-1][:200])
        return r

    def encrypt(self, src, dst, recipient):
        self.run(["age", "-r", recipient, "-o", str(dst), str(src)], check=True, capture_output=True, timeout=300)

    def push_one(self, bundle, c):
        """Encrypt one bundle and add it to the repo (retried once if another car pushed meanwhile)."""
        with tempfile.TemporaryDirectory(prefix="hu-up-") as t:
            enc = Path(t) / (bundle.name + ".age")
            self.encrypt(bundle, enc, c["recipient"])
            g = Path(t) / "g"; g.mkdir()
            self._git(g, "init", "-q")
            self._git(g, "remote", "add", "origin", c["repo"])
            path = f"{c['vehicle']}/{self.sub}{bundle.name}.age"
            for attempt in range(3):
                r = self._git(g, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", "main", check=False)
                parent = None
                if r.returncode == 0:
                    parent = self._git(g, "rev-parse", "FETCH_HEAD").stdout.strip()
                    self._git(g, "read-tree", parent)            # (the folder list only: no files are fetched)
                elif "couldn't find remote ref" not in (r.stderr or "") and "not found" not in (r.stderr or "").lower():
                    raise RuntimeError((r.stderr or "fetch failed").strip().splitlines()[-1][:200])
                if parent:
                    have = self._git(g, "ls-tree", parent, "--", path, check=False).stdout.strip()
                    if have: return "already there"
                blob = self._git(g, "hash-object", "-w", str(enc)).stdout.strip()
                self._git(g, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
                tree = self._git(g, "write-tree").stdout.strip()
                commit = self._git(g, "commit-tree", tree, *(["-p", parent] if parent else []), "-m", f"{c['vehicle']}: {bundle.name}").stdout.strip()
                p = self._git(g, "push", "-q", "origin", f"{commit}:refs/heads/main", check=False)
                if p.returncode == 0: return "uploaded"
                if "non-fast-forward" not in p.stderr and "fetch first" not in p.stderr and "rejected" not in p.stderr:
                    raise RuntimeError((p.stderr or "push failed").strip().splitlines()[-1][:200])
                self._git(g, "read-tree", "--empty")
            raise RuntimeError("the repo kept changing; trying again later")

    def upload(self, metered=False, allow_metered=True, log=None):
        """Upload what's waiting (at most PER_RUN). -> {"uploaded": n, "pending": n, "error": ""}"""
        c = self.config()
        if not c: return {"uploaded": 0, "pending": 0, "error": "not set up"}
        if metered and not allow_metered: return {"uploaded": 0, "pending": len(self.pending()), "error": "", "skipped": "metered"}
        n, err = 0, ""
        for b in self.pending()[:PER_RUN]:
            s = self.status(); done = s.setdefault("uploaded", {})
            if b.stat().st_size > MAX_MB * 1024 * 1024:
                done[b.name] = -1; s["error"] = f"{b.name}: over {MAX_MB} MB, left on the head unit"; self._save(s); continue
            try:
                how = self.push_one(b, c)
            except Exception as e:
                err = str(e)[:200]; s["error"] = err; self._save(s)
                if log: log(f"diagnostics upload: {err}")
                break
            done[b.name] = int(time.time()); s["last"] = int(time.time()); s["error"] = ""
            for k in [k for k in done if not (self.diag / k).exists()][:-50]: done.pop(k, None)    # (bundles long gone)
            self._save(s); n += 1
            if log: log(f"diagnostics upload: {b.name} {how}")
        return {"uploaded": n, "pending": len(self.pending()), "error": err}

def metered(run=subprocess.run):
    """Is the connection metered (a phone hotspot), as NetworkManager tells? None if it can't say."""
    try:
        r = run(["nmcli", "-t", "-f", "GENERAL.METERED", "dev", "show"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    vals = [l.split(":", 1)[1] for l in r.stdout.splitlines() if l.startswith("GENERAL.METERED:")]
    return any(v.startswith("yes") for v in vals) if vals else None

if __name__ == "__main__":                       # tools/get-diag.sh --setup-upload runs these over SSH, as the head-unit user
    import sys
    folder = Path(os.environ.get("HU_DIAG_UPLOAD_DIR", "/var/lib/headunit/diag-upload"))
    vehicle = ""
    try:
        for line in Path(os.environ.get("HU_CONF", "/etc/headunit/headunit.conf")).read_text().splitlines():
            if line.startswith("VEHICLE_ID="): vehicle = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    u = Uploader(folder, "/var/lib/headunit/diag", vehicle)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pubkey": print(u.public_key())
    elif cmd == "configure":                     # configure <repo> <recipient>  (GitHub's host keys on stdin, one per line)
        print(json.dumps(u.configure(sys.argv[2], sys.argv[3], sys.stdin.read().splitlines())))
    elif cmd == "now": print(json.dumps(u.upload(log=print)))
    elif cmd == "status": print(json.dumps(u.summary()))
    else: sys.exit("usage: hu_diag_upload.py pubkey | configure <repo> <age1...> < host-keys | now | status")
