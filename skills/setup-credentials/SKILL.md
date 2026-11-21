---
name: setup-credentials
description: One-time Google Photos API setup for an account. Choose a Google Cloud project, enable the Photos Library API and Photos Picker API, create a Desktop OAuth client, run the browser consent and save the token in the user's profile folder. Use on "set up Google Photos access", "connect my Google Photos", or when another google-photos skill reports no token, invalid_grant or missing scopes.
---

# Set up Google Photos API access

Everything lands in the account's `state_dir` from the profile (see `references/profile.md`). Nothing goes in the plugin.
Script: `scripts/gphotos_api.py` (run with `uv run`, which fetches its dependencies).

## 1. Project and APIs

Reuse a project that already has an OAuth consent screen and a Desktop client, if there is one. That's the fastest
route. Otherwise create one. With gcloud signed in as the Google account's admin or owner:

```bash
gcloud projects create <project-id>            # skip when reusing
gcloud services enable photoslibrary.googleapis.com photospicker.googleapis.com --project <project-id>
```

## 2. Consent screen and Desktop client (Console; gcloud can't create Desktop clients)

1. https://console.cloud.google.com/auth/overview?project=<project-id>: set up the consent screen.
   - **Google Workspace account:** choose *Internal*. Its tokens don't expire, and it needs no verification.
   - **Personal @gmail.com account:** choose *External*, publishing status *Testing*, and add the account as a test user.
     Testing tokens expire after 7 days, so re-run `auth` weekly, or publish the app (unverified apps show a warning
     but work for their owner).
2. Add the scopes listed in `references/api-capabilities.md` under Data access.
3. Clients → Create client → **Desktop app** → download the JSON.

## 3. Consent and token

```bash
uv run scripts/gphotos_api.py [--account NAME] auth --client-secret ~/Downloads/client_secret_XXXX.json
```

The browser opens a Google consent page and the user clicks Allow. The client JSON is copied into the state dir
(mode 600) and `token.json` is written. Check it with `whoami`, then `list`, which should return an empty list or the app's albums.

## 4. Save the profile

Add or update the account in `profile.json`: `google_account`, `state_dir`, and where the client JSON came from, so the
next machine can fetch it again. If the user keeps secrets in a password manager, store the client JSON there and
write that reference in `oauth_client`.

## Failures

- `HTTP 403 ... has not been used in project` or `SERVICE_DISABLED`: the API isn't enabled on the client's project (step 1).
- `access_denied` / `org_internal`: the account isn't in the Workspace org of an Internal app. Use an External app.
- `invalid_grant`: the token was revoked or has expired (Testing apps after 7 days). Run `auth` again.
- `token lacks scopes`: a newer plugin version asks for more access. Run `auth` again.
