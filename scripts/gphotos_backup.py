#!/usr/bin/env python3
"""gphotos_backup.py - incremental, add-only backup of a Google Photos album.

Input is the zip (or zips) that an album's "Download all" menu item produces.
Since 2025-03-31 the Google Photos Library API only exposes media an app
created itself, so the download zip is the practical export for shared albums.

The script keeps a SQLite manifest keyed by SHA-256, so every run only adds
what is genuinely new. It never overwrites or deletes anything at a target.

Commands
--------
  ingest ZIPS...     Hash every zip member in place (streamed, no extraction),
                     skip what the manifest knows or what already exists under
                     a dedup root, extract only the new members to staging and
                     date them: exiftool tags, else a date in the filename,
                     else the zip entry mtime. Files land in
                     staging/<kind>/<YYYY-MM>/ under a collision-safe name.
                     --dry-run hashes and classifies only (no extraction, the
                     manifest is not touched; the dedup hash cache may fill).
                     --skip-dedup-check ignores the dedup roots.
  push               Copy staged items to the primary target (add-only), then
                     verify each one (sha256 for local/ssh, `rclone check
                     --one-way` for rclone) before marking it pushed.
                     --dry-run shows what would be copied.
  index-dest         List every file under the dedup roots (size + mtime).
                     Hashes are taken lazily during ingest, only for indexed
                     files whose size equals a new candidate's size.
  offsite            Copy pushed items to the offsite rclone remote with
                     `rclone copy --ignore-existing` (never overwrites, never
                     deletes), then `rclone check --one-way` per kind; only
                     items that pass are marked. Staged copies that are gone
                     are fetched back from the primary and re-hashed first.
                     --dry-run, --only-run RUN_ID, --dest SPEC (override).
  volume-plan        Pack pushed items, oldest first, into fixed-size optical
                     volumes (M-Disc / Blu-ray). --capacity-gb overrides.
  volume-stage LABEL Copy one volume's files to the volume stage root, keeping
                     <kind>/<YYYY-MM>/ layout, with SHA256SUMS, MANIFEST.tsv
                     and README.txt, ready to burn. --seal closes the volume.
                     A copy of MANIFEST.tsv is kept beside the state DB.
  status             JSON summary: counts, bytes, date sources, volumes, runs.

Global options: --config FILE, --profile NAME (optional when the file holds a
single profile), --staging DIR (override staging_dir for this run).

Target specs
------------
Every destination is a "target" string, one of:
  /abs/path or ~/path or local:/path   a local (or mounted) directory
  ssh:user@host:/path                  remote directory; rsync over ssh, and
                                       sha256sum/find run on the host
  rclone:remote:path                   any rclone remote, e.g. rclone:offsite:bucket/x
                                       (on-the-fly remotes work: rclone::local:/tmp/x)

External tools, needed only when a profile uses them: rsync + ssh (ssh:
targets), rclone (rclone: targets and the offsite command), exiftool
(optional: without it dates fall back to filename/zip mtime and the
pixel-identical variant check is skipped).

Profiles
--------
Looked up in order: --config; $GPHOTOS_BACKUP_CONFIG;
$CLAUDE_USER_DATA/google-photos/backup-profiles.json;
~/.claude-user-data/google-photos/backup-profiles.json.

  {"profiles": {"<name>": {
     "title":       str, used in volume README files            (optional)
     "album_url":   str, the shared album link, informational   (optional)
     "state_db":    local path to the SQLite manifest           (required)
     "staging_dir": local scratch dir for extracted files       (required)
     "primary":     target spec, or {"photo","video","other"} -> target spec.
                    A single spec gets photos/, videos/, other/ subfolders.
                                                                 (required for push)
     "dedup_roots": [target spec, ...] already backed-up trees  (optional)
     "offsite":     rclone target spec (or local path), same string-or-dict
                    form as primary                              (optional)
     "rclone_flags": [extra rclone flags], e.g. ["--s3-no-check-bucket"] for
                    S3 keys that may not create buckets          (optional)
     "rsync_chmod": --chmod value for ssh pushes, default "D775,F664",
                    null to keep source modes                    (optional)
     "volume": {"label_prefix": str (default: profile name upper-cased),
                "capacity_bytes": int (default 25000000000),
                "reserve_bytes": int (default 1000000000, filesystem headroom),
                "stage_root": target spec where volumes are staged}  (optional)
  }}}

Example:

  {"profiles": {"family": {
     "title": "Family album (Google Photos shared album)",
     "album_url": "https://photos.google.com/share/EXAMPLE",
     "state_db": "~/.local/share/gphotos-backup/family/manifest.sqlite",
     "staging_dir": "~/.local/share/gphotos-backup/family/staging",
     "primary": "ssh:backup@nas.local:/volume1/Photos/Family-GPhotos",
     "dedup_roots": ["ssh:backup@nas.local:/volume1/Photos", "/srv/photos/Family-GPhotos"],
     "offsite": "rclone:offsite:bucket/Family-GPhotos",
     "volume": {"label_prefix": "FAMILY", "capacity_bytes": 25000000000,
                "stage_root": "/srv/photos/Family-GPhotos-Optical"}
  }}}

Known quirks of "Download all" zips (verified 2026-11-13)
--------------------------------------------------------
- Google zips server-side for a minute or more before the first byte; large
  albums may come as several parts named "<album>-1-001.zip", "-002", ...
  Pass all parts to one ingest.
- Photos are the original pixels, but Google rewrites their metadata over
  time (C2PA/XMP), so the same photo comes back with new bytes. Videos are
  Google transcodes (VP9/AVC), not camera originals, and their C2PA wrapper is
  re-signed on every download. Hence the variant rule: a new file whose name
  matches a kept item and whose exiftool ImageDataHash (SHA-256 of the image
  or media stream) is identical is recorded in `variants`, not kept again.
  A genuine re-encode or an edit has different media data and is kept, with a
  _1, _2 suffix if the name is taken.
- Videos fetched very soon after upload can be the original encode, later
  ones the transcode; add-only keeps whichever arrived first plus later ones.
- QuickTime tags hold 0000:00:00 when unset; those are ignored.
- `rclone --files-from` overrides every other filter (no --exclude with it).
- rclone's sftp backend on some NAS systems reports share-rooted paths and
  fails hash checks; prefer an ssh: target (rsync + sha256sum on the host).
- Synology trees contain @eaDir (root-only index files) and #recycle; those
  and .Trash-*/.dtrash/.ts are pruned when indexing. `find` exits 1 on any
  unreadable directory even after listing the rest, so that is tolerated.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

KINDS = ("photo", "video", "other")
KIND_DIRS = {"photo": "photos", "video": "videos", "other": "other"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".dng", ".raw", ".tif", ".tiff", ".avif"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".avi", ".mkv", ".webm", ".mts"}
PRUNE_DIRS = {"@eaDir", "#recycle", ".dtrash", ".ts"}
SSH_OPTS = "ssh -o BatchMode=yes"
RCLONE_FLAGS = []  # set from the profile

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  sha256 TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  kind TEXT NOT NULL,              -- photo | video | other
  original_name TEXT NOT NULL,     -- basename inside the zip
  stored_name TEXT,                -- basename on disk, after collision suffixing
  taken_at TEXT,                   -- ISO local time
  date_source TEXT,                -- exif | filename | zip-mtime
  status TEXT NOT NULL,            -- staged | pushed
  staged_path TEXT,
  dest_path TEXT,                  -- target spec of the verified primary copy
  first_zip TEXT,
  first_run INTEGER,
  pushed_at TEXT,
  volume TEXT,
  offsite_path TEXT,
  offsite_at TEXT,
  pixel_sha256 TEXT                -- exiftool ImageDataHash, cached on demand
);
CREATE TABLE IF NOT EXISTS sightings (
  sha256 TEXT NOT NULL, zip TEXT NOT NULL, member TEXT NOT NULL, run INTEGER,
  PRIMARY KEY (sha256, zip, member)
);
CREATE TABLE IF NOT EXISTS variants (
  sha256 TEXT PRIMARY KEY, of_sha256 TEXT NOT NULL, original_name TEXT, size INTEGER,
  pixel_sha256 TEXT, zip TEXT, run INTEGER, seen_at TEXT
);
CREATE TABLE IF NOT EXISTS dest_files (
  path TEXT PRIMARY KEY, root TEXT, rel TEXT, size INTEGER, mtime REAL, sha256 TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, zips TEXT,
  members INTEGER, new_items INTEGER, already_known INTEGER, on_dest INTEGER,
  variants INTEGER, bytes_new INTEGER
);
CREATE TABLE IF NOT EXISTS volumes (
  label TEXT PRIMARY KEY, created_at TEXT, capacity INTEGER, bytes INTEGER,
  first_taken TEXT, last_taken TEXT, sealed INTEGER DEFAULT 0, staged_path TEXT,
  burned_at TEXT
);
"""


