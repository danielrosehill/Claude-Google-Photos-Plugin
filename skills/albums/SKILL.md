---
name: albums
description: Create a Google Photos album and upload local images or videos into it (renders, mock-ups, screenshots, exports), with an optional browsable copy in a Drive folder. Re-runs skip files already added. Use on "make a Google Photos album", "put these in an album called X", "add these to the X album", "list the albums you made".
---

# Albums and uploads (Library API)

```bash
P=<plugin>/scripts/gphotos_api.py
uv run -q $P upload "Kitchen Ideas 2026" out/*.png   # creates the album if needed, then adds the files
uv run -q $P create "Title"                          # empty album only
uv run -q $P list                                    # albums this tool created: id, count, URL
```

Add `--account NAME` before the command for a non-default account. With no token, run `setup-credentials` first.

- Output is JSON with `id`, `title`, `url` (the photos.google.com link), `created` and `failed`. Exit code 1 means some
  items failed, and `failed` lists them.
- Re-running is safe: `uploaded.json` tracks the sha256 of each file per album, and files already added are skipped.
- The file stem becomes the photo's description, so name files to read well (`01 Floor Plan - Current.png`). Number prefixes
  keep the order.

## Limits (Google, since 2025-03-31)

- The tool can only add to **albums it created**. For an album made in the Photos app, use `browser-actions`, or make a
  new album here.
- `list` only sees app-created albums.
- Sharing isn't available through the API. Use `browser-actions` (share) or the Photos app.

## Steps

1. Order and name the files.
2. Browsable copy, if asked: copy the same files to the Drive folder by the profile's `drive_copy` route, or ask where.
3. `upload`. Check the JSON: `failed` is empty and the count matches.
4. Report the album URL and the folder.
