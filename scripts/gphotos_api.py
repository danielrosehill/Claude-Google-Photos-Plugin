# /// script
# requires-python = ">=3.10"
# dependencies = ["google-auth-oauthlib>=1.2", "requests>=2.31"]
# ///
"""Google Photos from the command line: albums and uploads (Library API) and picking existing photos (Picker API).

    uv run gphotos_api.py auth   --client-secret client.json   # once per account; browser consent
    uv run gphotos_api.py list                                  # albums this tool created
    uv run gphotos_api.py create "Album title"                  # reuses an app album with the same title
    uv run gphotos_api.py upload "Album title" a.png b.jpg ...  # creates the album if needed; skips files already added
    uv run gphotos_api.py pick OUT_DIR [--max 200]              # opens Google's picker; downloads what you select
    uv run gphotos_api.py whoami                                # which account / state dir is in use

Global: --account NAME (a profile account, see references/profile.md). Output is JSON on stdout, progress on stderr.

What the APIs allow (since 2025-03-31): the Library API only reads and edits items and albums this app created,
so it can't list or download the rest of the library, can't add to albums made in the Photos app and can't share.
The Picker API reaches any photo or video, but only the ones the user selects by hand in each session.
Downloads through the picker drop the photo's location metadata (Google's =d behaviour); videos come as =dv.
"""
import argparse
import hashlib
import json
import mimetypes
import os
import sys
import time
import webbrowser
from pathlib import Path

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/photoslibrary.appendonly",
    "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata",
    "https://www.googleapis.com/auth/photoslibrary.edit.appcreateddata",
    "https://www.googleapis.com/auth/photospicker.mediaitems.readonly",
]
LIB = "https://photoslibrary.googleapis.com/v1"
PICK = "https://photospicker.googleapis.com/v1"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- profile + state
def data_dir():
    for c in (os.environ.get("GOOGLE_PHOTOS_PLUGIN_HOME"),
              os.environ.get("CLAUDE_USER_DATA") and Path(os.environ["CLAUDE_USER_DATA"]) / "google-photos",
              Path.home() / ".claude-user-data" / "google-photos"):
        if c and Path(c).is_dir():
            return Path(c)
    return Path.home() / ".config" / "google-photos"


def account_dir(name):
    """State for one Google account: client.json, token.json, uploaded.json."""
    base = data_dir()
    prof = base / "profile.json"
    if prof.exists():
        p = json.loads(prof.read_text())
        accts = p.get("accounts", {})
        if not name:
            name = next((k for k, v in accts.items() if v.get("default")), next(iter(accts), None))
        if name and name in accts and accts[name].get("state_dir"):
            d = Path(os.path.expanduser(accts[name]["state_dir"]))
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            return d, name
    d = base / "accounts" / (name or "default")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d, name or "default"


def creds(acct, client_secret=None, force=False):
    d, _ = acct
    tok = d / "token.json"
    c = None if force or not tok.exists() else Credentials.from_authorized_user_file(str(tok))
    if c and set(SCOPES) - set(c.scopes or []):
        log("token lacks scopes this version needs; re-run `auth`")
        c = None if client_secret else c
    if c and c.valid:
        return c
    if c and c.expired and c.refresh_token:
        c.refresh(Request())
    else:
        secret = client_secret or (d / "client.json")
        if not Path(secret).exists():
            sys.exit(f"no token and no client secret: run `auth --client-secret <desktop client json>` (state dir {d})")
        if client_secret and Path(client_secret).resolve() != (d / "client.json").resolve():
            (d / "client.json").write_bytes(Path(client_secret).read_bytes())
            (d / "client.json").chmod(0o600)
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        c = flow.run_local_server(port=0, open_browser=True, prompt="consent",
                                  authorization_prompt_message="Approve in the browser: {url}")
    tok.write_text(c.to_json())
    tok.chmod(0o600)
    return c


def session(acct):
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {creds(acct).token}"
    return s


def check(r):
    if not r.ok:
        sys.exit(f"HTTP {r.status_code} {r.request.method} {r.url.split('?')[0]}: {r.text[:500]}")
    return r


# ---------------------------------------------------------------- Library API
def app_albums(s):
    out, tok = [], None
    while True:
        params = {"pageSize": 50, "excludeNonAppCreatedData": "true"} | ({"pageToken": tok} if tok else {})
        j = check(s.get(f"{LIB}/albums", params=params)).json()
        out += j.get("albums", [])
        tok = j.get("nextPageToken")
        if not tok:
            return out


def get_or_create(s, title):
    for a in app_albums(s):
        if title in (a.get("title"), a.get("id")):
            return a, False
    return check(s.post(f"{LIB}/albums", json={"album": {"title": title}})).json(), True