def log(msg):
    print(msg, file=sys.stderr)


def now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- tools

_checked = {}


def need(tool, why):
    if tool not in _checked:
        _checked[tool] = shutil.which(tool) is not None
    if not _checked[tool]:
        sys.exit(f"error: `{tool}` is required {why} but was not found on PATH; install it and retry")


def have_exiftool():
    if "exiftool" not in _checked:
        _checked["exiftool"] = shutil.which("exiftool") is not None
        if not _checked["exiftool"]:
            log("warning: exiftool not found; dating falls back to filename/zip mtime and the "
                "pixel-identical variant check is skipped")
    return _checked["exiftool"]


def run(cmd, **kw):
    kw.setdefault("check", True)
    return subprocess.run(cmd, **kw)


# ---------------------------------------------------------------- target specs

def parse(spec):
    """Spec -> (scheme, host, path). host is user@host for ssh, the remote prefix
    (ending in ':') for rclone, '' for local."""
    if spec.startswith("ssh:"):
        host, sep, path = spec[4:].partition(":")
        if not sep or not host or not path.startswith("/"):
            sys.exit(f"error: bad ssh target {spec!r}; expected ssh:user@host:/abs/path")
        return "ssh", host, path.rstrip("/") or "/"
    if spec.startswith("rclone:"):
        rest = spec[7:]
        try:
            i = rest.index(":", 1) if rest.startswith(":") else rest.index(":")
        except ValueError:
            sys.exit(f"error: bad rclone target {spec!r}; expected rclone:remote:path")
        path = rest[i + 1:]
        return "rclone", rest[:i + 1], (path.rstrip("/") or "/") if path.startswith("/") else path.rstrip("/")
    if spec.startswith("local:"):
        spec = spec[6:]
    return "local", "", os.path.abspath(os.path.expanduser(spec))


def fmt(scheme, host, path):
    if scheme == "ssh":
        return f"ssh:{host}:{path}"
    if scheme == "rclone":
        return f"rclone:{host}{path}"
    return path


def norm(spec):
    return fmt(*parse(spec))


def join(spec, rel):
    s, h, p = parse(spec)
    rel = rel.strip("/")
    if not p:
        return fmt(s, h, rel)
    return fmt(s, h, p.rstrip("/") + "/" + rel)


def rclone_arg(spec):
    s, h, p = parse(spec)
    if s == "ssh":
        sys.exit(f"error: {spec!r} is an ssh: target; rclone needs rclone:remote:path or a local path")
    return h + p if s == "rclone" else p


def requires(spec):
    s = parse(spec)[0]
    if s == "ssh":
        need("ssh", f"for ssh target {spec}")
        need("rsync", f"for ssh target {spec}")
    elif s == "rclone":
        need("rclone", f"for rclone target {spec}")


def ssh_cmd(host, cmd, **kw):
    need("ssh", f"to reach {host}")
    kw.setdefault("text", True)
    kw.setdefault("capture_output", True)
    return run(["ssh", "-o", "BatchMode=yes", host, cmd], **kw)


