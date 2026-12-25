from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import health, issues, llm, mail, mine, render, review
from .github import GitHubError

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state" / "state.json"


def load_state(path: Path = STATE) -> dict:
    s = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {**{k: s.get(k, {}) for k in ("health", "sent", "judged", "reminded")}, "last_run": s.get("last_run", "")}


def load_profile() -> str:
    """Actions 里来自 Secret PROFILE；本地来自 profile.md（不提交）。"""
    text = os.environ.get("PROFILE") or ""
    if not text and (ROOT / "profile.md").exists():
        text = (ROOT / "profile.md").read_text(encoding="utf-8")
    if not text.strip():
        raise RuntimeError("缺少背景：设置 Secret PROFILE，或在本地写 profile.md")
    return text


def save_state(s: dict, today: date, path: Path = STATE) -> None:
    """仓库是公开的：judged 只有没推送的分数，评语不落盘；过线但没轮到的不记，下次重评。"""
    old = (today - timedelta(days=200)).isoformat()
    for k in ("sent", "reminded"):
        s[k] = {u: d for u, d in s[k].items() if d >= old}
    s["judged"] = {u: v for u, v in s["judged"].items() if v["on"] >= old}
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def parallel(fn, xs: list, warnings: list[str], what: str, workers: int = 5) -> list:
    """逐个调用；失败的记进 warnings 并返回 None，不影响其他仓库。"""
    def one(x):
        try:
            return fn(x)
        except (GitHubError, KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as e:
            name = x["name"] if "name" in x else x["url"]
            warnings.append(f"{name} {what}失败：{type(e).__name__} {str(e)[:120]}")
            return None
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, xs))


def refresh_health(cfg: dict, state: dict, now: datetime, warnings: list[str]) -> bool:
    limit = (now - timedelta(days=cfg["rules"]["health_refresh_days"])).date().isoformat()
    due = [r for r in cfg["repos"] if state["health"].get(r["name"], {}).get("measured_at", "") <= limit]
    for r, res in zip(due, parallel(lambda r: health.measure(r["name"], now), due, warnings, "健康度测量"),
                      strict=True):
        if res:
            state["health"][r["name"]] = res
    return bool(due)


def is_slow(c: dict, rules: dict) -> bool:
    a = c.get("attention")
    return bool(a) and a["recent"] >= rules["min_newcomer_prs"] and a["answered"] / a["recent"] < rules["min_answered"]


def ranked(cands: list[dict], rules: dict) -> list[dict]:
    """近期没什么人审外部 PR 的仓库排在后面。"""
    return sorted(cands, key=lambda c: (is_slow(c, rules), -c["score"], -c["resume"], -c["feasible"]))


def pick(cands: list[dict], rules: dict) -> list[dict]:
    """每个仓库限量；没什么人审的仓库只推一个。"""
    out, per_repo = [], Counter()
    for c in ranked(cands, rules):
        if c["score"] >= rules["min_score"] and per_repo[c["repo"]] < (1 if is_slow(c, rules) else rules["max_per_repo"]):
            per_repo[c["repo"]] += 1
            out.append(c)
    return out[:rules["max_items"]]


def check(c: dict, cfg: dict, profile: str) -> dict:
    """带上材料复核一个初评过线的候选，返回最终评语；veto 不为空就是不该推。"""
    facts = {"相关 PR": review.related(c["raw"], c["first"]["keywords"]), **review.siblings(c["raw"], c["pool"])}
    if a := c["attention"]:
        facts["仓库近三周的外部 PR"] = f"{a['recent']} 个，{a['answered']} 个有人回应"
    v = llm.review(c["raw"], c["repo_conf"], cfg["llm"], profile, facts)
    return {**v, "veto": llm.veto(v)}


