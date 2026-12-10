---
name: browser-actions
description: Do the Google Photos jobs the APIs can't, by driving a signed-in Chrome. Download a whole album (including albums shared with you) as zips, share an album or make a share link, and add photos to an album created in the Photos app. Use on "download all of album X", "back up this shared album", "share the album with Y", "add these to my existing album".
---

# Browser actions

These need a Chrome that is **already signed in** to the Google account. The route comes from the profile's `browser`
field: a CDP URL, a browser-automation tool, or a remote Chrome. Never type passwords. If a sign-in page appears, stop
and tell the user, following the profile's `signed_out_fix` if it has one.

**Browser extension not connected?** (e.g. claude-in-chrome says "Browser extension is not connected".) The usual
cause is simply that Chrome isn't open yet on that machine. Before switching route or asking the user:

1. Check whether Chrome is running: `pgrep -x chrome` (macOS: `pgrep -x "Google Chrome"`).
2. If not, open it for the user, detached: `nohup google-chrome >/dev/null 2>&1 &` (macOS: `open -a "Google Chrome"`).
3. Wait ~5 seconds for the extension to load, then connect again (e.g. `tabs_context_mcp`).

Only if it still fails after that, fall back to the profile's other routes.

## Download all (scriptable)

```bash
uv run <plugin>/scripts/browser_download_all.py --url <album or share URL> --download-dir <dir as Chrome sees it> [--cdp http://127.0.0.1:9222]
```

It opens one tab, uses More options → Download all, waits for every zip part, then closes the tab and restores
download settings. Its JSON line lists the parts. Exit codes: 2 means failed or stalled, 3 means signed out. Google
zips server-side first, so big albums take minutes before the first byte. Feed the zips to `incremental-backup` (`ingest`) to
keep only new items.

## Share an album, add to an existing album (interactive)

With a browser-automation tool (any that can click and read pages):

- **Share:** open the album → Share button → either "Create link" or type a contact → Send. Sharing with someone
  outside the household has an audience, so confirm with the user before sending.
- **Add to an existing album:** open the album → "Add photos" → select → Done. Uploading local files into a UI-made album
  also works this way. The API can't do either.
- **Single item download:** open the photo → More options → Download. This keeps location data, unlike the Picker.

Read the page before each click. Google changes labels, and the UI may be in the account's language. If a label
isn't found, take a screenshot and adapt rather than retrying blind.