def rclone(*args, **kw):
    need("rclone", "for this rclone operation")
    return run(["rclone", *RCLONE_FLAGS, *args], **kw)


def list_file(rels):
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", prefix="gphotos-", delete=False)
    f.write("\n".join(rels) + "\n")
    f.close()
    return f.name


def transfer(src, dst, rels, dry_run=False, chmod=None):
    """Copy src/<rel> -> dst/<rel> for each rel, add-only: an existing file at the
    destination is never replaced. Returns the number of files considered."""
    rels = list(rels)
    if not rels:
        return 0
    (ss, sh, sp), (ds, dh, dp) = parse(src), parse(dst)
    requires(src)
    requires(dst)
    if ss == "local" and ds == "local":
        for rel in rels:
            a, b = Path(sp) / rel, Path(dp) / rel
            if b.exists():
                continue
            if dry_run:
                print(f"would copy {a} -> {b}")
                continue
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(a, b)
        return len(rels)
    if {ss, ds} <= {"local", "ssh"} and not (ss == "ssh" and ds == "ssh"):
        if ds == "ssh" and not dry_run:
            ssh_cmd(dh, f"mkdir -p {shlex.quote(dp)}")
        if ds == "local" and not dry_run:
            Path(dp).mkdir(parents=True, exist_ok=True)
        lst = list_file(rels)
        try:
            cmd = ["rsync", "-a", "--ignore-existing", "--files-from", lst, "-e", SSH_OPTS]
            if chmod and ds == "ssh":
                cmd.append(f"--chmod={chmod}")
            if dry_run:
                cmd[1:1] = ["--dry-run", "-v"]
            run(cmd + [f"{src if ss == 'local' else sh + ':' + sp}/",
                       f"{dst if ds == 'local' else dh + ':' + dp}/"])
        finally:
            os.unlink(lst)
        return len(rels)
    if ss == "ssh" and ds == "ssh" and sh == dh:
        lines = ["set -e"]
        for rel in rels:
            a, b = f"{sp}/{rel}", f"{dp}/{rel}"
            lines.append(f"mkdir -p {shlex.quote(str(PurePosixPath(b).parent))}")
            qa, qb = shlex.quote(a), shlex.quote(b)
            lines.append(f"[ -e {qb} ] || " + (f"echo would copy {qa}" if dry_run else f"cp -p {qa} {qb}"))
        ssh_cmd(sh, "sh -s", input="\n".join(lines) + "\n", capture_output=False)
        return len(rels)
    if "ssh" not in (ss, ds):
        lst = list_file(rels)
        try:
            rclone("copy", "--ignore-existing", "--files-from", lst, *(["--dry-run"] if dry_run else []),
                   rclone_arg(src), rclone_arg(dst))
        finally:
            os.unlink(lst)
        return len(rels)
    # Mixed ssh <-> other host/remote: go through a local temp dir.
    with tempfile.TemporaryDirectory(prefix="gphotos-xfer-") as tmp:
        transfer(src, tmp, rels)
        transfer(tmp, dst, rels, dry_run=dry_run, chmod=chmod)
    return len(rels)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_many(root, rels):
    """{rel: sha256} for files under a target root; missing files are omitted.
    rclone remotes are hashed with --download (only used for size collisions)."""
    s, h, p = parse(root)
    out = {}
    rels = list(rels)
    if s == "local":
        for rel in rels:
            f = Path(p) / rel
            if f.is_file():
                out[rel] = sha256_file(f)
    elif s == "ssh":
        for i in range(0, len(rels), 200):
            chunk = rels[i:i + 200]
            cmd = f"cd {shlex.quote(p)} && sha256sum -- " + " ".join(shlex.quote(r) for r in chunk)
            r = ssh_cmd(h, cmd, check=False)
            for line in r.stdout.splitlines():
                digest, _, rel = line.partition(" ")
                out[rel[1:] if rel[:1] in ("*", " ") else rel] = digest
    else:
        lst = list_file(rels)
        try:
            r = rclone("hashsum", "sha256", "--download", "--files-from", lst, rclone_arg(root),
                       check=False, text=True, capture_output=True)
        finally:
            os.unlink(lst)
        for line in r.stdout.splitlines():
            digest, _, rel = line.partition("  ")
            if rel:
                out[rel] = digest
    return out


def rclone_check(local_root, dst, rels):
    """Rels that `rclone check --one-way` confirms at dst (hash where both sides
    have a common one, else size)."""
    lst = list_file(rels)
    try:
        r = rclone("check", "--one-way", "--combined", "-", "--files-from", lst,
                   rclone_arg(str(local_root)), rclone_arg(dst), check=False, text=True, capture_output=True)
    finally:
        os.unlink(lst)
    return {line[2:] for line in r.stdout.splitlines() if line.startswith("= ")}


def verify(dst, local_root, expected):
    """Set of rels whose copy at dst is confirmed. expected: {rel: sha256}."""
    if parse(dst)[0] == "rclone":
        return rclone_check(local_root, dst, list(expected))
    got = sha256_many(dst, expected)
    return {rel for rel, d in expected.items() if got.get(rel) == d}


def _pruned(rel):
    return any(part in PRUNE_DIRS or part.startswith(".Trash-") for part in PurePosixPath(rel).parts[:-1])


def _rclone_mtime(s):
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def list_files(root):
    """Yield (rel, size, mtime) for every regular file under a target root."""
    s, h, p = parse(root)
    requires(root)
    if s == "local":
        for d, dirs, files in os.walk(p):
            dirs[:] = [x for x in dirs if x not in PRUNE_DIRS and not x.startswith(".Trash-")]
            for f in files:
                full = os.path.join(d, f)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                yield os.path.relpath(full, p), st.st_size, st.st_mtime
    elif s == "ssh":
        prune = " -o ".join(f"-name {shlex.quote(n)}" for n in [*PRUNE_DIRS, ".Trash-*"])
        cmd = (f"find {shlex.quote(p)} \\( {prune} \\) -prune -o -type f -printf '%s\\t%T@\\t%P\\n' "
               "2>/dev/null || true")
        for line in ssh_cmd(h, cmd).stdout.splitlines():
            size, mtime, rel = line.split("\t", 2)
            yield rel, int(size), float(mtime)
    else:
        r = rclone("lsjson", "-R", "--files-only", "--no-mimetype", rclone_arg(root),
                   text=True, capture_output=True, check=False)
        if r.returncode != 0:
            if "directory not found" in r.stderr:
                return  # a root that does not exist yet holds nothing
            sys.exit(f"error: rclone lsjson {root} failed:\n{r.stderr.strip()}")
        for e in json.loads(r.stdout or "[]"):
            if not _pruned(e["Path"]):
                yield e["Path"], int(e["Size"]), _rclone_mtime(e.get("ModTime", ""))


