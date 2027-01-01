"""Posts what is due in posts.csv.

  python post.py          post now: the oldest due post of each account
  python post.py --gate   (used by the daily timer) check every login, then wait for the posting time

Rows wait in the queue until their date. Put "hold" in the posted column to keep one back.
"""
import csv
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from alerts import clear, report
from make_thumb import make_thumb

API = "https://graph.instagram.com/v21.0"
TZ = ZoneInfo("America/New_York")
CSV_PATH = Path("posts.csv")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
IG_USER_ID = os.environ.get("IG_USER_ID", "")
TOKEN = os.environ.get("IG_TOKEN", "")
IMAGE_BASE_URL = os.environ.get("IMAGE_BASE_URL", "").rstrip("/")
# raw.githubusercontent.com serves .mp4 as application/octet-stream, so videos come from GitHub Pages.
VIDEO_BASE_URL = os.environ.get("VIDEO_BASE_URL", "").rstrip("/") or IMAGE_BASE_URL

# The timer posts at this Miami time. GitHub starts timers hours late, so it starts early and waits.
POST_AT = os.environ.get("POST_AT", "11:17")
MAX_WAIT = 5 * 3600
SCHEDULED = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
# The day each account last posted, so the hourly timer never posts twice in a day.
LAST_POSTED = Path("last_posted.json")
# The username IG_TOKEN must belong to, so the main posts can't go out on another account.
MAIN_ACCOUNT = os.environ.get("MAIN_ACCOUNT", "").strip().lstrip("@").lower()

MAX_CAPTION = 2200
MAX_HASHTAGS = 30
MAX_CAROUSEL = 10
FIELDS = ["date", "headline", "subline", "caption", "image", "posted", "media_id", "permalink", "account"]
# The account column says which Instagram a post goes to. Blank means the main one (IG_TOKEN).
# Any other name, e.g. "prioritytaskmanager", uses the secret IG_TOKEN_<NAME IN CAPITALS>.
DEFAULT_ACCOUNT = ""


class PostError(Exception):
    """One account's post or login failed. The other accounts still go ahead."""


def label_of(account):
    return f"@{account or MAIN_ACCOUNT}" if account or MAIN_ACCOUNT else "the main account"


def account_of(row):
    name = (row.get("account") or "").strip().lstrip("@").lower()
    return DEFAULT_ACCOUNT if name == MAIN_ACCOUNT else name


def token_env(account):
    return "IG_TOKEN" if account == DEFAULT_ACCOUNT else "IG_TOKEN_" + "".join(c if c.isalnum() else "_" for c in account.upper())


def load_rows():
    with CSV_PATH.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_rows(rows):
    with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        # Keep any extra columns, but always write the standard ones (older CSVs lack permalink).
        fields = FIELDS + [k for k in rows[0] if k not in FIELDS]
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(rows)


