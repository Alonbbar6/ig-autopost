import os
import subprocess
import sys

import requests

# Every secret named IG_TOKEN or IG_TOKEN_<ACCOUNT> is one Instagram account's login token.
failed = False
for name in sorted(k for k, v in os.environ.items() if (k == "IG_TOKEN" or k.startswith("IG_TOKEN_")) and v):
    token = os.environ[name]
    r = requests.get("https://graph.instagram.com/refresh_access_token", params={
        "grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
    if not r.ok:
        print(f"::error::{name}: refresh failed: {r.status_code} {r.text}")
        failed = True
        continue
    data = r.json()
    new_token = data["access_token"]
    print(f"{name}: refreshed. Expires in", data.get("expires_in"), "seconds.")
    if new_token == token:
        print(f"{name}: same token string, nothing to save.")
        continue

    # Instagram issued a new string, so the secret has to be replaced or posting stops.
    # GITHUB_TOKEN can't write secrets, so this needs a GH_PAT secret (see SETUP.md).
    if not os.environ.get("GH_TOKEN"):
        print(f"::error::{name}: Instagram returned a new token but GH_PAT isn't set, so it couldn't be saved. "
              f"Generate a new token in the Meta dashboard and update {name} by hand.")
        failed = True
        continue
    print(f"::add-mask::{new_token}")
    subprocess.run(["gh", "secret", "set", name, "--repo", os.environ["GITHUB_REPOSITORY"]],
                   input=new_token, text=True, check=True)
    print(f"{name}: saved the new token.")
sys.exit(1 if failed else 0)