def write_text(spec, body):
    s, h, p = parse(spec)
    if s == "local":
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        Path(p).write_text(body)
    elif s == "ssh":
        parent = str(PurePosixPath(p).parent)
        ssh_cmd(h, f"mkdir -p {shlex.quote(parent)} && cat > {shlex.quote(p)}", input=body)
    else:
        rclone("rcat", rclone_arg(spec), input=body, text=True)


def fetch(spec, local_dir):
    """Copy one file named by a target spec into local_dir; return the local path."""
    parent, name = spec.rsplit("/", 1)
    transfer(parent, str(local_dir), [name])
    return Path(local_dir) / name


# ---------------------------------------------------------------- profile + db

def config_path(cli):
    cands = []
    if cli:
        return Path(os.path.expanduser(cli))
    if os.environ.get("GPHOTOS_BACKUP_CONFIG"):
        return Path(os.path.expanduser(os.environ["GPHOTOS_BACKUP_CONFIG"]))
    if os.environ.get("CLAUDE_USER_DATA"):
        cands.append(Path(os.environ["CLAUDE_USER_DATA"]) / "google-photos" / "backup-profiles.json")
    cands.append(Path.home() / ".claude-user-data" / "google-photos" / "backup-profiles.json")
    for c in cands:
        if c.is_file():
            return c
    sys.exit("error: no profile file found; pass --config, set $GPHOTOS_BACKUP_CONFIG, or create "
             + " or ".join(str(c) for c in cands))


def per_kind(value, key):
    if value is None:
        return None
    if isinstance(value, str):
        return {k: join(value, KIND_DIRS[k]) for k in KINDS}
    missing = [k for k in KINDS if k not in value]
    if missing:
        sys.exit(f"error: profile {key!r} lacks {', '.join(missing)}")
    return {k: norm(value[k]) for k in KINDS}


def load_profile(cfg_file, name):
    if not cfg_file.is_file():
        sys.exit(f"error: profile file {cfg_file} does not exist")
    profiles = json.loads(cfg_file.read_text()).get("profiles", {})
    if not profiles:
        sys.exit(f"error: {cfg_file} has no profiles")
    if name is None:
        if len(profiles) != 1:
            sys.exit(f"error: pass --profile; {cfg_file} has: {', '.join(profiles)}")
        name = next(iter(profiles))
    if name not in profiles:
        sys.exit(f"error: unknown profile {name!r}; have: {', '.join(profiles)}")
    p = dict(profiles[name])
    p["name"] = name
    for k in ("state_db", "staging_dir"):
        if k not in p:
            sys.exit(f"error: profile {name!r} needs {k!r}")
        p[k] = os.path.abspath(os.path.expanduser(p[k]))
    p["primary"] = per_kind(p.get("primary"), "primary")
    p["offsite"] = per_kind(p.get("offsite"), "offsite")
    p["dedup_roots"] = [norm(r) for r in p.get("dedup_roots", [])]
    p.setdefault("rsync_chmod", "D775,F664")
    RCLONE_FLAGS[:] = list(p.get("rclone_flags", []))
    return p


def need_primary(profile):
    if not profile["primary"]:
        sys.exit(f"error: profile {profile['name']!r} has no 'primary' target")
    return profile["primary"]


def open_db(profile):
    Path(profile["state_db"]).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(profile["state_db"])
    con.executescript(SCHEMA)
    con.commit()
    return con


# ---------------------------------------------------------------- dating + hashing

def kind_of(name):
    ext = PurePosixPath(name).suffix.lower()
    return "photo" if ext in PHOTO_EXT else "video" if ext in VIDEO_EXT else "other"


# Common phone/camera names: IMG_20250828_125952.jpg, VID20250828125952.mp4,
# PXL_20250828_125952123.jpg (Y-M-D), and 28082025_125952.mp4 (D-M-Y).
NAME_DATES = [
    (re.compile(r"(20\d{2})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})"), "ymd"),
    (re.compile(r"(\d{2})(\d{2})(20\d{2})_(\d{2})(\d{2})(\d{2})"), "dmy"),
]


def date_from_name(name):
    for rx, order in NAME_DATES:
        for m in rx.finditer(name):
            g = list(map(int, m.groups()))
            y, mo, d = (g[0], g[1], g[2]) if order == "ymd" else (g[2], g[1], g[0])
            try:
                return dt.datetime(y, mo, d, g[3], g[4], g[5]).isoformat()
            except ValueError:
                continue
    return None


DATE_TAGS = ("DateTimeOriginal", "CreateDate", "MediaCreateDate", "TrackCreateDate")


def exif_dates(paths):
    """{path: ISO date} from exiftool, batched; {} without exiftool."""
    out = {}
    if not paths or not have_exiftool():
        return out
    for i in range(0, len(paths), 500):
        r = subprocess.run(["exiftool", "-j", "-q", "-d", "%Y-%m-%dT%H:%M:%S",
                            *(f"-{t}" for t in DATE_TAGS), *paths[i:i + 500]],
                           text=True, capture_output=True)
        try:
            recs = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            continue
        for rec in recs:
            for t in DATE_TAGS:
                v = rec.get(t)
                if isinstance(v, str) and v[:4].isdigit() and not v.startswith("0000"):
                    out[rec["SourceFile"]] = v
                    break
    return out


