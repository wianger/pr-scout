"""仓库健康度：一个从没在这里合并过代码的人，提的 PR 有多大机会被合并。

取 30–120 天前创建的 PR（给足审核时间；按创建时间取，不会只看到已经处理完的），
只留外部新人的，仍然开着的和被关掉的都算没合并。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import median

from .github import graphql, is_bot, quote

SLICES = 6
PER_SLICE = 40
INSIDERS = {"MEMBER", "OWNER", "COLLABORATOR"}


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def landed(pr: dict) -> bool:
    """PyTorch 等仓库由机器人合入，PR 显示为 closed，靠 Merged 标签识别。"""
    return pr["merged"] or any(x["name"] == "Merged" for x in pr["labels"]["nodes"])


def sample_prs(repo: str, now: datetime) -> list[dict]:
    start, end = now - timedelta(days=120), now - timedelta(days=30)
    step = (end - start) / SLICES
    parts = []
    for i in range(SLICES):
        a = (start + step * i).strftime("%Y-%m-%dT%H:%M:%SZ")
        b = (start + step * (i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = quote(f"repo:{repo} is:pr draft:false created:{a}..{b} sort:created-asc")
        parts.append(f"""s{i}: search(type: ISSUE, first: {PER_SLICE}, query: {q}) {{ nodes {{
          ... on PullRequest {{ number merged state createdAt closedAt authorAssociation
            author {{ login __typename }} labels(first: 15) {{ nodes {{ name }} }} }} }} }}""")
    seen = {}
    for part in parts:
        for s in graphql("{" + part + "}").values():
            seen.update({p["number"]: p for p in s["nodes"] if p})
    return list(seen.values())


def newcomers(repo: str, prs: list[dict]) -> list[dict]:
    """作者在提这个 PR 之前，在该仓库没有任何已合并 PR。"""
    prs = [p for p in prs if p["author"] and not is_bot(p["author"])
           and p["authorAssociation"] not in INSIDERS]
    how = "label:Merged" if any(landed(p) and not p["merged"] for p in prs) else "is:merged"
    out = []
    for i in range(0, len(prs), 25):
        chunk = prs[i:i + 25]
        q = "\n".join(
            f"a{j}: search(type: ISSUE, first: 0, query: "
            + quote(f"repo:{repo} is:pr {how} author:{p['author']['login']} created:<{p['createdAt']}")
            + ") { issueCount }" for j, p in enumerate(chunk))
        data = graphql("{" + q + "}")
        out += [p for j, p in enumerate(chunk) if data[f"a{j}"]["issueCount"] == 0]
    return out


def summarize(prs: list[dict]) -> dict:
    n = len(prs)
    ok = [p for p in prs if landed(p)]
    days = [(parse_time(p["closedAt"]) - parse_time(p["createdAt"])).total_seconds() / 86400 for p in ok]
    return {
        "newcomer_prs": n,
        "newcomer_authors": len({p["author"]["login"] for p in prs}),
        "merged": len(ok),
        "merge_rate": round(len(ok) / n, 3) if n else 0.0,
        "median_days": round(median(days), 1) if days else None,
        "still_open": sum(p["state"] == "OPEN" for p in prs),
    }


def measure(repo: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    out = summarize(newcomers(repo, sample_prs(repo, now)))
    out["measured_at"] = now.date().isoformat()
    return out


def answered(pr: dict) -> bool:
    """合并了、有别人 review 过，或有维护者评论过。"""
    me = (pr["author"] or {}).get("login")

    def human(x: dict) -> bool:
        return bool(x["author"]) and not is_bot(x["author"]) and x["author"]["login"] != me
    return landed(pr) or any(human(r) for r in pr["reviews"]["nodes"]) \
        or any(human(c) and c["authorAssociation"] in INSIDERS for c in pr["comments"]["nodes"])


def attention(repo: str, now: datetime) -> dict:
    """最近的外部 PR 有多少得到过回应。合并率看的是 1–4 个月前，看不出现在有没有积压。"""
    parts = []
    for i, (a, b) in enumerate(((21, 15), (15, 9), (9, 4))):
        q = quote(f"repo:{repo} is:pr draft:false created:{now - timedelta(days=a):%Y-%m-%d}..{now - timedelta(days=b + 1):%Y-%m-%d}")
        parts.append(f"""s{i}: search(type: ISSUE, first: 25, query: {q}) {{ nodes {{ ... on PullRequest {{
          number merged authorAssociation author {{ login __typename }} labels(first: 15) {{ nodes {{ name }} }}
          reviews(first: 5) {{ nodes {{ author {{ login __typename }} }} }}
          comments(first: 8) {{ nodes {{ authorAssociation author {{ login __typename }} }} }} }} }} }}""")
    prs = {}
    for part in parts:
        for s in graphql("{" + part + "}").values():
            prs.update({p["number"]: p for p in s["nodes"] if p})
    outside = [p for p in prs.values() if p["author"] and not is_bot(p["author"]) and p["authorAssociation"] not in INSIDERS]
    return {"recent": len(outside), "answered": sum(map(answered, outside))}


def verdict(h: dict, rules: dict, core: bool = False) -> tuple[bool, str]:
    """core：招聘要求反复点名的仓库，合并难一些也值得，门槛较低。"""
    least = rules["min_merge_rate_core" if core else "min_merge_rate"]
    if h["newcomer_prs"] < rules["min_newcomer_prs"]:
        return False, f"新人 PR 样本太少（{h['newcomer_prs']}）"
    if h["merge_rate"] < least:
        return False, f"新人合并率 {h['merge_rate']:.0%}，低于 {least:.0%}"
    if h["median_days"] is not None and h["median_days"] > rules["max_median_days"]:
        return False, f"合并太慢，中位 {h['median_days']} 天"
    return True, "通过"
