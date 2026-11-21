# What Google Photos allows, and by which route

Checked 2026-11-21 against developers.google.com/photos. On 2025-03-31 Google removed the Library API's
full-library scopes (`photoslibrary`, `photoslibrary.readonly`, `photoslibrary.sharing`).

| Job | Library API | Picker API | Browser (signed-in Chrome) |
|---|---|---|---|
| Create an album | yes | n/a | yes |
| Upload photos and videos into a new album | yes (only albums this app created) | n/a | yes |
| List or read your albums | only app-created ones | n/a | yes, all of them, including shared albums |
| Download existing photos | no | yes, only those the user selects in each session | yes ("Download all" per album, or single items) |
| Add to an album made in the Photos app | no | n/a | yes |
| Share an album, make a link, invite people | no | n/a | yes |
| Unattended, incremental backup of an album | no | no (a human picks every time) | yes: "Download all", then dedup (`gphotos_backup.py`) |
| Full-library export | no | no | Google Takeout (manual, or scheduled every 2 months for a year) |

Details:
- Library API scopes used here: `photoslibrary.appendonly`, `photoslibrary.readonly.appcreateddata`,
  `photoslibrary.edit.appcreateddata`. Picker: `photospicker.mediaitems.readonly`.
- Picker flow: create a session, which returns `pickerUri` (append `/autoclose` for web). The user picks; poll the session
  until `mediaItemsSet` is true; list `mediaItems`; then download `baseUrl=d` for photos or `=dv` for videos, sending the
  bearer token. Base URLs last 60 minutes. `=d` keeps EXIF **except location**. Up to 2000 items per session.
- Uploads count against the account's storage at original quality. `batchCreate` takes at most 50 items per call.
- Sensitive scopes: an app in "Testing" publishing status gets refresh tokens that expire after 7 days. An **Internal**
  app (Google Workspace) or a published app doesn't have that limit.