def pixel_hashes(paths):
    """{path: SHA-256 of image/media data} via exiftool ImageDataHash; {} without it."""
    out = {}
    if not paths or not have_exiftool():
        return out
    for i in range(0, len(paths), 500):
        r = subprocess.run(["exiftool", "-j", "-q", "-ImageDataHash", "-api", "ImageHashType=SHA256",
                            *paths[i:i + 500]], text=True, capture_output=True)
        try:
            recs = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            continue
        for rec in recs:
            if rec.get("ImageDataHash"):
                out[rec["SourceFile"]] = rec["ImageDataHash"]
    return out


def known_pixel_hash(con, sha, staged_path, dest_path, tmpdir):
    """Pixel hash of a kept item: cached, else from its staged copy, else fetched
    once from its primary copy."""
    row = con.execute("SELECT pixel_sha256 FROM items WHERE sha256=?", (sha,)).fetchone()
    if row and row[0]:
        return row[0]
    if staged_path and Path(staged_path).is_file():
        ph = pixel_hashes([staged_path]).get(staged_path)
    elif dest_path:
        sub = Path(tmpdir) / sha[:12]
        sub.mkdir(exist_ok=True)
        try:
            local = fetch(dest_path, sub)
        except (subprocess.CalledProcessError, OSError):
            shutil.rmtree(sub, ignore_errors=True)
            return None
        ph = pixel_hashes([str(local)]).get(str(local))
        shutil.rmtree(sub, ignore_errors=True)
    else:
        return None
    if ph:
        con.execute("UPDATE items SET pixel_sha256=? WHERE sha256=?", (ph, sha))
    return ph


def sha256_member(zf, info):
    h = hashlib.sha256()
    with zf.open(info) as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def dest_hashes_for_sizes(con, sizes):
    """Hash indexed dedup files whose size matches a candidate (cached), and
    return every known dedup-file hash."""
    sizes = list(sizes)
    rows = []
    for i in range(0, len(sizes), 900):
        chunk = sizes[i:i + 900]
        rows += con.execute(f"SELECT path, root, rel FROM dest_files WHERE sha256 IS NULL AND size IN "
                            f"({','.join('?' * len(chunk))})", chunk).fetchall()
    by_root = {}
    for path, root, rel in rows:
        by_root.setdefault(root, []).append(rel)
    for root, rels in by_root.items():
        for rel, digest in sha256_many(root, rels).items():
            con.execute("UPDATE dest_files SET sha256=? WHERE path=?", (digest, join(root, rel)))
    con.commit()
    return {r[0] for r in con.execute("SELECT sha256 FROM dest_files WHERE sha256 IS NOT NULL")}


def unique_name(local_dir, name, taken, dest_dir=None, dest_names=frozenset()):
    """A name free in staging, in this run, and at dest_dir (per the index and
    the manifest), so an add-only copy never meets a different file of that name."""
    stem, suffix = PurePosixPath(name).stem, PurePosixPath(name).suffix
    p, n = local_dir / name, 1
    while p.exists() or str(p) in taken or (dest_dir and join(dest_dir, p.name) in dest_names):
        p = local_dir / f"{stem}_{n}{suffix}"
        n += 1
    taken.add(str(p))
    return p


# ---------------------------------------------------------------- commands

def cmd_index_dest(profile, con, args):
    if not profile["dedup_roots"]:
        sys.exit("error: profile has no 'dedup_roots' to index")
    report = {}
    for root in profile["dedup_roots"]:
        seen = changed = 0
        for rel, size, mtime in list_files(root):
            seen += 1
            path = join(root, rel)
            row = con.execute("SELECT size, mtime FROM dest_files WHERE path=?", (path,)).fetchone()
            if row != (size, mtime):
                changed += 1
                con.execute("INSERT OR REPLACE INTO dest_files(path,root,rel,size,mtime,sha256) "
                            "VALUES (?,?,?,?,?,NULL)", (path, root, rel, size, mtime))
        con.commit()
        report[root] = {"files": seen, "new_or_changed": changed}
    print(json.dumps({"dest_files_indexed": report}, indent=2))


def hash_zips(zips, con=None, run_id=None):
    members = []
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                digest = sha256_member(zf, info)
                members.append((z, info, digest))
                if con is not None:
                    con.execute("INSERT OR IGNORE INTO sightings VALUES (?,?,?,?)",
                                (digest, z.name, info.filename, run_id))
        log(f"hashed {z.name}")
    return members


