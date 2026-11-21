# Profile (your private overlay)

The plugin keeps nothing personal. Everything about you goes in a data folder that the skills and scripts read.
The first folder that exists wins:

1. `$GOOGLE_PHOTOS_PLUGIN_HOME`
2. `$CLAUDE_USER_DATA/google-photos/`
3. `~/.claude-user-data/google-photos/`
4. `~/.config/google-photos/` (the scripts create it if nothing else exists)

Hosted clients with no local files (claude.ai and the like) can hold the same facts in a memory or context record.

## `profile.json`

```json
{
  "accounts": {
    "alex": {
      "default": true,
      "google_account": "alex@example.com",
      "state_dir": "~/.config/google-photos/alex",
      "oauth_client": "where the Desktop OAuth client JSON comes from (a file path, or a password-manager reference to fetch it)"
    },
    "sam": { "google_account": "sam@example.com", "state_dir": "~/.config/google-photos/sam" }
  },
  "browser": {
    "route": "how to reach a Chrome signed in to Google Photos: a CDP URL (http://127.0.0.1:9222), a browser-automation tool, or a remote/containerised Chrome and how files come back from it",
    "signed_out_fix": "what to do when that Chrome is signed out"
  },
  "drive_copy": "optional: how to put a browsable copy of files in a Drive folder (rclone remote, folder conventions)",
  "backup": "optional: where your backup profiles live and how scheduled runs are triggered"
}
```

- **accounts**: one entry per Google account. `state_dir` holds `client.json`, `token.json` (the OAuth token, mode 600) and `uploaded.json` (which files went into which app album). Pick an account with `--account NAME`. If none is given, the one with `default: true` is used.
- **Free-text routes** (`browser`, `drive_copy`, `backup`) tell the agent which of *your* tools to use. The plugin never depends on them directly.

## `backup-profiles.json`

This is the album backup configuration for `scripts/gphotos_backup.py`. The schema is in that script's docstring and in
`skills/incremental-backup/SKILL.md`.

## No profile yet?

Ask for the two essentials: which Google account, and where the Desktop OAuth client JSON is (or run `setup-credentials`).
Do the task, then offer to save `profile.json`.
