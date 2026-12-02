"""
Free Pinterest auto-pinner via Pinterest API v5 + GitHub Actions.
- Reads pins-30days.csv, posts due pins in file order (the file is
  already ordered by slot, so with MAX_PINS_PER_RUN=1 and the workflow
  running 3x/day this is exactly 3 pins/day for 30 days)
- Uses POST /v5/pins — API itself is free, no per-request fee
- Tokens from GitHub Secrets, never hardcoded. The access token is
  refreshed at the start of each run via the refresh_token grant, so
  the automation does not die after ~30 days when the access token
  expires (see refresh_access_token()).
- Tracks posted pins in posted.json so a failed run retries next time

SETUP (one time):
1. Pinterest Business account, claim domain, create developer app
   at developers.pinterest.com/apps — Trial first, then upgrade to
   Standard with a video demo of the OAuth flow (pins in Trial are
   sandbox-only, visible only to you).
2. Scopes needed: boards:read, boards:write, pins:read, pins:write
3. GitHub repo Secrets:
   PINTEREST_ACCESS_TOKEN, PINTEREST_REFRESH_TOKEN,
   PINTEREST_CLIENT_ID, PINTEREST_CLIENT_SECRET
4. Board names in pins.csv must match board names on Pinterest.
   This script looks up board_id by name via GET /v5/boards.
"""
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.pinterest.com/v5"
CSV_PATH = Path(__file__).parent / "pins-30days.csv"
POSTED_PATH = Path(__file__).parent / "posted.json"
MAX_PER_RUN = int(os.environ.get("MAX_PINS_PER_RUN", "1"))  # 1/run x 3 runs/day = 3/day

def refresh_access_token():
    """Exchange the stored refresh token for a fresh access token.

    Pinterest access tokens expire after ~30 days. The workflow already
    passes PINTEREST_REFRESH_TOKEN / CLIENT_ID / CLIENT_SECRET, so use
    them at the start of every run instead of relying on a possibly
    stale PINTEREST_ACCESS_TOKEN secret.
    Returns the new access token, or None if refresh is not configured
    or fails (the caller then falls back to PINTEREST_ACCESS_TOKEN).
    NOTE: Pinterest may rotate the refresh token when it is used. If a
    new refresh token is returned, update the PINTEREST_REFRESH_TOKEN
    GitHub Secret with it. It is deliberately NOT printed here, so it
    never lands in the Actions log or the (public) repo.
    """
    refresh = os.environ.get("PINTEREST_REFRESH_TOKEN")
    client_id = os.environ.get("PINTEREST_CLIENT_ID")
    client_secret = os.environ.get("PINTEREST_CLIENT_SECRET")
    if not (refresh and client_id and client_secret):
        return None
    try:
        r = requests.post(
            f"{API}/oauth/token",
            auth=(client_id, client_secret),
            data={"grant_type": "refresh_token", "refresh_token": refresh},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print(f"Token refresh failed ({e}); falling back to PINTEREST_ACCESS_TOKEN", file=sys.stderr)
        return None
    new_token = data.get("access_token")
    if not new_token:
        print("Token refresh returned no access_token; falling back", file=sys.stderr)
        return None
    if data.get("refresh_token") and data["refresh_token"] != refresh:
        print("WARNING: Pinterest rotated the refresh token — update the "
              "PINTEREST_REFRESH_TOKEN GitHub Secret with the new value "
              "before the next run.", file=sys.stderr)
    print("Access token refreshed via refresh_token grant.")
    return new_token


_ACCESS_TOKEN = None


def token():
    global _ACCESS_TOKEN
    if _ACCESS_TOKEN:
        return _ACCESS_TOKEN
    refreshed = refresh_access_token()
    if refreshed:
        _ACCESS_TOKEN = refreshed
        return _ACCESS_TOKEN
    t = os.environ.get("PINTEREST_ACCESS_TOKEN")
    if not t:
        print("Missing PINTEREST_ACCESS_TOKEN secret (and refresh failed)", file=sys.stderr)
        sys.exit(1)
    _ACCESS_TOKEN = t
    return t

def headers():
    return {"Authorization": f"Bearer {token()}", "Content-Type": "application/json"}

def load_posted():
    if POSTED_PATH.exists():
        return set(json.loads(POSTED_PATH.read_text()))
    return set()

def save_posted(posted):
    POSTED_PATH.write_text(json.dumps(sorted(posted), indent=2))

def get_boards():
    boards = {}
    url = f"{API}/boards"
    while url:
        r = requests.get(url, headers=headers(), timeout=30)
        r.raise_for_status()
        data = r.json()
        for b in data.get("items", []):
            boards[b["name"].strip().lower()] = b["id"]
        url = data.get("bookmark")
        if url:
            url = f"{API}/boards?bookmark={url}"
    return boards

def create_pin(board_id, row):
    # Image can be a public URL or base64. Here we use media_source
    # with source_type image_url — image must be publicly reachable.
    # Put your pin images in /images in this repo and use the raw
    # GitHub URL, or host them on your WordPress media library.
    image_url = row["image"].strip()
    if not image_url.startswith("http"):
        # assume file in images/ folder, served via your domain
        base = os.environ.get("IMAGE_BASE_URL", "").rstrip("/")
        image_url = f"{base}/{image_url}" if base else image_url
    payload = {
        "board_id": board_id,
        "title": row["title"].strip()[:100],
        "description": row["description"].strip()[:800],
        "link": row["link"].strip(),
        "alt_text": row["title"].strip()[:500],
        "media_source": {"source_type": "image_url", "url": image_url},
    }
    r = requests.post(f"{API}/pins", headers=headers(), json=payload, timeout=60)
    if r.status_code not in (200, 201):
        print(f"FAILED {row['title']}: {r.status_code} {r.text[:500]}")
        return None
    return r.json()

def main():
    posted = load_posted()
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    todo = [r for r in rows if r["image"].strip() not in posted]
    if not todo:
        print("Nothing to post — all pins in queue are done.")
        return
    boards = get_boards()
    done = 0
    for row in todo[:MAX_PER_RUN]:
        board_id = boards.get(row["board"].strip().lower())
        if not board_id:
            print(f"SKIP — board not found: {row['board']}")
            continue
        result = create_pin(board_id, row)
        if result:
            print(f"POSTED: {row['title']} -> {result.get('id')}")
            posted.add(row["image"].strip())
            done += 1
    save_posted(posted)
    print(f"Done: {done} pins posted this run, {len(todo)-done} remaining in queue.")

if __name__ == "__main__":
    main()