def cmd_ingest(profile, con, args):
    zips = [Path(z).resolve() for z in args.zips]
    for z in zips:
        if not zipfile.is_zipfile(z):
            sys.exit(f"error: {z} is not a readable zip")
    for r in profile["dedup_roots"]:
        requires(r)
    known = {r[0] for r in con.execute("SELECT sha256 FROM items UNION SELECT sha256 FROM variants")}
    check_dest = profile["dedup_roots"] and not args.skip_dedup_check

    if args.dry_run:
        members = hash_zips(zips)
        fresh = {}
        for _, info, d in members:
            if d not in known and d not in fresh:
                fresh[d] = info
        on_dest = set()
        if check_dest and fresh:
            hashes = dest_hashes_for_sizes(con, {i.file_size for i in fresh.values()})
            on_dest = {d for d in fresh if d in hashes}
        new = {d: i for d, i in fresh.items() if d not in on_dest}
        already = sum(d in known for _, _, d in members)
        print(json.dumps({"dry_run": True, "zip_members": len(members), "already_in_manifest": already,
                          "duplicates_within_zips": len(members) - already - len(fresh),
                          "already_at_dedup_roots": len(on_dest), "new": len(new),
                          "new_bytes": sum(i.file_size for i in new.values()),
                          "new_by_kind": {k: sum(kind_of(i.filename) == k for i in new.values()) for k in KINDS},
                          "sample_new": sorted(PurePosixPath(i.filename).name for i in new.values())[:15]},
                         indent=2))
        return

    primary = need_primary(profile)
    started = now_iso()
    # Rows left 'staged' by a failed run whose files are gone never reached the
    # primary: forget them so this run extracts them again.
    stale = [r[0] for r in con.execute("SELECT sha256, staged_path FROM items WHERE status='staged'")
             if not (r[1] and Path(r[1]).exists())]
    if stale:
        con.executemany("DELETE FROM items WHERE sha256=?", [(d,) for d in stale])
        known -= set(stale)
        log(f"forgot {len(stale)} staged item(s) whose files are gone; re-extracting")
    run_id = con.execute("INSERT INTO runs(started_at, zips) VALUES (?,?)",
                         (started, json.dumps([z.name for z in zips]))).lastrowid

    # Pass 1: hash every member in place.
    members = hash_zips(zips, con, run_id)
    fresh = {}
    for z, info, d in members:
        if d not in known and d not in fresh:
            fresh[d] = (z, info)
    on_dest = set()
    if check_dest and fresh:
        hashes = dest_hashes_for_sizes(con, {i.file_size for _, i in fresh.values()})
        on_dest = {d for d in fresh if d in hashes}
    new = {d: v for d, v in fresh.items() if d not in on_dest}
    already = sum(d in known for _, _, d in members)

    # Pass 2: extract only the new members (basename only; archive paths are not trusted).
    staging = Path(profile["staging_dir"])
    incoming = staging / "_incoming" / f"run-{run_id:04d}"
    incoming.mkdir(parents=True, exist_ok=True)
    extracted, open_zips = {}, {}
    try:
        for d, (z, info) in new.items():
            zf = open_zips.setdefault(z, zipfile.ZipFile(z))
            tmp = incoming / f"{d[:12]}_{PurePosixPath(info.filename).name}"
            with zf.open(info) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            extracted[d] = tmp
    finally:
        for zf in open_zips.values():
            zf.close()

    # Variant rule: same original name as a kept item and identical media data
    # (Google rewrote only the metadata) -> record in `variants`, keep nothing.
    by_name = {}
    for sha, name, staged, dest in con.execute("SELECT sha256, original_name, staged_path, dest_path FROM items"):
        by_name.setdefault(name, []).append((sha, staged, dest))
    cands = {d: p for d, p in extracted.items()
             if kind_of(p.name) in ("photo", "video") and PurePosixPath(new[d][1].filename).name in by_name}
    variants = 0
    if cands and have_exiftool():
        ph_new = pixel_hashes([str(p) for p in cands.values()])
        tmpdir = incoming / "_known"
        tmpdir.mkdir(exist_ok=True)
        for d, p in cands.items():
            ph = ph_new.get(str(p))
            if not ph:
                continue
            name = PurePosixPath(new[d][1].filename).name
            match = next((sha for sha, staged, dest in by_name[name]
                          if known_pixel_hash(con, sha, staged, dest, tmpdir) == ph), None)
            if match:
                con.execute("INSERT OR IGNORE INTO variants VALUES (?,?,?,?,?,?,?,?)",
                            (d, match, name, new[d][1].file_size, ph, new[d][0].name, run_id, started))
                p.unlink()
                del extracted[d]
                variants += 1
        shutil.rmtree(tmpdir, ignore_errors=True)

    exif = exif_dates([str(p) for p in extracted.values()])
    taken_names = set()
    dest_names = {r[0] for r in con.execute("SELECT path FROM dest_files")} | \
                 {r[0] for r in con.execute("SELECT dest_path FROM items WHERE dest_path IS NOT NULL")}
    bytes_new = 0
    for d, tmp in extracted.items():
        z, info = new[d]
        name = PurePosixPath(info.filename).name
        taken, source = exif.get(str(tmp)), "exif"
        if not taken:
            taken, source = date_from_name(name), "filename"
        if not taken:
            taken, source = dt.datetime(*info.date_time).isoformat(), "zip-mtime"
        kind = kind_of(name)
        month = taken[:7]
        local_dir = staging / kind / month
        local_dir.mkdir(parents=True, exist_ok=True)
        target = unique_name(local_dir, name, taken_names, join(primary[kind], month), dest_names)
        tmp.rename(target)
        bytes_new += info.file_size
        con.execute("INSERT INTO items(sha256,size,kind,original_name,stored_name,taken_at,date_source,"
                    "status,staged_path,first_zip,first_run) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d, info.file_size, kind, name, target.name, taken, source, "staged",
                     str(target), z.name, run_id))
    shutil.rmtree(incoming, ignore_errors=True)
    con.execute("UPDATE runs SET members=?, new_items=?, already_known=?, on_dest=?, variants=?, bytes_new=? "
                "WHERE id=?", (len(members), len(extracted), already, len(on_dest), variants, bytes_new, run_id))
    con.commit()
    print(json.dumps({"run": run_id, "zip_members": len(members), "already_in_manifest": already,
                      "duplicates_within_zips": len(members) - already - len(fresh),
                      "already_at_dedup_roots": len(on_dest), "pixel_identical_variants": variants,
                      "new": len(extracted), "new_bytes": bytes_new, "staging": str(staging)}, indent=2))


def cmd_push(profile, con, args):
    primary = need_primary(profile)
    rows = con.execute("SELECT sha256, kind, taken_at, staged_path, stored_name FROM items "
                       "WHERE status='staged'").fetchall()
    if not rows:
        print(json.dumps({"pushed": 0}))
        return
    staging = Path(profile["staging_dir"])
    ok, now = 0, now_iso()
    for kind in KINDS:
        mine = [r for r in rows if r[1] == kind]
        if not mine:
            continue
        expected = {f"{r[2][:7]}/{r[4]}": r[0] for r in mine}
        transfer(str(staging / kind), primary[kind], expected, dry_run=args.dry_run,
                 chmod=profile["rsync_chmod"])
        if args.dry_run:
            continue
        for rel in verify(primary[kind], staging / kind, expected):
            con.execute("UPDATE items SET status='pushed', dest_path=?, pushed_at=? WHERE sha256=?",
                        (join(primary[kind], rel), now, expected[rel]))
            ok += 1
    con.commit()
    if args.dry_run:
        print(json.dumps({"dry_run": True, "would_push": len(rows)}))
        return
    print(json.dumps({"staged": len(rows), "pushed_and_verified": ok, "mismatched_or_missing": len(rows) - ok}))