def find_issues(cfg: dict, state: dict, now: datetime, warnings: list[str]) -> dict:
    """items 是推荐的；near 是没被否决、只差 1 分以内的；stats 是这次筛了多少、为什么没过。"""
    rules = cfg["rules"]
    active = [r for r in cfg["repos"] if r["name"] in state["health"]
              and health.verdict(state["health"][r["name"]], rules, r.get("core", False))[0]]
    cands = []
    for repo, found in zip(active, parallel(lambda r: issues.fetch(r["name"], r.get("labels")), active, warnings,
                                            "抓 issue ", 2), strict=True):  # 查询较重，并发高了会被限流
        dropped = Counter()
        for i in found or []:
            why_not = "已推送过" if i["url"] in state["sent"] else issues.reject_reason(i, rules, now)
            if why_not:
                dropped[why_not.split(" #")[0]] += 1
            else:
                cands.append({"url": i["url"], "repo_conf": repo, "raw": i, "pool": found})
        print(f"{repo['name']}: 抓到 {len(found or [])}，排除 {dict(dropped)}")

    profile = load_profile()
    today = now.date().isoformat()

    def seen(c: dict) -> bool:
        old = state["judged"].get(c["url"])
        return bool(old) and old["comments"] == c["raw"]["comments"]["totalCount"]

    def remember(c: dict, score: float) -> None:
        state["judged"][c["url"]] = {"score": score, "comments": c["raw"]["comments"]["totalCount"], "on": today}

    todo = [c for c in cands if not seen(c)]
    # 太多时先评新的；没评到的明天还在候选里
    todo.sort(key=lambda c: c["raw"]["createdAt"], reverse=True)
    if len(todo) > rules["max_judged"]:
        warnings.append(f"待评 issue {len(todo)} 个，这次只评最新的 {rules['max_judged']} 个")
        todo = todo[:rules["max_judged"]]
    print(f"候选 {len(cands)} 个，本次由模型评 {len(todo)} 个")
    good = []
    for c, v in zip(todo, ask_all(lambda c: llm.judge(c["raw"], c["repo_conf"], cfg["llm"], profile), todo, warnings, "初评"),
                    strict=True):
        if v and v["score"] < rules["min_first_score"]:
            remember(c, v["score"])
        elif v:
            good.append({**c, "first": v})

    good.sort(key=lambda c: (-c["first"]["score"], -c["first"]["feasible"]))
    if len(good) > rules["max_reviewed"]:
        warnings.append(f"初评过线 {len(good)} 个，这次只复核前 {rules['max_reviewed']} 个")
        good = good[:rules["max_reviewed"]]
    names = list({c["repo_conf"]["name"]: c["repo_conf"] for c in good}.values())
    attention = dict(zip((r["name"] for r in names),
                         parallel(lambda r: health.attention(r["name"], now), names, warnings, "近期审核情况查询", 3), strict=True))
    for c in good:
        c["attention"] = attention[c["repo_conf"]["name"]]
    print(f"初评过线 {len(good)} 个，逐个复核")
    out, near, reasons = [], [], Counter()
    for c, v in zip(good, ask_all(lambda c: check(c, cfg, profile), good, warnings, "复核"), strict=True):
        if not v:
            continue  # 没复核成功就不推，明天重来
        verdict = v["veto"] or ("复核分数不够" if v["score"] < rules["min_score"] else None)
        print(f"  {c['first']['score']:g} → {v['score']:g} {verdict or '通过'} {c['url']}")
        r = c["repo_conf"]
        if verdict:
            remember(c, min(v["score"], rules["min_first_score"] - 1))
            reasons[verdict.split(" #")[0]] += 1
            if v["veto"] or v["score"] < rules["min_score"] - 1:
                continue
        (near if verdict else out).append({**v, "repo": r["name"], "url": c["url"], "title": c["raw"]["title"], "jobs": r["jobs"], "policy": r.get("policy"),
                    "tried": "、".join(f"#{p['number']}" for p in issues.dead_prs(c["raw"])),
                    "health": state["health"][r["name"]], "attention": c["attention"]})
    stats = {"candidates": len(cands), "judged": len(todo), "reviewed": len(good), "reasons": dict(reasons.most_common())}
    return {"items": pick(out, rules), "near": ranked(near, rules)[:rules["max_near"]], "stats": stats}


