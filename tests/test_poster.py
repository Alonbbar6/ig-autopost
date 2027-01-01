"""Runs the poster against a pretend Instagram and GitHub. Nothing here touches the network.

  python -m unittest discover tests
"""
import csv
import importlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))
NY = ZoneInfo("America/New_York")
FIELDS = ["date", "headline", "subline", "caption", "image", "posted", "media_id", "permalink", "account"]


class Reply:
    def __init__(self, status, data):
        self.status_code, self.ok, self._data, self.text = status, status < 400, data, str(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise importlib.import_module("requests").HTTPError(self.text)


class World:
    """Instagram accounts by key, GitHub issues, and everything that was published."""

    def __init__(self, keys):
        self.keys, self.issues, self.published, self.slept, self.fail_media = keys, [], [], [], set()

    def request(self, method, url, params=None, data=None, json=None, **kw):
        if "api.github.com" in url:
            if method == "GET":
                return Reply(200, [i for i in self.issues if i["state"] == "open"])
            if method == "POST":
                self.issues.append({**json, "number": len(self.issues) + 1, "state": "open"})
                return Reply(201, self.issues[-1])
            self.issues[int(url.rsplit("/", 1)[1]) - 1].update(json)
            return Reply(200, {})
        if method == "HEAD":
            return Reply(200, {})
        p = params or data
        account = self.keys.get(p["access_token"])
        if not account:
            return Reply(400, {"error": {"code": 190, "message": f"bad access_token={p['access_token']}"}})
        name, can_post = account
        path = url.split("/v21.0/")[1]
        if path == "me":
            return Reply(200, {"user_id": name, "username": name})
        if path.endswith("content_publishing_limit"):
            return Reply(200, {"data": [{"quota_usage": 0}]}) if can_post else Reply(400, {"error": {"code": 10, "message": "no permission"}})
        if path.endswith("/media") and method == "GET":
            return Reply(200, {"data": [{"id": m, "caption": c} for a, c, m in self.published if a == name]})
        if path.endswith("/media"):
            self.caption = p["caption"]
            return Reply(400, {"error": "bad video"}) if p["caption"] in self.fail_media else Reply(200, {"id": "c1"})
        if path.endswith("media_publish"):
            self.published.append((name, self.caption, f"m{len(self.published) + 1}"))
            return Reply(200, {"id": self.published[-1][2]})
        return Reply(200, {"status_code": "FINISHED", "permalink": f"https://instagram.test/{path}"})


class PosterTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir.name)
        Path("posts").mkdir()
        Path("posts/a.mp4").write_bytes(b"x")
        self.world = World({"good-main": ("bardaleslabs", True), "good-ptm": ("prioritytaskmanager", True), "read-only": ("bardaleslabs", False)})

    def queue(self, *rows):
        with open("posts.csv", "w", newline="") as f:
            w = csv.DictWriter(f, FIELDS, restval="")
            w.writeheader()
            w.writerows({"headline": "H", "caption": "C", "image": "posts/a.mp4", "posted": "no", **r} for r in rows)

    def rows(self):
        with open("posts.csv", newline="") as f:
            return list(csv.DictReader(f))

    def run_it(self, now, gate=False, event="schedule", main="good-main", ptm="good-ptm", dry=False):
        """Run post.py at a pretend Miami time. Returns (exit code, output, whether the gate said post)."""
        out = Path("gh_out")
        out.write_text("")
        env = {"IG_TOKEN": main, "IG_TOKEN_PRIORITYTASKMANAGER": ptm, "GITHUB_EVENT_NAME": event, "MAIN_ACCOUNT": "bardaleslabs",
               "IMAGE_BASE_URL": "https://img.test", "VIDEO_BASE_URL": "https://vid.test", "GITHUB_REPOSITORY": "Alonbbar6/ig-autopost",
               "ALERT_TOKEN": "" if dry else "gh", "GITHUB_OUTPUT": str(out), "DRY_RUN": "1" if dry else "0", "PATH": os.environ["PATH"]}
        at = datetime.fromisoformat(now).replace(tzinfo=NY)
        buf, code, w = io.StringIO(), 0, self.world
        with mock.patch.dict(os.environ, env, clear=True):
            for m in ("post", "alerts"):
                sys.modules.pop(m, None)
            post = importlib.import_module("post")
            clock = mock.Mock(wraps=datetime)
            clock.now = lambda tz=None: at
            with mock.patch.object(post, "datetime", clock), mock.patch.object(post, "git_push"), \
                    mock.patch("time.sleep", w.slept.append), mock.patch("requests.request", w.request), \
                    mock.patch("requests.get", lambda u, **k: w.request("GET", u, **k)), \
                    mock.patch("requests.post", lambda u, **k: w.request("POST", u, **k)), \
                    mock.patch("requests.head", lambda u, **k: w.request("HEAD", u, **k)), redirect_stdout(buf):
                try:
                    post.gate() if gate else post.main()
                except SystemExit as e:
                    code = 1 if e.code else 0
                    buf.write(str(e.code))
        return code, buf.getvalue(), "post=true" in out.read_text()

    def open_issues(self):
        return [i["title"] for i in self.world.issues if i["state"] == "open"]

    # when it posts
    def test_early_run_waits_until_post_time(self):
        self.queue({"date": "2027-01-04"})
        code, _, go = self.run_it("2027-01-04T07:17:00", gate=True)
        self.assertEqual((code, go, self.world.slept), (0, True, [4 * 3600]))
        self.assertEqual(self.world.published, [])

    def test_summer_time_is_still_miami_time(self):
        self.queue({"date": "2027-07-05"})
        self.run_it("2027-07-05T10:17:00", gate=True)
        self.assertEqual(self.world.slept, [3600])

    def test_too_early_leaves_it_to_a_later_run(self):
        self.queue({"date": "2027-01-04"})
        self.assertEqual(self.run_it("2027-01-04T02:23:00", gate=True)[2], False)
        self.assertEqual(self.world.slept, [])

    def test_late_run_posts_at_once(self):
        self.queue({"date": "2027-01-04"})
        self.assertEqual(self.run_it("2027-01-04T17:08:00", gate=True)[2], True)
        self.assertEqual(self.world.slept, [])

    def test_nothing_due_and_future_posts_do_not_wait(self):
        self.queue({"date": "2027-01-05"})
        self.assertEqual(self.run_it("2027-01-04T09:00:00", gate=True)[2], False)
        self.assertEqual(self.world.slept, [])

    # what it posts
    def test_posts_once_and_marks_the_row(self):
        self.queue({"date": "2027-01-04"})
        self.assertEqual(self.run_it("2027-01-04T11:17:00")[0], 0)
        self.assertEqual(self.rows()[0]["posted"], "yes")
        self.run_it("2027-01-04T12:17:00")
        self.assertEqual(len(self.world.published), 1)

    def test_backlog_goes_out_one_a_day(self):
        self.queue({"date": "2027-01-01", "caption": "one"}, {"date": "2027-01-02", "caption": "two"})
        for now in ("2027-01-04T11:17:00", "2027-01-04T12:23:00", "2027-01-04T13:23:00"):
            self.run_it(now)
        self.assertEqual([c for _, c, _ in self.world.published], ["one"])
        self.run_it("2027-01-05T11:17:00")
        self.assertEqual([c for _, c, _ in self.world.published], ["one", "two"])

    def test_post_now_button_ignores_the_daily_limit(self):
        self.queue({"date": "2027-01-04", "caption": "one"}, {"date": "2027-01-04", "caption": "two"})
        self.run_it("2027-01-04T11:17:00")
        self.run_it("2027-01-04T11:30:00", event="workflow_dispatch")
        self.assertEqual(len(self.world.published), 2)

    def test_hold_keeps_a_post_back(self):
        self.queue({"date": "2027-01-04", "posted": "hold"})
        self.run_it("2027-01-04T11:17:00", event="workflow_dispatch")
        self.assertEqual((self.world.published, self.rows()[0]["posted"]), ([], "hold"))

    def test_main_account_written_out_is_the_main_account(self):
        self.queue({"date": "2027-01-04", "account": "bardaleslabs"})
        self.assertEqual(self.run_it("2027-01-04T11:17:00")[0], 0)
        self.assertEqual(self.world.published[0][0], "bardaleslabs")

    # when it breaks
    def test_dead_key_is_reported_once_with_nothing_due_then_closes(self):
        self.queue()
        for _ in range(3):
            self.run_it("2027-01-04T09:00:00", gate=True, main="dead-secret-key")
        self.assertEqual([i["title"] for i in self.world.issues], ["@bardaleslabs can't post"])
        self.assertEqual(self.world.issues[0]["assignees"], ["Alonbbar6"])
        self.assertNotIn("dead-secret-key", str(self.world.issues))
        self.run_it("2027-01-04T10:00:00", gate=True)
        self.assertEqual(self.open_issues(), [])

    def test_dead_key_does_not_stop_the_other_account(self):
        self.queue({"date": "2027-01-04"}, {"date": "2027-01-04", "account": "prioritytaskmanager"})
        self.assertTrue(self.run_it("2027-01-04T11:00:00", gate=True, main="dead")[2])
        code, out, _ = self.run_it("2027-01-04T11:17:00", main="dead")
        self.assertEqual((code, [a for a, _, _ in self.world.published]), (1, ["prioritytaskmanager"]))
        self.assertEqual(self.rows()[0]["posted"], "no")

    def test_read_only_key_counts_as_broken(self):
        self.queue({"date": "2027-01-04"})
        self.assertFalse(self.run_it("2027-01-04T11:00:00", gate=True, main="read-only")[2])
        self.assertEqual(self.open_issues(), ["@bardaleslabs can't post"])

    def test_wrong_account_key_posts_nothing(self):
        self.queue({"date": "2027-01-04"})
        self.assertEqual(self.run_it("2027-01-04T11:17:00", main="good-ptm")[0], 1)
        self.assertEqual(self.world.published, [])

    def test_failed_post_is_reported_and_stays_queued(self):
        self.queue({"date": "2027-01-04", "caption": "broken"}, {"date": "2027-01-04", "account": "prioritytaskmanager"})
        self.world.fail_media.add("broken")
        self.assertEqual(self.run_it("2027-01-04T11:17:00")[0], 1)
        self.assertEqual(self.open_issues(), ["The 2027-01-04 post for @bardaleslabs failed"])
        self.assertEqual([r["posted"] for r in self.rows()], ["no", "yes"])

    def test_dry_run_checks_every_login_and_changes_nothing(self):
        self.queue({"date": "2027-01-04"})
        code, out, _ = self.run_it("2027-01-04T11:17:00", event="workflow_dispatch", dry=True, main="dead")
        self.assertEqual((code, self.world.published, self.world.issues), (1, [], []))
        self.assertIn("IG_TOKEN_PRIORITYTASKMANAGER can post as @prioritytaskmanager", out)


if __name__ == "__main__":
    unittest.main()
