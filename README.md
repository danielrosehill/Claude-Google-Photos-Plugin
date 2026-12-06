# Claude Google Photos Plugin

A Claude Code plugin that covers as much of Google Photos as Google still allows, mixing three routes:

- the **Photos Library API** for creating albums and uploading into them;
- the **Photos Picker API** for downloading existing photos the user selects;
- a **signed-in Chrome** for everything the APIs dropped in 2025: downloading or sharing any album, adding to albums
  made in the app, and unattended incremental backup.

| Skill | Does |
|---|---|
| `setup-credentials` | Cloud project, enables both APIs, Desktop OAuth client, consent, token |
| `albums` | Create an album and upload local images or videos into it. Idempotent re-runs. |
| `pick-photos` | The user picks in Google's picker, and the originals download to a folder |
| `browser-actions` | Download all from any album (including shared), share an album, add to an existing album |
| `incremental-backup` | Album zips go to dated, deduplicated folders on a local disk, NAS or rclone remote, plus an add-only offsite copy and optional M-Disc volumes |

What each route can and can't do: [`references/api-capabilities.md`](references/api-capabilities.md).

## Requirements

- [`uv`](https://docs.astral.sh/uv/). The scripts declare their dependencies inline (`uv run scripts/...`).
- A Google Cloud project with a Desktop OAuth client. The `setup-credentials` skill walks through it.
- For browser routes: Chrome with remote debugging, signed in to the Google account, plus
  `uv run --with playwright playwright install chromium` the first time if you have no Chrome to attach to.
- For backup: `exiftool`, plus `rsync`/`ssh` and/or `rclone` depending on your destinations.

## Your details stay outside the plugin

Account names, OAuth client locations, browser routes and backup destinations live in a profile folder
(`$GOOGLE_PHOTOS_PLUGIN_HOME`, `$CLAUDE_USER_DATA/google-photos/` or `~/.claude-user-data/google-photos/`). Several
Google accounts are supported. See [`references/profile.md`](references/profile.md).

## Scripts

| Script | Use |
|---|---|
| `scripts/gphotos_api.py` | `auth`, `whoami`, `list`, `create`, `upload`, `pick` (JSON output) |
| `scripts/browser_download_all.py` | "Download all" on an album through Chrome DevTools Protocol, waits for every zip part |
| `scripts/gphotos_backup.py` | Incremental backup engine: `ingest`, `push`, `index-dest`, `offsite`, `volume-plan`, `volume-stage`, `status` |

## Cautions

- Uploads use the account's storage at original quality.
- Picker downloads drop GPS location (Google's behaviour). The browser download keeps it.
- Browser automation relies on English UI labels ("More options", "Download all"). If Google renames them, update the selectors.
- An OAuth app in *Testing* status gets tokens that expire after 7 days. An Internal (Workspace) or published app avoids that.

## History

Built from a private album-backup setup (weekly "Download all" of a shared family album, then dedup to a NAS, an offsite
bucket and M-Disc), with album creation and the Picker added on 2026-11-21. Public, generic release: v1.0.

## Complementary plugins

- [`cloud-storage-tools`](https://github.com/danielrosehill/Rclone-Manager): Routine rclone admin: install/update, add/list/edit/delete remotes, add/list/edit/remove mounts as systemd user units,…

## License

MIT