def ask_all(fn, xs: list, warnings: list[str], what: str) -> list:
    """并发调模型。个别失败明天重试；全部失败就报错，不拿别的办法凑数。"""
    failed: list[str] = []
    out = parallel(fn, xs, failed, what, 16)
    if failed and len(failed) == len(xs):
        raise RuntimeError(f"{what}全部失败：{failed[0]}")
    if failed:
        warnings.append(f"{len(failed)} 个 issue {what}失败，明天重试。例：{failed[0]}")
    return out


def judge_only(urls: list[str], cfg: dict, now: datetime) -> None:
    """对指定 issue 跑一遍初评和复核，用来检查判断准不准。不发邮件，不改 state。"""
    profile, confs = load_profile(), {r["name"]: r for r in cfg["repos"]}
    raw = issues.fetch_many(urls)
    warnings: list[str] = []
    names = [confs[n] for n in sorted({i["repo"] for i in raw.values()})]
    pools = parallel(lambda r: issues.fetch(r["name"], r.get("labels")), names, warnings, "抓 issue ", 2)
    attention = parallel(lambda r: health.attention(r["name"], now), names, warnings, "近期审核情况查询", 3)
    at = {r["name"]: n for n, r in enumerate(names)}
    cands = [{"url": u, "raw": i, "repo_conf": confs[i["repo"]], "pool": pools[at[i["repo"]]] or [], "attention": attention[at[i["repo"]]]}
             for u, i in raw.items()]
    print(f"材料备齐，{len(cands)} 个")

    def both(c: dict) -> tuple[dict, dict]:
        start = time.monotonic()
        c["first"] = llm.judge(c["raw"], c["repo_conf"], cfg["llm"], profile)
        v = check(c, cfg, profile)
        print(f"用时 {time.monotonic() - start:.0f} 秒 {c['url']}")
        return c["first"], v
    for c, got in zip(cands, parallel(both, cands, warnings, "评估", 16), strict=True):
        if got:
            first, v = got
            print(f"{first['score']:g} → {v['score']:g} {v['veto'] or '无否决'} [overlap={v['overlap']} taken={v['taken']} "
                  f"verify={v['can_verify']} scope={v['scope']} wanted={v['wanted']} "
                  f"简历{v['resume']:g} 契合{v['fit']:g} 把握{v['feasible']:g}] {c['url']}")
            print(f"    过滤：{issues.reject_reason(c['raw'], cfg['rules'], now) or '无'}")
            if not os.environ.get("GITHUB_ACTIONS"):  # 公开日志里不放评语
                print(f"    {v['why']}\n    风险：{v['risk']}")
    print("\n".join(warnings))


def follow_up(cfg: dict, state: dict, now: datetime, warnings: list[str]) -> list[dict]:
    """最近推荐过的 issue 现在怎样，还能做的排前面。"""
    since = (now - timedelta(days=cfg["rules"]["follow_up_days"])).date().isoformat()
    urls = sorted((u for u, d in state["sent"].items() if d >= since), key=lambda u: state["sent"][u], reverse=True)
    try:
        found = issues.fetch_many(urls)
    except GitHubError as e:
        warnings.append(f"之前推荐的 issue 查询失败：{str(e)[:120]}")
        return []
    out = []
    for u in urls:
        if i := found.get(u):
            free, now_is = issues.progress(i, cfg["github_user"], cfg["rules"], now)
            if free and state["judged"].get(u, {}).get("score", 10) < cfg["rules"]["min_score"]:  # 推过之后又被复核否决
                free, now_is = False, "复核后不建议"
            out.append({"url": u, "repo": i["repo"], "number": i["number"], "title": i["title"], "free": free, "status": now_is})
    return sorted(out, key=lambda x: not x["free"])


