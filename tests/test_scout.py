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
from scout import github, health, issues, llm, mail, mine, render, review

NOW = datetime(2026, 12, 22, tzinfo=UTC)
RULES = {"starter_max_age_days": 180, "max_age_days": 30, "max_comments": 20, "claim_expires_days": 21,
         "min_newcomer_prs": 8, "min_merge_rate": 0.25, "min_merge_rate_core": 0.12, "min_score": 7, "min_first_score": 6, "max_judged": 2, "max_median_days": 21, "max_per_repo": 2, "max_items": 5,
         "max_reviewed": 10, "max_near": 3, "min_answered": 0.3, "follow_up_days": 10}


def ago(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def user(login, kind="User"):
    return {"login": login, "__typename": kind}


def comment(body, who="bob", days=1, assoc="NONE"):
    return {"body": body, "createdAt": ago(days), "author": user(who), "authorAssociation": assoc}


def issue(title="Data race in pool", body="It crashes.", labels=(), comments=(), days=2, links=(), assigned=0):
    return {"repo": "x/pool", "number": 1, "state": "OPEN", "url": "https://github.com/x/pool/issues/1", "title": title, "body": body,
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
                  "I have reproduced this and started working on the fix", "我来修这个"):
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


class Fetch(unittest.TestCase):
    def test_smaller_pages_after_server_errors(self):
        page = {"repository": {"issues": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [issue()]}}}
        with mock.patch.object(issues, "graphql", side_effect=[github.GitHubError("HTTP 502"), page]) as g:
            self.assertEqual(len(issues.fetch("x/pool")), 1)
            self.assertIn("first: 12,", g.call_args[0][0])
        with mock.patch.object(issues, "graphql", side_effect=github.GitHubError("down")) as g, self.assertRaises(github.GitHubError):
            issues.fetch("x/pool")
        self.assertEqual(g.call_count, 3)


class Progress(unittest.TestCase):
    def test_status_of_recommended_issues(self):
        def now_is(**kw):
            state = kw.pop("state", "OPEN")
            return issues.progress({**issue(**kw), "state": state}, "me", RULES, NOW)
        link = {"number": 7, "state": "OPEN", "author": user("other")}
        self.assertEqual(now_is(days=100), (True, "还没人做"))  # 推荐过的不因为旧而算不能做
        self.assertEqual(now_is(links=[{"source": link}]), (False, "已有 PR #7"))
        self.assertEqual(now_is(links=[{"source": {**link, "author": user("me")}}]), (False, "你的 PR #7 进行中"))
        self.assertEqual(now_is(state="CLOSED"), (False, "已关闭"))
        self.assertEqual(now_is(comments=[comment("I'll fix this")]), (False, "有人认领"))


def full_pr(number, state="OPEN"):
    return {"number": number, "state": state, "title": "t", "createdAt": ago(1), "body": "b", "author": user("z"), "files": None,
            "comments": {"nodes": [comment("not needed", "boss", 1, "MEMBER"), comment("noise", "x[bot]")]}, "reviews": {"nodes": []}}


