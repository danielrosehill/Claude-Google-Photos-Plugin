# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright>=1.45"]
# ///
"""Click "Download all" on a Google Photos album in an already signed-in Chrome and wait for every zip part.

    uv run browser_download_all.py --url https://photos.google.com/share/... --download-dir /path/in/chrome \
        [--cdp http://127.0.0.1:9222]

Works for any album the signed-in account can open, including albums shared with it, which the Library API
can't read. Chrome must be running with remote debugging (`--remote-debugging-port=9222`) and already signed in.
The script never types credentials: a Google sign-in page makes it exit with code 3.
--download-dir is a path as Chrome sees it. If Chrome runs in a container, that is a path inside the container;
copy the zips out afterwards.

It opens one new tab and closes it again, never touching the user's other tabs, and restores Chrome's default
download behaviour on exit. Google builds the zip on its side first, so the first part can take minutes to start
on big albums. Large albums arrive as several parts (album-001.zip, album-002.zip, ...).
Verified against the photos.google.com UI on 2026-11-13. The menu labels it relies on are "More options" and
"Download all", in an English UI. If Google renames them, update the two get_by_role calls.

Prints one JSON line: {"ok": bool, "parts": [{"name", "bytes", "state"}], "seconds": n, "error"?: str}
Exit codes: 0 ok, 2 download failed or timed out, 3 signed out.
"""
import argparse
import asyncio
import json
import sys
import time

from playwright.async_api import async_playwright


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


async def run(a):
    result = {"ok": False, "parts": [], "album_url": a.url}
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(a.cdp)
        cdp = await browser.new_browser_cdp_session()
        downloads, last = {}, [time.monotonic()]

        def begin(ev):
            downloads[ev["guid"]] = {"name": ev["suggestedFilename"], "state": "inProgress", "bytes": 0}
            last[0] = time.monotonic()
            log("download begins:", ev["suggestedFilename"])

        def progress(ev):
            d = downloads.setdefault(ev["guid"], {"name": "?", "state": "inProgress", "bytes": 0})
            d["bytes"] = int(ev.get("receivedBytes", 0))
            if ev["state"] != d["state"]:
                log("download", d["name"], ev["state"], d["bytes"])
            d["state"] = ev["state"]
            last[0] = time.monotonic()

        cdp.on("Browser.downloadWillBegin", begin)
        cdp.on("Browser.downloadProgress", progress)
        await cdp.send("Browser.setDownloadBehavior",
                       {"behavior": "allow", "downloadPath": a.download_dir, "eventsEnabled": True})
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()
        try:
            await page.goto(a.url, wait_until="domcontentloaded", timeout=90_000)
            await page.wait_for_timeout(5000)
            if "accounts.google.com" in page.url:
                result["error"] = "signed out: sign this Chrome in to Google, then re-run"
                return result, 3
            more = page.get_by_role("button", name="More options", exact=True)
            await more.first.wait_for(timeout=60_000)
            await more.first.click()
            item = page.get_by_role("menuitem", name="Download all", exact=True)
            await item.wait_for(timeout=15_000)
            await item.click()
            log("clicked Download all; Google is preparing the zip")
            started = time.monotonic()
            while not downloads:
                if time.monotonic() - started > a.start_timeout:
                    result["error"] = f"no download started within {a.start_timeout}s"
                    return result, 2
                await asyncio.sleep(2)
            while True:
                await asyncio.sleep(5)
                states = [d["state"] for d in downloads.values()]
                if "canceled" in states:
                    result["error"] = "a download part was cancelled"
                    break
                if all(s == "completed" for s in states) and time.monotonic() - last[0] > a.settle:
                    result["ok"] = True
                    break
                if time.monotonic() - last[0] > a.stall_timeout:
                    result["error"] = f"no download progress for {a.stall_timeout}s"
                    break
            result["seconds"] = round(time.monotonic() - started)
            return result, 0 if result["ok"] else 2
        finally:
            result["parts"] = sorted(downloads.values(), key=lambda d: d["name"])
            await page.close()
            try:
                await cdp.send("Browser.setDownloadBehavior", {"behavior": "default"})
            except Exception as e:
                log("could not restore download behaviour:", e)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True)
    ap.add_argument("--download-dir", required=True, help="directory as Chrome sees it")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    ap.add_argument("--start-timeout", type=int, default=1800)
    ap.add_argument("--stall-timeout", type=int, default=600)
    ap.add_argument("--settle", type=int, default=90, help="quiet seconds after the last part completes")
    args = ap.parse_args()
    res, rc = asyncio.run(run(args))
    print(json.dumps(res))
    sys.exit(rc)
