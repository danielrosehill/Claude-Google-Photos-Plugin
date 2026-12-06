---
name: complementary-plugins
description: List and install plugins that complement google-photos: cloud-storage-tools. Use on "what goes with this plugin", "related plugins".
---

# Complementary plugins

Plugins that split a job with `google-photos` or hand work to and from it.

| Plugin | Marketplace | What it adds | Repo |
|--------|-------------|--------------|------|
| `cloud-storage-tools` | `danielrosehill` | Routine rclone admin: install/update, add/list/edit/delete remotes, add/list/edit/remove mounts as systemd user units, config backup (one-off or… | https://github.com/danielrosehill/Rclone-Manager |

## Procedure

1. Show the table above. Mark any plugin already installed (`claude plugins list`).
2. For each one the user wants, install it:
   ```bash
   claude plugins marketplace add danielrosehill/Claude-Code-Plugins   # once per machine
   claude plugins install cloud-storage-tools@danielrosehill
   ```
3. If the user's setup discovers skills on demand instead of installing plugins (a skills catalogue or
   gateway), say so and don't install: search the catalogue for the plugin name instead.

## How they fit

- google-photos backs up albums incrementally, cloud-storage-tools syncs them offsite.