def git_push(msg):
    subprocess.run(["git", "config", "user.name", "ig-autopost"], check=True)
    subprocess.run(["git", "config", "user.email", "ig-autopost@users.noreply.github.com"], check=True)
    subprocess.run(["git", "add", "-A"], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    subprocess.run(["git", "commit", "-m", msg], check=True)
    # Retry with a rebase in case you edited posts.csv on GitHub while the job ran.
    for _ in range(3):
        if subprocess.run(["git", "push"]).returncode == 0:
            return
        subprocess.run(["git", "pull", "--rebase"], check=True)
    sys.exit("git push failed 3 times")


def api(method, path, **params):
    params["access_token"] = TOKEN
    if method == "GET":
        r = requests.get(f"{API}/{path}", params=params, timeout=60)
    else:
        r = requests.post(f"{API}/{path}", data=params, timeout=60)
    if not r.ok:
        raise PostError(f"Instagram API error on {path}: {r.status_code} {r.text}")
    return r.json()


def validate(row):
    caption = row["caption"]
    if len(caption) > MAX_CAPTION:
        raise PostError(f"{row['date']}: caption is {len(caption)} chars, Instagram allows {MAX_CAPTION}")
    tags = caption.count("#")
    if tags > MAX_HASHTAGS:
        raise PostError(f"{row['date']}: caption has {tags} hashtags, Instagram allows {MAX_HASHTAGS}")


def image_files(row):
    files = [p.strip() for p in row["image"].split("|") if p.strip()]
    if len(files) > MAX_CAROUSEL:
        raise PostError(f"{row['date']}: {len(files)} images, a carousel allows {MAX_CAROUSEL}")
    if any(is_video(f) for f in files) and len(files) > 1:
        raise PostError(f"{row['date']}: a Reel is a single .mp4, don't mix it with other files")
    return files


def is_video(path):
    return path.lower().endswith(".mp4")


def wait_until_public(url, tries=20):
    for _ in range(tries):
        r = requests.head(url, timeout=15)
        if r.status_code == 200:
            return
        time.sleep(15)
    raise PostError(f"Image never became public: {url}")


def wait_until_ready(creation_id, tries=30):
    for _ in range(tries):
        status = api("GET", creation_id, fields="status_code").get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise PostError(f"Instagram rejected media {creation_id}")
        time.sleep(5)
    raise PostError(f"Media {creation_id} never finished processing")


def already_published(caption):
    """Guards against double posting if a previous run published but failed to save."""
    recent = api("GET", f"{IG_USER_ID}/media", fields="id,caption", limit=10).get("data", [])
    for m in recent:
        if (m.get("caption") or "").strip() == caption.strip():
            return m["id"]
    return None


def publish(image_urls, caption):
    if is_video(image_urls[0]):
        creation_id = api("POST", f"{IG_USER_ID}/media", media_type="REELS", video_url=image_urls[0],
                          caption=caption, share_to_feed="true")["id"]
        wait_until_ready(creation_id, tries=120)  # videos take minutes to process
        return api("POST", f"{IG_USER_ID}/media_publish", creation_id=creation_id)["id"]
    if len(image_urls) == 1:
        creation_id = api("POST", f"{IG_USER_ID}/media", image_url=image_urls[0], caption=caption)["id"]
    else:
        children = []
        for url in image_urls:
            child = api("POST", f"{IG_USER_ID}/media", image_url=url, is_carousel_item="true")["id"]
            wait_until_ready(child)
            children.append(child)
        creation_id = api("POST", f"{IG_USER_ID}/media", media_type="CAROUSEL",
                          children=",".join(children), caption=caption)["id"]
    wait_until_ready(creation_id)
    return api("POST", f"{IG_USER_ID}/media_publish", creation_id=creation_id)["id"]


def resolve_account(account):
    """Log in as `account` and check the login can post. Raises PostError, and posts nothing, if it can't."""
    global IG_USER_ID, TOKEN
    TOKEN = os.environ.get(token_env(account), "")
    if not TOKEN:
        raise PostError(f"There is no {token_env(account)} secret.")
    me = api("GET", "me", fields="user_id,username")
    expected = account or MAIN_ACCOUNT
    # Compared as secret names, which have _ in place of a dot.
    if expected and token_env(me["username"]) != token_env(expected):
        raise PostError(f"{token_env(account)} belongs to @{me['username']}, not @{expected}.")
    IG_USER_ID = str(me["user_id"])
    # Reading this needs the publishing permission, so it fails for a login that can only read.
    api("GET", f"{IG_USER_ID}/content_publishing_limit", fields="quota_usage")
    return me["username"]


def connected_accounts():
    names = [k for k, v in os.environ.items() if (k == "IG_TOKEN" or k.startswith("IG_TOKEN_")) and v]
    return sorted("" if n == "IG_TOKEN" else n.removeprefix("IG_TOKEN_").lower() for n in names)


def check_logins(accounts):
    """Test each login without posting. Returns the accounts that can post."""
    good = []
    for account in accounts:
        try:
            print(f"{token_env(account)} can post as @{resolve_account(account)}")
            good.append(account)
            clear(f"{label_of(account)} can't post")
        except (PostError, requests.RequestException) as e:
            report(f"{label_of(account)} can't post",
                   f"Instagram won't let the poster in as {label_of(account)}, so its posts are waiting in the queue.\n\n"
                   f"To fix it, make a new Instagram key and save it as `{token_env(account)}` (SETUP.md, \"Replace a key\").", e)
    return good


def post_row(rows, row):
    validate(row)

    files = image_files(row)
    if not files:
        files = [f"posts/{row['date']}.jpg"]
        row["image"] = files[0]
    missing = [f for f in files if not Path(f).exists()]
    if missing == [f"posts/{row['date']}.jpg"]:
        make_thumb(row["headline"], row["subline"], missing[0])
        if not DRY_RUN:
            save_rows(rows)
            git_push(f"thumbnail for {row['date']}")
    elif missing:
        raise PostError(f"{row['date']}: image files not found: {missing}")

    image_urls = [f"{VIDEO_BASE_URL if is_video(f) else IMAGE_BASE_URL}/{f}" for f in files]
    print(f"Posting {row['date']}: {image_urls}")
    if DRY_RUN:
        print("DRY_RUN on, skipping Instagram.")
        return

    media_id = already_published(row["caption"])
    if media_id:
        print(f"Already on Instagram as {media_id}, just marking it posted.")
    else:
        for url in image_urls:
            wait_until_public(url)
        media_id = publish(image_urls, row["caption"])
        print(f"Published media {media_id}")

    row["posted"] = "yes"
    row["media_id"] = media_id
    row["permalink"] = api("GET", media_id, fields="permalink").get("permalink", "")
    save_rows(rows)
    save_last_posted(account_of(row))
    git_push(f"posted {row['date']}" + (f" to @{account_of(row)}" if account_of(row) else ""))


def read_last_posted():
    return json.loads(LAST_POSTED.read_text()) if LAST_POSTED.exists() else {}


def save_last_posted(account):
    days = {**read_last_posted(), account or "main": datetime.now(TZ).date().isoformat()}
    LAST_POSTED.write_text(json.dumps(days, indent=2, sort_keys=True) + "\n")


def due_rows(rows, now):
    """The oldest due post of each account. The timer skips an account that already posted today."""
    today = now.date().isoformat()
    last = read_last_posted() if SCHEDULED else {}
    first = {}
    for r in rows:
        account = account_of(r)
        if r["date"] <= today and r["posted"].strip().lower() not in ("yes", "hold") and last.get(account or "main") != today:
            first.setdefault(account, r)
    return first


def seconds_until_post_time(now):
    hour, minute = map(int, POST_AT.split(":"))
    return (now.replace(hour=hour, minute=minute, second=0, microsecond=0) - now).total_seconds()


def gate():
    """Tell the workflow whether to post, after waiting for POST_AT."""
    now = datetime.now(TZ)
    rows = load_rows()
    due = due_rows(rows, now)
    good = check_logins(sorted(set(connected_accounts()) | set(due)))
    ready = [a for a in due if a in good]
    wait = seconds_until_post_time(now)
    go = bool(ready) and wait <= MAX_WAIT
    if go and wait > 0:
        print(f"{len(ready)} due. Waiting until {POST_AT} Miami time.", flush=True)
        time.sleep(wait)
    elif not ready:
        print(f"Nothing to post on {now.date()}.")
    elif not go:
        print(f"{len(ready)} due, but {POST_AT} is more than {MAX_WAIT // 3600} hours away. A later run posts it.")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"post={'true' if go else 'false'}\n")


def main():
    if not DRY_RUN and not IMAGE_BASE_URL:
        sys.exit("Set IMAGE_BASE_URL (or DRY_RUN=1)")

    now = datetime.now(TZ)
    rows = load_rows()
    first = due_rows(rows, now)
    good = check_logins(sorted(set(first) | set(connected_accounts() if DRY_RUN else [])))
    failed = (set(connected_accounts()) if DRY_RUN else set(first)) - set(good)
    if not first:
        print(f"Nothing due on {now.date()}.")
    for account, row in first.items():
        if account not in good:
            continue
        name = f"The {row['date']} post for {label_of(account)} failed"
        try:
            resolve_account(account)
            post_row(rows, row)
            clear(name)
        except (PostError, requests.RequestException) as e:
            failed.add(account)
            report(name, f"\"{row['headline']}\" did not go out. The poster tries again on its next run.", e)
    if failed:
        sys.exit("Could not post for " + ", ".join(label_of(a) for a in sorted(failed)))


if __name__ == "__main__":
    gate() if "--gate" in sys.argv else main()
