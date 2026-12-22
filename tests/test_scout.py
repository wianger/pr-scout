import json
import os
import tempfile
import threading
import unittest
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from scout import __main__ as app
from scout import github, health, issues, llm, mail, mine, render

NOW = datetime(2026, 12, 22, tzinfo=UTC)
RULES = {"starter_max_age_days": 180, "max_age_days": 30, "max_comments": 20, "claim_expires_days": 21,
         "min_newcomer_prs": 8, "min_merge_rate": 0.25, "min_merge_rate_core": 0.12, "min_score": 7, "max_judged": 2, "max_median_days": 21, "max_per_repo": 2, "max_items": 5}


def ago(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def user(login, kind="User"):
    return {"login": login, "__typename": kind}


def comment(body, who="bob", days=1, assoc="NONE"):
    return {"body": body, "createdAt": ago(days), "author": user(who), "authorAssociation": assoc}


def issue(title="Data race in pool", body="It crashes.", labels=(), comments=(), days=2, links=(), assigned=0):
    return {"repo": "x/pool", "url": "https://github.com/x/pool/issues/1", "title": title, "body": body,
            "createdAt": ago(days), "author": user("alice"), "assignees": {"totalCount": assigned},
            "labels": {"nodes": [{"name": n} for n in labels]},
            "comments": {"totalCount": len(comments), "nodes": list(comments)},
            "timelineItems": {"nodes": list(links)}}


def dead(closer):
    return {"source": {"number": 9, "state": "CLOSED", "author": user("new"), "comments": {"nodes": [comment("no")]},
                       "closed": {"nodes": [{"actor": user(closer)}]}}}


def pr(state="MERGED", labels=(), author="new", days=60, took=2):
    return {"number": 1, "merged": state == "MERGED", "state": state, "createdAt": ago(days),
            "closedAt": ago(days - took), "author": user(author), "authorAssociation": "CONTRIBUTOR",
            "labels": {"nodes": [{"name": n} for n in labels]}}


class Health(unittest.TestCase):
    def test_open_and_closed_both_count_against_the_rate(self):
        h = health.summarize([pr(), pr("CLOSED"), pr("OPEN"), pr("CLOSED", ["Merged"])])
        self.assertEqual((h["merge_rate"], h["still_open"], h["median_days"]),
                         (0.5, 1, 2.0))

    def test_newcomers_drops_bots_insiders_and_repeat_authors(self):
        insider = {**pr(author="staff"), "authorAssociation": "MEMBER"}
        prs = [pr(author="new"), pr(author="old"), insider, pr(author="x[bot]")]
        with mock.patch.object(health, "graphql", return_value={"a0": {"issueCount": 0}, "a1": {"issueCount": 3}}):
            self.assertEqual([p["author"]["login"] for p in health.newcomers("x/y", prs)], ["new"])

    def test_verdict(self):
        good = {"newcomer_prs": 20, "merge_rate": 0.4, "median_days": 4}
        self.assertTrue(health.verdict(good, RULES)[0])
        for bad in ({"merge_rate": 0.02}, {"newcomer_prs": 3}, {"median_days": 40}):
            self.assertFalse(health.verdict({**good, **bad}, RULES)[0])
        self.assertFalse(health.verdict({**good, "merge_rate": 0.15}, RULES)[0])
        self.assertTrue(health.verdict({**good, "merge_rate": 0.15}, RULES, core=True)[0])
        self.assertFalse(health.verdict({**good, "merge_rate": 0.02}, RULES, core=True)[0])


class Issues(unittest.TestCase):
    def reject(self, **kw):
        return issues.reject_reason(issue(**kw), RULES, NOW)

    def test_clean_issue_passes(self):
        self.assertIsNone(self.reject())

    def test_taken(self):
        self.assertTrue(self.reject(assigned=1))
        self.assertTrue(self.reject(links=[{"source": {"number": 9, "state": "OPEN"}}]))
        self.assertIsNone(self.reject(links=[dead("new"), dead("stale[bot]"), {"source": {}}]))

    def test_maintainer_closed_an_earlier_pr(self):
        self.assertEqual(self.reject(links=[dead("boss")]), "维护者关过 PR #9")
        self.assertEqual([p["by"] for p in issues.dead_prs(issue(links=[dead("new")]))], ["author"])

    def test_author_has_a_fix_even_inside_a_quote(self):
        self.assertTrue(self.reject(body="> I have a candidate fix, may it be marked actionable so I can open a PR?"))
        self.assertTrue(self.reject(body="I have a working patch locally."))
        self.assertIsNone(self.reject(body="We have a cache. It needs a fix."))

    def test_claims(self):
        for s in ("I'd like to work on this", "Can I take this?", "/assign", "I'm working on it",
                  "I will submit a PR soon", "I opened a PR", "I'm new to the project and would love to take a look at this issue.",
                  "我来修这个"):
            self.assertEqual(self.reject(comments=[comment(s)]), "有人认领", s)

    def test_not_claims(self):
        for s in ("Feel free to open a PR", "PRs welcome", "I can reproduce this on main",
                  "> I'd like to work on this\nthanks", "```\nI will submit a PR\n```"):
            self.assertIsNone(self.reject(comments=[comment(s)]), s)

    def test_old_claim_expires(self):
        self.assertIsNone(self.reject(days=29, comments=[comment("I'd like to work on this", days=25)]))

    def test_author_checkbox(self):
        self.assertTrue(self.reject(body="- [x] I am willing to submit a PR"))
        self.assertIsNone(self.reject(body="- [ ] I am willing to submit a PR"))

    def test_kind_and_age(self):
        self.assertTrue(self.reject(title="[RFC]: new cache"))
        self.assertTrue(self.reject(labels=["question"]))
        self.assertTrue(self.reject(days=60))
        self.assertIsNone(self.reject(days=60, labels=["good first issue"]))


class Mine(unittest.TestCase):
    def act(self, **kw):
        base = {"state": "OPEN", "mergeable": "MERGEABLE", "createdAt": ago(3), "comments": {"nodes": []},
                "reviews": {"nodes": []}, "commits": {"nodes": [{"commit": {"committedDate": ago(3)}}]}}
        got = mine.action({**base, **kw}, "me", 7, NOW)
        return got and got[0]

    def test_actions(self):
        self.assertIsNone(self.act())
        self.assertEqual(self.act(state="CLOSED"), "closed")
        self.assertEqual(self.act(mergeable="CONFLICTING"), "conflict")
        self.assertEqual(self.act(reviews={"nodes": [comment("fix", days=1)]}), "reply")
        self.assertIsNone(self.act(comments={"nodes": [comment("fix", days=2), comment("done", "me", 1)]}))
        old = {"nodes": [{"commit": {"committedDate": ago(9)}}]}
        self.assertEqual(self.act(createdAt=ago(9), commits=old), "ping")


JUDGED = {"score": 8, "resume": 8, "fit": 8, "feasible": 8, "why": "w", "resume_line": "l", "first_step": "f",
          "effort": "e", "risk": "r"}


class Fake(BaseHTTPRequestHandler):
    replies = []

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        code, body = Fake.replies.pop(0)
        if code == "cut":  # 声称很长，只发一点就断开
            self.send_response(200)
            self.send_header("Content-Length", "9999")
            self.end_headers()
            self.wfile.write(b"{")
            return
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


class Network(unittest.TestCase):
    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        for p in (mock.patch("time.sleep"), mock.patch.dict(os.environ, DEEPSEEK_API_KEY="k", GITHUB_TOKEN="t")):
            p.start()
            self.addCleanup(p.stop)

    def test_llm_retries_bad_json_and_clamps(self):
        def reply(s):
            return 200, {"choices": [{"message": {"content": s}}]}
        Fake.replies = [reply("not json"), ("cut", None), reply('{"score": 99, "resume": 8, "fit": 7, "feasible": -1, "why": "ok"}')]
        out = llm.judge(issue(comments=[comment("hi")]), {"jobs": "j"}, {"url": self.url, "model": "m"}, "profile {x}")
        self.assertEqual((out["score"], out["feasible"], out["why"], out["risk"]), (10.0, 0.0, "ok", ""))

    def test_graphql_errors_are_not_swallowed(self):
        with mock.patch.object(github, "API", self.url):
            Fake.replies = [(502, {}), ("cut", None), (200, {"data": {"a": 1}})]
            self.assertEqual(github.graphql("{a}"), {"a": 1})
            Fake.replies = [(403, {"message": "secondary rate limit"}), (200, {"data": {"a": 2}})]
            github.time.sleep.reset_mock()
            self.assertEqual(github.graphql("{a}"), {"a": 2})
            github.time.sleep.assert_called_once_with(60.0)
            Fake.replies = [(200, {"data": {"a": None}, "errors": [{"type": "NOT_FOUND", "message": "gone"}]})]
            with self.assertRaises(github.GitHubError):
                github.graphql("{a}")


class App(unittest.TestCase):
    def test_pick_limits_per_repo(self):
        c = [{"repo": r, "score": s, "resume": s, "feasible": s} for r, s in (("a", 9), ("a", 8), ("a", 7.5), ("b", 7), ("b", 3))]
        self.assertEqual([x["score"] for x in app.pick(c, RULES)], [9, 8, 7])

    def run_find(self, found, state, judge):
        cfg = {"rules": RULES, "llm": {}, "repos": [{"name": "x/pool", "jobs": "j"}]}
        with mock.patch.object(app.issues, "fetch", return_value=found), mock.patch.object(app.llm, "judge", judge), \
                mock.patch.dict(os.environ, PROFILE="p"):
            warnings = []
            return app.find_issues(cfg, state, NOW, warnings), warnings

    def test_judged_once_and_failures_never_fall_back(self):
        good = {"newcomer_prs": 20, "merge_rate": 0.4, "median_days": 4, "merged": 8}
        state = {"health": {"x/pool": good}, "sent": {}, "judged": {}}
        found = [{**issue(days=d), "url": f"u{d}"} for d in (1, 2, 3)]
        judge = mock.Mock(return_value=JUDGED)
        items, warnings = self.run_find(found, state, judge)
        self.assertEqual((len(items), judge.call_count, len(warnings)), (2, 2, 1))  # max_judged=2，会说明没评完
        self.run_find(found, state, judge)
        self.assertEqual(judge.call_count, 3)  # 只补评剩下的一个
        low = {**JUDGED, "score": 3}
        items, _ = self.run_find([{**issue(), "url": "low"}], state, mock.Mock(return_value=low))
        self.assertEqual(items, [])
        self.assertEqual(app.slim(state["judged"]), {"low": {"score": 3, "comments": 0, "on": "2026-12-22"}})
        with self.assertRaises(RuntimeError):
            self.run_find([{**issue(), "url": "new"}], state, mock.Mock(side_effect=OSError("down")))

    def test_only_if_missed(self):
        today = (datetime.now(UTC) + timedelta(hours=8)).date().isoformat()
        with mock.patch("sys.argv", ["scout", "--only-if-missed"]), mock.patch.dict(os.environ, DEEPSEEK_API_KEY="k"), \
                mock.patch.object(app, "load_state", return_value={"last_run": today}), \
                mock.patch.object(app, "refresh_health") as work:
            self.assertEqual(app.main(), 0)
            work.assert_not_called()

    def test_state_round_trip_and_expiry(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s" / "state.json"
            s = app.load_state(p)
            s["sent"] = {"new": "2026-12-01", "old": "2025-01-01"}
            app.save_state(s, date(2026, 12, 22), p)
            self.assertEqual(app.load_state(p)["sent"], {"new": "2026-12-01"})

    def test_mail_escapes_and_sends(self):
        h = {"merge_rate": 0.5, "merged": 5, "newcomer_prs": 10, "median_days": 2}
        item = {"repo": "x/y", "url": "https://e/1", "title": "<script>x</script>", "health": h, "jobs": "j", "policy": None, "tried": "#9",
                **JUDGED}
        todo = {"repo": "x/z", "number": 1, "title": "t<b>", "url": "u", "kind": "conflict", "todo": "rebase"}
        repo = {"name": "x/r", "health": h, "ok": False, "why": "低", "jobs": "j"}
        html, text = render.render([item], [todo], [repo], ["w<i>"], date(2026, 12, 22))
        for bad in ("<script>", "t<b>", "w<i>"):
            self.assertNotIn(bad, html)
        for part in ("x/z", "x/r", "https://e/1", "#9", "rebase"):
            self.assertIn(part, html)
            self.assertIn(part, text)
        self.assertIn("没有新的 issue", render.render([], [todo], None, [], date(2026, 12, 22))[0])
        with mock.patch("smtplib.SMTP_SSL") as smtp, mock.patch.dict(os.environ, SMTP_USER="a@b.c", SMTP_PASSWORD="p"):
            mail.send({"host": "h", "port": 465}, "主题", html, text)
            msg = smtp.return_value.__enter__.return_value.send_message.call_args[0][0]
        self.assertEqual((msg["To"], msg["Subject"]), ("a@b.c", "主题"))

    def test_nothing_recorded_as_sent_when_mail_fails(self):
        with mock.patch("sys.argv", ["scout"]), mock.patch.dict(os.environ, DEEPSEEK_API_KEY="k"), \
                mock.patch.object(app, "refresh_health", return_value=False), \
                mock.patch.object(app, "find_issues", return_value=[]), \
                mock.patch.object(app, "find_mine", return_value=[{"repo": "x/y", "number": 1, "title": "t", "url": "u", "kind": "ping", "todo": "d"}]), \
                mock.patch.object(app.mail, "send", side_effect=RuntimeError("smtp")), \
                mock.patch.object(app, "save_state") as save:
            with self.assertRaises(RuntimeError):
                app.main()
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
