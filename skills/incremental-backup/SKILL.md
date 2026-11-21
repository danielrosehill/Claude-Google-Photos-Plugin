---
name: incremental-backup
description: Incremental, deduplicated backup of a Google Photos album (yours or one shared with you). Get its "Download all" zips, keep only items not already backed up (sha256 manifest plus dedup against existing archive folders), file them into dated photo and video folders on a local disk, NAS (ssh/rsync) or any rclone remote, add an add-only offsite copy, and optionally pack optical-disc volumes. Use on "back up album X", "set up a weekly backup of the family album", "ingest this album zip".
---

# Incremental album backup

The APIs can't enumerate an album unattended (see `references/api-capabilities.md`), so the input is the album's
**Download all** zips (`browser-actions`). The engine is `scripts/gphotos_backup.py`: stdlib Python, plus exiftool,
rclone, ssh and rsync as the profile needs them.

## Profiles

`backup-profiles.json` in the plugin data folder (`references/profile.md`), or `--config` / `$GPHOTOS_BACKUP_CONFIG`.
The full schema and an example are in the script's docstring (`uv run scripts/gphotos_backup.py --help`). In short: per profile, an
album URL, a state DB path, a staging dir, primary destinations for photo, video and other (local path, `ssh:user@host:/path`
or `rclone:remote:path`), optional dedup roots, an optional add-only offsite rclone target, and optional optical-volume settings.

## A run

1. Download: `browser_download_all.py --url <album_url> --download-dir <dir>` (copy the zips out if Chrome is remote).
2. `gphotos_backup.py --profile NAME ingest <zips...>`: hashes members, skips known items, extracts and dates new ones.
   Use `--dry-run` first on a new profile.
3. `push`: files go into dated folders on the primary destination.
4. `offsite`: add-only copy, verified per file, never overwrites or deletes.
5. `status`: counts, bytes, last runs. Report new items and any failures.
6. Optional: `volume-plan` / `volume-stage LABEL [--seal]` for M-Disc/Blu-ray volumes with SHA256SUMS.

The first run on a big album is slow (it hashes everything). After that only new items move. Run `index-dest` once when
the destination already holds photos from another source, so they aren't copied twice.

## Scheduling

Any scheduler works: systemd timer, cron, a CI runner with a signed-in Chrome. Put the route in the profile's `backup`
field. Keep the state DB somewhere backed up: it is the "already have it" memory.