def cmd_offsite(profile, con, args):
    need("rclone", "for the offsite command")
    if args.dest:
        offsite = per_kind(args.dest, "--dest")
    elif profile["offsite"]:
        offsite = profile["offsite"]
    else:
        sys.exit(f"error: profile {profile['name']!r} has no 'offsite' target (or pass --dest)")
    for spec in offsite.values():
        rclone_arg(spec)  # rejects ssh: targets early
    q = "SELECT sha256, kind, taken_at, staged_path, stored_name, dest_path FROM items " \
        "WHERE status='pushed' AND offsite_at IS NULL"
    rows = con.execute(q + (" AND first_run=?" if args.only_run else ""),
                       [args.only_run] if args.only_run else []).fetchall()
    if not rows:
        print(json.dumps({"to_offsite": 0}))
        return
    staging = Path(profile["staging_dir"])

    # Items whose staged copy is gone are fetched back from the primary, one
    # transfer per primary directory, and re-hashed, so the offsite copy is
    # always checked against a verified local file.
    need_fetch = [(r[0], staging / r[1] / r[2][:7] / r[4], r[5]) for r in rows
                  if not (r[3] and Path(r[3]).is_file() and Path(r[3]) == staging / r[1] / r[2][:7] / r[4])]
    if need_fetch and not args.dry_run:
        groups = {}
        for digest, local, dest in need_fetch:
            parent, name = dest.rsplit("/", 1)
            groups.setdefault((parent, local.parent), []).append(name)
        for (parent, local_dir), names in groups.items():
            local_dir.mkdir(parents=True, exist_ok=True)
            transfer(parent, str(local_dir), names)
        for digest, local, dest in need_fetch:
            if local.is_file() and sha256_file(local) == digest:
                continue
            # One retry for a bad local copy; a second mismatch means the primary copy differs.
            local.unlink(missing_ok=True)
            fetch(dest, local.parent)
            if sha256_file(local) != digest:
                sys.exit(f"error: primary copy {dest} does not match its manifest hash {digest[:12]}; "
                         "not sending it offsite")
            log(f"re-fetched bad local copy {local.name}")
        log(f"fetched {len(need_fetch)} file(s) from the primary ({len(groups)} transfer(s))")
    elif need_fetch:
        log(f"dry run: {len(need_fetch)} file(s) would first be fetched back from the primary")

    ok, now = 0, now_iso()
    for kind in KINDS:
        mine = [r for r in rows if r[1] == kind]
        if not mine:
            continue
        rels = [f"{r[2][:7]}/{r[4]}" for r in mine]
        src, dst = str(staging / kind), offsite[kind]
        lst = list_file(rels)
        try:
            rclone("copy", "--ignore-existing", "--transfers", "4", "--files-from", lst,
                   *(["--dry-run"] if args.dry_run else []), rclone_arg(src), rclone_arg(dst))
        finally:
            os.unlink(lst)
        if args.dry_run:
            continue
        good = rclone_check(src, dst, rels)
        for r, rel in zip(mine, rels):
            if rel in good:
                con.execute("UPDATE items SET offsite_path=?, offsite_at=? WHERE sha256=?",
                            (join(dst, rel), now, r[0]))
                ok += 1
    con.commit()
    if args.dry_run:
        print(json.dumps({"dry_run": True, "would_copy": len(rows)}))
        return
    print(json.dumps({"to_offsite": len(rows), "copied_and_verified": ok, "failed": len(rows) - ok}))


def volume_cfg(profile):
    v = dict(profile.get("volume") or {})
    v.setdefault("label_prefix", profile["name"].upper())
    v.setdefault("capacity_bytes", 25_000_000_000)
    v.setdefault("reserve_bytes", 1_000_000_000)
    return v


def cmd_volume_plan(profile, con, args):
    v = volume_cfg(profile)
    cap = int(args.capacity_gb * 1e9) if args.capacity_gb else int(v["capacity_bytes"])
    usable = cap - int(v["reserve_bytes"])
    if usable <= 0:
        sys.exit("error: reserve_bytes leaves no usable capacity")
    rows = con.execute("SELECT sha256, size FROM items WHERE status='pushed' AND volume IS NULL "
                       "ORDER BY taken_at, sha256").fetchall()
    vol = con.execute("SELECT label, bytes FROM volumes WHERE sealed=0 ORDER BY label DESC LIMIT 1").fetchone()
    vol = list(vol) if vol else None
    count = con.execute("SELECT COUNT(*) FROM volumes").fetchone()[0]
    created = now_iso()
    oversize = []
    for digest, size in rows:
        if size > usable:
            oversize.append(digest)
            continue
        if vol is None or vol[1] + size > usable:
            if vol is not None:
                con.execute("UPDATE volumes SET sealed=1 WHERE label=?", (vol[0],))
            count += 1
            vol = [f"{v['label_prefix']}-{count:03d}", 0]
            con.execute("INSERT INTO volumes(label, created_at, capacity, bytes) VALUES (?,?,?,0)",
                        (vol[0], created, cap))
        con.execute("UPDATE items SET volume=? WHERE sha256=?", (vol[0], digest))
        vol[1] += size
        con.execute("UPDATE volumes SET bytes=? WHERE label=?", (vol[1], vol[0]))
    for (label,) in con.execute("SELECT label FROM volumes").fetchall():
        first, last = con.execute("SELECT MIN(taken_at), MAX(taken_at) FROM items WHERE volume=?",
                                  (label,)).fetchone()
        con.execute("UPDATE volumes SET first_taken=?, last_taken=? WHERE label=?", (first, last, label))
    con.commit()
    cols = ("label", "bytes", "capacity", "first_taken", "last_taken", "sealed", "staged_path", "burned_at")
    vols = [dict(zip(cols, r)) for r in con.execute(f"SELECT {', '.join(cols)} FROM volumes ORDER BY label")]
    print(json.dumps({"assigned": len(rows) - len(oversize), "too_big_for_a_volume": oversize,
                      "volumes": vols}, indent=2))