class Review(unittest.TestCase):
    def test_mentions(self):
        body = "See #2805 and x/pool#12, https://github.com/x/pool/pull/34; not other/repo#56 or #1.\n```\n#99 0xdead\n```"
        i = issue(body=body, comments=[comment("dup of #77"), comment("#88", "ci[bot]")])
        self.assertEqual(review.mentions({**i, "number": 12}), [2805, 34, 77])

    def test_related_merges_mentions_and_search(self):
        replies = [{"repository": {"m2805": full_pr(2805), "m44": {}, "m45": None}},
                   {"k0": {"nodes": [full_pr(2805), full_pr(9, "MERGED"), {}]}}]
        with mock.patch.object(review, "graphql", side_effect=replies) as g:
            got = review.related(issue(body="#2805 #44 #45"), ['drain"Queue', "ab"])
        self.assertEqual([(p["number"], p["state"]) for p in got], [(2805, "OPEN"), (9, "MERGED")])
        self.assertEqual(got[0]["讨论"], ["[MEMBER] not needed"])
        self.assertNotIn("k1:", g.call_args[0][0])

    def test_siblings(self):
        taken = {**issue(links=[{"source": {"number": 9, "state": "OPEN"}}]), "number": 2}
        other = {**issue(), "number": 3, "author": user("carol")}
        self.assertEqual(list(review.siblings(issue(), [issue(), taken, other]).values()), [1, 1])

    def test_parse_and_veto(self):
        ok = {**REVIEWED, "overlap": "partial", "overlap_prs": [5, 6]}
        v = llm.parse_review(json.dumps(ok), {5})
        self.assertEqual((v["overlap_prs"], llm.veto(v)), ([5], None))  # 材料里没有的编号去掉
        for bad in ({"overlap": "full"}, {"taken": True}, {"can_verify": False}, {"scope": "design"}, {"scope": "hard"}, {"wanted": "no"}):
            self.assertTrue(llm.veto({**v, **bad}), bad)
        for bad in ({"overlap": "maybe"}, {"can_verify": "yes"}):
            with self.assertRaises(ValueError):
                llm.parse_review(json.dumps({**ok, **bad}), set())

    def test_long_body_keeps_its_end(self):
        text = llm.describe(issue(body="a" * 9000 + "I will not submit a fix"), {"jobs": "j"}, 3000, 100, 5)
        self.assertIn("I will not submit a fix", text)
        self.assertLess(len(text), 3300)

    def test_answered(self):
        def p(**kw):
            return {**pr("OPEN"), "reviews": {"nodes": []}, "comments": {"nodes": []}, **kw}
        self.assertFalse(health.answered(p()))
        self.assertFalse(health.answered(p(comments={"nodes": [comment("+1"), comment("x", "ci[bot]", 1, "MEMBER"), comment("ping", "new")]})))
        self.assertTrue(health.answered(p(comments={"nodes": [comment("hi", "boss", 1, "MEMBER")]})))
        self.assertTrue(health.answered(p(reviews={"nodes": [comment("hi", "boss")]})))
        self.assertTrue(health.answered(p(merged=True)))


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
          "effort": "e", "risk": "r", "keywords": []}
REVIEWED = {**JUDGED, "overlap": "none", "overlap_prs": [], "taken": False, "can_verify": True, "scope": "clear", "wanted": "yes"}


class Fake(BaseHTTPRequestHandler):
    replies, seen = [], []

    def do_POST(self):
        Fake.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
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

    def test_review_gives_up_on_slow_or_cut_answers_and_eases_off(self):
        def reply(why):
            return 200, {"choices": [{"finish_reason": why, "message": {"content": json.dumps(REVIEWED)}}]}
        Fake.replies, Fake.seen = [reply("length"), reply("stop")], []
        out = llm.review(issue(), {"jobs": "j"}, {"url": self.url, "model": "m"}, "p", {"相关 PR": []})
        self.assertEqual((out["score"], [x["reasoning_effort"] for x in Fake.seen]), (8, ["high", "low"]))
        endless = mock.Mock(read1=mock.Mock(return_value=b"\n"))
        with self.assertRaises(TimeoutError):
            llm.read_all(endless, 0.01)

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
            missing = {"type": "NOT_FOUND", "message": "gone"}
            Fake.replies = [(200, {"data": {"a": None}, "errors": [missing]})]
            self.assertEqual(github.graphql("{a}", allow_missing=True), {"a": None})
            Fake.replies = [(200, {"data": {"a": None}, "errors": [missing, {"type": "OTHER", "message": "boom"}]})]
            with self.assertRaises(github.GitHubError):
                github.graphql("{a}", allow_missing=True)


