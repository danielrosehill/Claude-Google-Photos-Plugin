---
name: pick-photos
description: Download existing photos and videos from Google Photos by letting the user pick them in Google's own picker (Photos Picker API). Originals land in a local folder, with file times set to when each item was taken. Use on "grab these photos from Google Photos", "let me pick some photos and download them", "export the photos I choose", "get those pictures off Google Photos".
---

# Pick and download (Picker API)

The only API route to photos the app didn't upload. **A human picks every time**, so it can't run unattended.
For whole albums or scheduled backups use `browser-actions` (download all) or `incremental-backup`.

```bash
uv run -q <plugin>/scripts/gphotos_api.py [--account NAME] pick ./picked [--max 200] [--no-browser]
```

1. The script creates a picker session and opens `pickerUri` in the browser. With `--no-browser` it only prints the link,
   for example to send to the user's phone. The first stdout line is `{"picker_uri", "session"}`.
2. The user selects photos in Google Photos and **taps Done** (top right). Until Done is tapped the session stays
   unset and the script keeps polling, which is the usual cause of "it's just waiting". Tell the user to tap it.
   Verified 2026-11-21: 3 photos picked and downloaded at full resolution.
3. It downloads each item: photos as `=d` (original, EXIF kept **except location**), videos as `=dv`. Names come from
   the original filenames, with collision suffixes. mtimes are set to the creation time.
4. The final line is `{"downloaded": n, "items": [...]}`. The session is deleted afterwards.

Tell the user to wait for the picker page. With no selection the session times out after 30 minutes.
GPS location is lost on this route. If the user needs it, use the browser's Download, which keeps it.