def find_mine(cfg: dict, state: dict, now: datetime, warnings: list[str]) -> list[dict]:
    user, conf, out = cfg["github_user"], cfg["mine"], []
    try:
        prs = mine.fetch(user, conf["exclude_owners"], now)
    except GitHubError as e:
        warnings.append(f"你的 PR 查询失败：{str(e)[:120]}")
        return []
    limit = (now - timedelta(days=conf["remind_every_days"])).date().isoformat()
    for pr in prs:
        act = mine.action(pr, user, conf["idle_days"], now)
        if act and state["reminded"].get(f"{pr['url']} {act[0]}", "") <= limit:
            out.append({"repo": pr["repository"]["nameWithOwner"], "number": pr["number"], "title": pr["title"],
                        "url": pr["url"], "kind": act[0], "todo": act[1]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(prog="scout", description="每天找值得提 PR 的 AI infra issue 并发邮件")
    ap.add_argument("--dry-run", action="store_true", help="不发邮件、不标记已推送，写到 preview.html（健康度和模型评分会缓存）")
    ap.add_argument("--only-if-missed", action="store_true", help="今天（北京时间）已经成功跑过就跳过")
    ap.add_argument("--judge", nargs="+", metavar="URL", help="只评估给定的 issue，看模型判断准不准")
    args = ap.parse_args()
    if not os.environ.get("DEEPSEEK_API_KEY"):
        sys.exit("缺少 DEEPSEEK_API_KEY")
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    now, state, warnings = datetime.now(UTC), load_state(), []
    today = (now + timedelta(hours=8)).date()
    if args.judge:
        judge_only(args.judge, cfg, now)
        return 0
    if args.only_if_missed and state["last_run"] == today.isoformat():
        print("今天已经跑过，跳过")
        return 0

    measured = refresh_health(cfg, state, now, warnings)
    found = find_issues(cfg, state, now, warnings)
    items, near = found["items"], found["near"]
    todo = find_mine(cfg, state, now, warnings)
    before = follow_up(cfg, state, now, warnings)
    repos = None
    if measured:
        repos = []
        for r in cfg["repos"]:
            if hl := state["health"].get(r["name"]):
                ok, why = health.verdict(hl, cfg["rules"], r.get("core", False))
                repos.append({"name": r["name"], "health": hl, "ok": ok, "why": why, "jobs": r["jobs"]})
        repos.sort(key=lambda r: (-r["ok"], -r["health"]["merge_rate"]))
    for w in warnings:
        print("警告：", w, file=sys.stderr)

    html, text = render.render(items, todo, repos, warnings, today, before, near, found["stats"])
    if args.dry_run:
        (ROOT / "preview.html").write_text(html, encoding="utf-8")
        if os.environ.get("GITHUB_ACTIONS"):  # 公开仓库的日志谁都能看，只打印分数和链接
            for i in items:
                print(f"{i['score']:g} 分 {i['url']}")
        else:
            print(text)
        kept = load_state()
        kept["health"], kept["judged"] = state["health"], state["judged"]
        save_state(kept, today)
        return 0
    # 没有推荐也发，不然分不清是没有还是程序坏了
    subject = (f"PR Scout {today:%m-%d}：" + (f"{len(items)} 个 issue" if items else "没有过线的 issue")
               + (f"，{len(near)} 个差一点" if near else "") + (f"，{len(todo)} 个 PR 待处理" if todo else ""))
    mail.send(cfg["smtp"], subject, html, text)
    print("邮件已发送")
    state["sent"].update({i["url"]: today.isoformat() for i in items})
    state["reminded"].update({f"{m['url']} {m['kind']}": today.isoformat() for m in todo})
    state["last_run"] = today.isoformat()
    save_state(state, today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