def cmd_volume_stage(profile, con, args):
    v = volume_cfg(profile)
    if not v.get("stage_root"):
        sys.exit("error: profile needs volume.stage_root (a target spec) to stage volumes")
    label = args.label
    vol = con.execute("SELECT label, first_taken, last_taken FROM volumes WHERE label=?", (label,)).fetchone()
    if not vol:
        sys.exit(f"error: no volume {label!r}; run volume-plan first")
    rows = con.execute("SELECT dest_path, sha256, kind, taken_at, original_name FROM items WHERE volume=? "
                       "ORDER BY taken_at", (label,)).fetchall()
    root = join(norm(v["stage_root"]), label)
    # Layout on the disc: <kind>/<YYYY-MM>/<stored name>; one transfer per source root.
    groups, sums = {}, []
    manifest = ["sha256\tkind\ttaken_at\toriginal_name\tpath_on_disc"]
    for dest, digest, kind, taken, orig in rows:
        month_dir, name = dest.rsplit("/", 1)
        src_root = month_dir.rsplit("/", 1)[0]
        rel = f"{taken[:7]}/{name}"
        groups.setdefault((src_root, kind), []).append(rel)
        sums.append(f"{digest}  {kind}/{rel}")
        manifest.append(f"{digest}\t{kind}\t{taken}\t{orig}\t{kind}/{rel}")
    for (src_root, kind), rels in groups.items():
        transfer(src_root, join(root, kind), rels)
    title = profile.get("title") or profile["name"]
    readme = (f"{title} - optical archive volume {label}\n"
              f"Dates: {vol[1]} to {vol[2]}\nFiles: {len(rows)}\n"
              f"Verify: sha256sum -c SHA256SUMS\nWritten {dt.date.today().isoformat()}\n")
    for name, body in (("SHA256SUMS", "\n".join(sums) + "\n"), ("MANIFEST.tsv", "\n".join(manifest) + "\n"),
                       ("README.txt", readme)):
        write_text(join(root, name), body)
    if args.seal:
        con.execute("UPDATE volumes SET sealed=1 WHERE label=?", (label,))
    con.execute("UPDATE volumes SET staged_path=? WHERE label=?", (root, label))
    con.commit()
    vdir = Path(profile["state_db"]).parent / "volumes"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / f"{label}.tsv").write_text("\n".join(manifest) + "\n")
    print(json.dumps({"label": label, "files": len(rows), "staged_at": root, "sealed": bool(args.seal)}))


def cmd_status(profile, con, args):
    q = lambda s: con.execute(s).fetchall()
    print(json.dumps({
        "profile": profile["name"],
        "items_by_status": dict(q("SELECT status, COUNT(*) FROM items GROUP BY status")),
        "bytes_by_kind": dict(q("SELECT kind, SUM(size) FROM items GROUP BY kind")),
        "date_sources": dict(q("SELECT date_source, COUNT(*) FROM items GROUP BY date_source")),
        "variants_recorded": q("SELECT COUNT(*) FROM variants")[0][0],
        "dest_files_indexed": q("SELECT COUNT(*) FROM dest_files")[0][0],
        "pushed_not_offsite": q("SELECT COUNT(*) FROM items WHERE status='pushed' AND offsite_at IS NULL")[0][0],
        "unassigned_to_volume": q("SELECT COUNT(*) FROM items WHERE status='pushed' AND volume IS NULL")[0][0],
        "volumes": [dict(zip(("label", "bytes", "first_taken", "last_taken", "sealed", "burned_at"), r))
                    for r in q("SELECT label, bytes, first_taken, last_taken, sealed, burned_at "
                               "FROM volumes ORDER BY label")],
        "last_runs": [dict(zip(("id", "started_at", "zips", "members", "new_items", "already_known",
                                "on_dest", "variants", "bytes_new"), r))
                      for r in q("SELECT id, started_at, zips, members, new_items, already_known, on_dest, "
                                 "variants, bytes_new FROM runs ORDER BY id DESC LIMIT 5")],
    }, indent=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="profile JSON file (see lookup order above)")
    ap.add_argument("--profile", help="profile name (optional if the file has one profile)")
    ap.add_argument("--staging", help="override the profile's staging_dir for this run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ingest", help="hash zips, extract and date only new items")
    s.add_argument("zips", nargs="+")
    s.add_argument("--skip-dedup-check", action="store_true", help="ignore dedup_roots")
    s.add_argument("--dry-run", action="store_true", help="hash and classify only")
    s = sub.add_parser("push", help="copy staged items to the primary target and verify")
    s.add_argument("--dry-run", action="store_true")
    sub.add_parser("index-dest", help="index files under dedup_roots (size + mtime)")
    s = sub.add_parser("offsite", help="add-only copy of pushed items to an rclone remote")
    s.add_argument("--dest", help="override the profile's offsite target")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--only-run", type=int, help="only items first ingested by this run id")
    s = sub.add_parser("volume-plan", help="pack pushed items into optical volumes")
    s.add_argument("--capacity-gb", type=float)
    s = sub.add_parser("volume-stage", help="stage one volume with SHA256SUMS for burning")
    s.add_argument("label")
    s.add_argument("--seal", action="store_true")
    sub.add_parser("status", help="JSON summary")
    args = ap.parse_args()
    profile = load_profile(config_path(args.config), args.profile)
    if args.staging:
        profile["staging_dir"] = os.path.abspath(os.path.expanduser(args.staging))
    con = open_db(profile)
    {"ingest": cmd_ingest, "push": cmd_push, "index-dest": cmd_index_dest, "offsite": cmd_offsite,
     "volume-plan": cmd_volume_plan, "volume-stage": cmd_volume_stage,
     "status": cmd_status}[args.cmd](profile, con, args)


if __name__ == "__main__":
    main()
