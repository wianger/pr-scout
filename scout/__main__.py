from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import health, issues, llm, mail, mine, render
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


def slim(judged: dict) -> dict:
    """仓库是公开的：没过线的只存分数，过线但没推送的不存（下次重评），评语不落盘。"""
    return {u: {k: v[k] for k in ("score", "comments", "on")} for u, v in judged.items() if not v.get("keep_out")}


def save_state(s: dict, today: date, path: Path = STATE) -> None:
    old = (today - timedelta(days=200)).isoformat()
    for k in ("sent", "reminded"):
        s[k] = {u: d for u, d in s[k].items() if d >= old}
    s["judged"] = {u: v for u, v in slim(s["judged"]).items() if v["on"] >= old}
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


def pick(cands: list[dict], rules: dict) -> list[dict]:
    out, per_repo = [], {}
    for c in sorted(cands, key=lambda c: (-c["score"], -c["resume"], -c["feasible"])):
        if c["score"] >= rules["min_score"] and per_repo.get(c["repo"], 0) < rules["max_per_repo"]:
            per_repo[c["repo"]] = per_repo.get(c["repo"], 0) + 1
            out.append(c)
    return out[:rules["max_items"]]


def find_issues(cfg: dict, state: dict, now: datetime, warnings: list[str]) -> list[dict]:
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
                cands.append({"url": i["url"], "repo_conf": repo, "raw": i})
        print(f"{repo['name']}: 抓到 {len(found or [])}，排除 {dict(dropped)}")

    profile = load_profile()
    today = now.date().isoformat()

    def cached(c: dict) -> dict | None:
        old = state["judged"].get(c["url"])
        return old if old and old["comments"] == c["raw"]["comments"]["totalCount"] else None

    todo = [c for c in cands if not cached(c)]
    # 太多时先评新的；没评到的明天还在候选里
    todo.sort(key=lambda c: c["raw"]["createdAt"], reverse=True)
    if len(todo) > rules["max_judged"]:
        warnings.append(f"待评 issue {len(todo)} 个，这次只评最新的 {rules['max_judged']} 个")
        todo = todo[:rules["max_judged"]]
    print(f"候选 {len(cands)} 个，本次由模型评 {len(todo)} 个")
    failed: list[str] = []
    done = parallel(lambda c: llm.judge(c["raw"], c["repo_conf"], cfg["llm"], profile), todo, failed, "模型评估", 8)
    for c, v in zip(todo, done, strict=True):
        if v:
            state["judged"][c["url"]] = {**v, "comments": c["raw"]["comments"]["totalCount"], "on": today,
                                         "keep_out": v["score"] >= rules["min_score"]}
    if failed and len(failed) == len(todo):
        raise RuntimeError(f"DeepSeek 全部调用失败：{failed[0]}")
    if failed:
        warnings.append(f"{len(failed)} 个 issue 模型评估失败，明天重试。例：{failed[0]}")

    judged = []
    for c in cands:
        if (v := cached(c)) and v.get("keep_out"):
            r = c["repo_conf"]
            judged.append({**v, "repo": r["name"], "url": c["url"], "title": c["raw"]["title"], "jobs": r["jobs"],
                           "policy": r.get("policy"),
                           "tried": "、".join(f"#{p['number']}" for p in issues.dead_prs(c["raw"])), "health": state["health"][r["name"]]})
    return pick(judged, rules)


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
    args = ap.parse_args()
    if not os.environ.get("DEEPSEEK_API_KEY"):
        sys.exit("缺少 DEEPSEEK_API_KEY")
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    now, state, warnings = datetime.now(UTC), load_state(), []
    today = (now + timedelta(hours=8)).date()
    if args.only_if_missed and state["last_run"] == today.isoformat():
        print("今天已经跑过，跳过")
        return 0

    measured = refresh_health(cfg, state, now, warnings)
    items = find_issues(cfg, state, now, warnings)
    todo = find_mine(cfg, state, now, warnings)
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

    html, text = render.render(items, todo, repos, warnings, today)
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
    if items or todo or repos or warnings:
        subject = f"PR Scout {today:%m-%d}：{len(items)} 个 issue" + (f"，{len(todo)} 个 PR 待处理" if todo else "")
        mail.send(cfg["smtp"], subject, html, text)
        print("邮件已发送")
    else:
        print("今天没有值得推送的")
    state["sent"].update({i["url"]: today.isoformat() for i in items})
    state["reminded"].update({f"{m['url']} {m['kind']}": today.isoformat() for m in todo})
    state["last_run"] = today.isoformat()
    save_state(state, today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
