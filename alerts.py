"""Tells the owner when something is broken, as a GitHub issue assigned to them.

GitHub emails the person an issue is assigned to. Each problem has one issue: it isn't repeated
while it is open, and it closes by itself once the problem is gone.
"""
import os
import re

import requests

REPO = os.environ.get("GITHUB_REPOSITORY", "")
GH_TOKEN = os.environ.get("ALERT_TOKEN", "")
SECRETS = [v for k, v in os.environ.items() if k.startswith("IG_TOKEN") and v]


def scrub(error):
    """The repository is public, so no key may reach an issue."""
    text = str(error)
    for secret in SECRETS:
        text = text.replace(secret, "[key]")
    return re.sub(r"access_token=[^&\s\"']+", "access_token=[key]", text)[:600]


def _gh(method, path, **kw):
    r = requests.request(method, f"https://api.github.com/repos/{REPO}{path}", timeout=30,
                         headers={"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"}, **kw)
    r.raise_for_status()
    return r.json()


def _open_issue(title):
    # Only issues the workflow opened count, because anyone can open one in a public repository.
    for issue in _gh("GET", "/issues", params={"state": "open", "creator": "github-actions[bot]", "per_page": 100}):
        if issue["title"] == title:
            return issue
    return None


def report(title, body, error=""):
    detail = scrub(error)
    print(f"::error::{title}. {detail}")
    if not (GH_TOKEN and REPO):
        return
    try:
        if not _open_issue(title):
            _gh("POST", "/issues", json={"title": title, "assignees": [REPO.split("/")[0]],
                                         "body": f"{body}\n\nWhat came back:\n\n```\n{detail}\n```\n\nThis closes by itself once it works again."})
    except requests.RequestException as e:
        print(f"::warning::Could not open the alert: {scrub(e)}")


def clear(title):
    if not (GH_TOKEN and REPO):
        return
    try:
        issue = _open_issue(title)
        if issue:
            _gh("PATCH", f"/issues/{issue['number']}", json={"state": "closed"})
    except requests.RequestException as e:
        print(f"::warning::Could not close the alert: {scrub(e)}")
