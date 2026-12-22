"""盯住自己提到外部仓库的 PR，避免因冲突或没人回应而被当作积压关掉。"""
from __future__ import annotations

from datetime import datetime, timedelta

from .github import graphql, is_bot, quote
from .health import parse_time


def fetch(user: str, exclude: list[str], now: datetime) -> list[dict]:
    skip = " ".join(f"-user:{x}" for x in [user, *exclude])
    week = (now - timedelta(days=7)).date().isoformat()
    fields = """nodes { ... on PullRequest { number title url state createdAt mergeable reviewDecision
      repository { nameWithOwner } comments(last: 10) { nodes { createdAt author { login __typename } } }
      reviews(last: 10) { nodes { createdAt: submittedAt author { login __typename } } }
      commits(last: 1) { nodes { commit { committedDate } } } } }"""
    q1 = quote(f"author:{user} is:pr is:open {skip}")
    q2 = quote(f"author:{user} is:pr is:closed is:unmerged closed:>={week} {skip}")
    data = graphql(f"""{{ open: search(type: ISSUE, first: 50, query: {q1}) {{ {fields} }}
      closed: search(type: ISSUE, first: 20, query: {q2}) {{ {fields} }} }}""")
    return data["open"]["nodes"] + data["closed"]["nodes"]


def action(pr: dict, user: str, idle_days: int, now: datetime) -> tuple[str, str] | None:
    """返回（类型，要做什么）；不需要处理时返回 None。"""
    if pr["state"] == "CLOSED":
        return "closed", "刚被关闭且没有合并：看一下原因，仍想合就 rebase 后请求重开"
    if pr["mergeable"] == "CONFLICTING":
        return "conflict", "和主分支有冲突：尽快 rebase"
    mine = [parse_time(pr["createdAt"])]
    mine += [parse_time(c["commit"]["committedDate"]) for c in pr["commits"]["nodes"]]
    theirs = []
    for e in pr["comments"]["nodes"] + pr["reviews"]["nodes"]:
        if e["createdAt"] and e["author"] and not is_bot(e["author"]):
            (mine if e["author"]["login"] == user else theirs).append(parse_time(e["createdAt"]))
    if theirs and max(theirs) > max(mine):
        return "reply", "有人回复了，轮到你处理"
    idle = (now - max(mine)).days
    if idle >= idle_days:
        return "ping", f"已经 {idle} 天没动静：确认 CI 通过后，礼貌地 @ 一次审核过相关文件的维护者"
    return None
