import os
import subprocess
import sys

import requests

from alerts import clear, report

KEYS = "The Instagram keys can't renew themselves"


def refresh(name, token):
    """Renew one key for 60 more days. Returns True once the renewed key is safely stored."""
    title = f"{name} did not renew"
    r = requests.get("https://graph.instagram.com/refresh_access_token", params={
        "grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
    if not r.ok:
        report(title, f"Instagram refused to renew `{name}`. It needs a new key (SETUP.md, \"Replace a key\").", f"{r.status_code} {r.text}")
        return False
    data = r.json()
    new_token = data["access_token"]
    print(f"{name}: refreshed. Expires in", data.get("expires_in"), "seconds.")
    if new_token != token:
        # Instagram issued a new string, so the secret has to be replaced or posting stops.
        print(f"::add-mask::{new_token}")
        if not os.environ.get("GH_TOKEN"):
            report(KEYS, "Instagram handed back a renewed key, but there is no `GH_PAT` secret, so it couldn't be saved. "
                         "Until that is added, each key stops working about 60 days after it was made (SETUP.md, \"Let keys renew\").")
            return False
        saved = subprocess.run(["gh", "secret", "set", name, "--repo", os.environ["GITHUB_REPOSITORY"]],
                               input=new_token, text=True, capture_output=True)
        if saved.returncode:
            report(KEYS, f"GitHub refused to save the renewed `{name}`. Check that `GH_PAT` hasn't expired and can write secrets.", saved.stderr)
            return False
        print(f"{name}: saved the new key.")
        clear(KEYS)
    clear(title)
    return True


def main():
    # Every secret named IG_TOKEN or IG_TOKEN_<ACCOUNT> is one Instagram account's login key.
    names = sorted(k for k, v in os.environ.items() if (k == "IG_TOKEN" or k.startswith("IG_TOKEN_")) and v)
    results = [refresh(name, os.environ[name]) for name in names]
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