class App(unittest.TestCase):
    def test_pick_limits_per_repo(self):
        c = [{"repo": r, "score": s, "resume": s, "feasible": s} for r, s in (("a", 9), ("a", 8), ("a", 7.5), ("b", 7), ("b", 3))]
        self.assertEqual([x["score"] for x in app.pick(c, RULES)], [9, 8, 7])

    def test_slow_repos_rank_last_and_get_one(self):
        slow, fine = {"recent": 60, "answered": 15}, {"recent": 60, "answered": 30}
        c = [{"repo": r, "score": s, "resume": s, "feasible": s, "attention": a}
             for r, s, a in (("a", 9, slow), ("a", 9, slow), ("b", 7, fine), ("c", 8, None))]
        self.assertEqual([x["repo"] for x in app.pick(c, RULES)], ["c", "b", "a"])

    def run_find(self, found, state, judge, second=None):
        cfg = {"rules": RULES, "llm": {}, "repos": [{"name": "x/pool", "jobs": "j"}]}
        with mock.patch.object(app.issues, "fetch", return_value=found), mock.patch.object(app.llm, "judge", judge), \
                mock.patch.object(app.llm, "review", second or mock.Mock(return_value=REVIEWED)), \
                mock.patch.object(app.review, "related", return_value=[]), \
                mock.patch.object(app.health, "attention", return_value={"recent": 20, "answered": 10}), \
                mock.patch.dict(os.environ, PROFILE="p"):
            warnings = []
            self.found = app.find_issues(cfg, state, NOW, warnings)
            return self.found["items"], warnings

    def state(self):
        good = {"newcomer_prs": 20, "merge_rate": 0.4, "median_days": 4, "merged": 8}
        return {"health": {"x/pool": good}, "sent": {}, "judged": {}}

    def test_first_round(self):
        state, found = self.state(), [{**issue(days=d), "url": f"u{d}"} for d in (1, 2, 3)]
        items, warnings = self.run_find(found, state, mock.Mock(return_value=JUDGED))
        self.assertEqual((len(items), len(warnings)), (2, 1))  # max_judged=2，会说明没评完
        self.assertEqual(state["judged"], {})  # 过线的不落盘
        low = mock.Mock(return_value={**JUDGED, "score": 3})
        for _ in range(2):
            self.assertEqual(self.run_find([{**issue(), "url": "low"}], state, low)[0], [])
        self.assertEqual(low.call_count, 1)  # 没有新评论就不重评
        self.assertEqual(state["judged"], {"low": {"score": 3, "comments": 0, "on": "2026-12-22"}})
        with self.assertRaises(RuntimeError):
            self.run_find([{**issue(), "url": "new"}], state, mock.Mock(side_effect=OSError("down")))

    def test_review_decides(self):
        first = mock.Mock(return_value={**JUDGED, "score": 6})  # 初评差一点的也给复核机会
        for second in ({**REVIEWED, "can_verify": False}, {**REVIEWED, "score": 5}):
            state = self.state()
            items, _ = self.run_find([issue()], state, first, mock.Mock(return_value=second))
            self.assertEqual(items, [])
            self.assertLess(state["judged"][issue()["url"]]["score"], RULES["min_score"])
        state, found = self.state(), [{**issue(), "url": f"u{n}"} for n in (1, 2)]
        items, warnings = self.run_find(found, state, first, mock.Mock(side_effect=[OSError("down"), REVIEWED]))
        self.assertEqual((len(items), len(warnings), state["judged"]), (1, 1, {}))  # 没复核成的不推，明天重来

    def test_near_misses(self):
        found = [{**issue(), "url": f"u{n}"} for n in (1, 2, 3)]
        second = mock.Mock(side_effect=lambda i, *a: {**REVIEWED, "score": {"u1": 6, "u2": 6, "u3": 5.5}[i["url"]], "can_verify": i["url"] != "u2"})
        state = self.state()
        with mock.patch.dict(RULES, max_judged=9):
            items, _ = self.run_find(found, state, mock.Mock(return_value=JUDGED), second)
        self.assertEqual((items, [x["url"] for x in self.found["near"]]), ([], ["u1"]))  # 被否决的、差得多的都不列
        self.assertEqual(self.found["stats"], {"candidates": 3, "judged": 3, "reviewed": 3, "reasons": {"复核分数不够": 2, "没有条件验证": 1}})
        self.assertEqual(len(state["judged"]), 3)

    def test_mail_goes_out_even_with_nothing_to_recommend(self):
        found = {"items": [], "near": [], "stats": {"candidates": 5, "judged": 0, "reviewed": 0, "reasons": {}}}
        with mock.patch("sys.argv", ["scout"]), mock.patch.dict(os.environ, DEEPSEEK_API_KEY="k"), \
                mock.patch.object(app, "refresh_health", return_value=False), mock.patch.object(app, "find_issues", return_value=found), \
                mock.patch.object(app, "follow_up", return_value=[]), mock.patch.object(app, "find_mine", return_value=[]), \
                mock.patch.object(app.mail, "send") as send, mock.patch.object(app, "save_state") as save:
            self.assertEqual(app.main(), 0)
        self.assertIn("没有过线的 issue", send.call_args[0][1])
        self.assertIn("5 个候选", send.call_args[0][2])
        save.assert_called_once()

    def test_follow_up(self):
        state = {"sent": {"a": "2026-12-20", "b": "2026-12-21", "c": "2026-12-19", "old": "2026-11-01"}, "judged": {"b": {"score": 4}}}
        found = {"a": issue(), "b": issue(), "c": issue(assigned=1)}
        with mock.patch.object(app.issues, "fetch_many", return_value=found) as get:
            got = app.follow_up({"rules": RULES, "github_user": "me"}, state, NOW, [])
        self.assertEqual(get.call_args[0][0], ["b", "a", "c"])
        self.assertEqual([(x["url"], x["status"]) for x in got], [("a", "还没人做"), ("b", "复核后不建议"), ("c", "已指派")])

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
                "attention": {"recent": 60, "answered": 15}, **REVIEWED, "overlap_prs": [2805]}
        todo = {"repo": "x/z", "number": 1, "title": "t<b>", "url": "u", "kind": "conflict", "todo": "rebase"}
        repo = {"name": "x/r", "health": h, "ok": False, "why": "低", "jobs": "j"}
        html, text = render.render([item], [todo], [repo], ["w<i>"], date(2026, 12, 22),
                                   [{"url": "https://e/2", "repo": "x/q", "number": 2, "title": "b<u>", "free": False, "status": "已有 PR #4"}])
        for bad in ("<script>", "t<b>", "w<i>", "b<u>"):
            self.assertNotIn(bad, html)
        for part in ("x/z", "x/r", "https://e/1", "#9", "rebase", "#2805", "15/60", "https://e/2", "已有 PR #4"):
            self.assertIn(part, html)
            self.assertIn(part, text)
        near = {**item, "title": "n<i>", "url": "https://e/3", "risk": "维护者没回应<b>"}
        stats = {"candidates": 152, "judged": 38, "reviewed": 15, "reasons": {"要先定方案": 7}}
        html, text = render.render([], [todo], None, [], date(2026, 12, 22), near=[near], stats=stats)
        for part in ("没有过线的 issue", "差一点的", "https://e/3", "维护者没回应", "152 个候选", "要先定方案 7 个"):
            self.assertIn(part, html)
            self.assertIn(part, text)
        self.assertNotIn("n<i>", html)
        self.assertNotIn("没回应<b>", html)
        with mock.patch("smtplib.SMTP_SSL") as smtp, mock.patch.dict(os.environ, SMTP_USER="a@b.c", SMTP_PASSWORD="p"):
            mail.send({"host": "h", "port": 465}, "主题", html, text)
            msg = smtp.return_value.__enter__.return_value.send_message.call_args[0][0]
        self.assertEqual((msg["To"], msg["Subject"]), ("a@b.c", "主题"))

    def test_nothing_recorded_as_sent_when_mail_fails(self):
        with mock.patch("sys.argv", ["scout"]), mock.patch.dict(os.environ, DEEPSEEK_API_KEY="k"), \
                mock.patch.object(app, "refresh_health", return_value=False), \
                mock.patch.object(app, "find_issues", return_value={"items": [], "near": [], "stats": None}), \
                mock.patch.object(app, "follow_up", return_value=[]), \
                mock.patch.object(app, "find_mine", return_value=[{"repo": "x/y", "number": 1, "title": "t", "url": "u", "kind": "ping", "todo": "d"}]), \
                mock.patch.object(app.mail, "send", side_effect=RuntimeError("smtp")), \
                mock.patch.object(app, "save_state") as save:
            with self.assertRaises(RuntimeError):
                app.main()
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