def upload(s, acct, album, files):
    state_f = acct[0] / "uploaded.json"
    state = json.loads(state_f.read_text()) if state_f.exists() else {}
    done = state.setdefault(album["id"], {})
    items, failed = [], []
    for f in map(Path, files):
        data = f.read_bytes()
        h = hashlib.sha256(data).hexdigest()
        if h in done:
            log(f"skip (already in album) {f.name}")
            continue
        mime = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        r = check(s.post(f"{LIB}/uploads", data=data, headers={
            "Content-Type": "application/octet-stream", "X-Goog-Upload-Content-Type": mime,
            "X-Goog-Upload-Protocol": "raw", "X-Goog-Upload-File-Name": f.name}))
        items.append((f, h, r.text))
    for i in range(0, len(items), 50):  # batchCreate takes at most 50
        chunk = items[i:i + 50]
        body = {"albumId": album["id"], "newMediaItems": [
            {"description": f.stem, "simpleMediaItem": {"uploadToken": t, "fileName": f.name}} for f, _, t in chunk]}
        res = check(s.post(f"{LIB}/mediaItems:batchCreate", json=body)).json().get("newMediaItemResults", [])
        for (f, h, _), r in zip(chunk, res):
            if r.get("mediaItem"):
                done[h] = r["mediaItem"]["id"]
                log(f"added {f.name}")
            else:
                failed.append({"file": f.name, "status": r.get("status")})
        state_f.write_text(json.dumps(state, indent=1))
    return len(done), failed


# ---------------------------------------------------------------- Picker API
def pick(s, out, max_items, open_browser=True, timeout=1800):
    body = {"pickingConfig": {"maxItemCount": str(max_items)}} if max_items else {}
    sess = check(s.post(f"{PICK}/sessions", json=body)).json()
    uri = sess["pickerUri"]
    log(f"Pick photos here (session {sess['id']}): {uri}")
    print(json.dumps({"picker_uri": uri, "session": sess["id"]}), flush=True)
    if open_browser:
        webbrowser.open(uri + "/autoclose")
    started = time.monotonic()
    try:
        while True:
            st = check(s.get(f"{PICK}/sessions/{sess['id']}")).json()
            if st.get("mediaItemsSet"):
                break
            poll = st.get("pollingConfig", {})
            if time.monotonic() - started > timeout:
                sys.exit("picker timed out: nothing selected")
            time.sleep(min(max(float(str(poll.get("pollInterval", "5s")).rstrip("s")), 2), 15))
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        got, tok = [], None
        while True:
            params = {"sessionId": sess["id"], "pageSize": 100} | ({"pageToken": tok} if tok else {})
            j = check(s.get(f"{PICK}/mediaItems", params=params)).json()
            for it in j.get("mediaItems", []):
                mf = it.get("mediaFile", {})
                suffix = "=dv" if it.get("type") == "VIDEO" else "=d"
                name = mf.get("filename") or f"{it['id']}{mimetypes.guess_extension(mf.get('mimeType', '')) or ''}"
                dest = out / name
                n = 1
                while dest.exists():
                    dest = out / f"{Path(name).stem}-{n}{Path(name).suffix}"
                    n += 1
                with s.get(mf["baseUrl"] + suffix, stream=True, timeout=600) as r:
                    check(r)
                    with open(dest, "wb") as fh:
                        for chunk in r.iter_content(1 << 20):
                            fh.write(chunk)
                if it.get("createTime"):
                    ts = time.mktime(time.strptime(it["createTime"][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                    os.utime(dest, (ts, ts))
                got.append({"file": str(dest), "type": it.get("type"), "created": it.get("createTime")})
                log(f"downloaded {dest.name}")
            tok = j.get("nextPageToken")
            if not tok:
                break
        return got
    finally:
        s.delete(f"{PICK}/sessions/{sess['id']}")


# ---------------------------------------------------------------- CLI
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--account", help="profile account name (default: the profile's default account)")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("auth").add_argument("--client-secret")
    sp.add_parser("whoami")
    sp.add_parser("list")
    sp.add_parser("create").add_argument("title")
    u = sp.add_parser("upload")
    u.add_argument("title")
    u.add_argument("files", nargs="+")
    k = sp.add_parser("pick")
    k.add_argument("out_dir")
    k.add_argument("--max", type=int, default=0, help="max items to select (Google's cap is 2000)")
    k.add_argument("--no-browser", action="store_true", help="only print the picker link")
    a = p.parse_args()
    acct = account_dir(a.account)
    if a.cmd == "auth":
        creds(acct, a.client_secret, force=True)
        print(json.dumps({"ok": True, "account": acct[1], "state_dir": str(acct[0])}))
    elif a.cmd == "whoami":
        print(json.dumps({"account": acct[1], "state_dir": str(acct[0]), "data_dir": str(data_dir()),
                          "token": (acct[0] / "token.json").exists()}))
    elif a.cmd == "list":
        s = session(acct)
        print(json.dumps([{k: x.get(k) for k in ("id", "title", "mediaItemsCount", "productUrl")}
                          for x in app_albums(s)], indent=1))
    elif a.cmd == "create":
        alb, new = get_or_create(session(acct), a.title)
        print(json.dumps({"id": alb["id"], "title": alb["title"], "url": alb.get("productUrl"), "created": new}))
    elif a.cmd == "upload":
        s = session(acct)
        alb, new = get_or_create(s, a.title)
        n, failed = upload(s, acct, alb, a.files)
        print(json.dumps({"id": alb["id"], "title": alb["title"], "url": alb.get("productUrl"), "created": new,
                          "items_added_by_this_tool": n, "failed": failed}))
        sys.exit(1 if failed else 0)
    elif a.cmd == "pick":
        got = pick(session(acct), a.out_dir, a.max, open_browser=not a.no_browser)
        print(json.dumps({"downloaded": len(got), "items": got}))


if __name__ == "__main__":
    main()
