"""抓 issue，去掉事实上不能做的（已有人做、提问、RFC、太旧）。好不好由模型判断。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from .github import graphql, is_bot, quote
from .health import parse_time

STARTER = re.compile(r"good.?first|help.?wanted|contributions?.welcome|beginner|newcomer", re.I)
SKIP_LABEL = re.compile(r"question|usage|rfc|roadmap|stale|wontfix|duplicate|invalid|installation"
                        r"|discussion|ci.?failure|flaky|tracking|in.progress", re.I)
SKIP_TITLE = re.compile(r"\[(rfc|usage|question|roadmap|installation|tracker|tracking|umbrella|new model)[^\]]*\]"
                        r"|\broadmap\b|\bDISABLED\b|^\s*(how (to|do|can)|why )|tracking issue", re.I)
CLAIM = re.compile(
    r"\b(i'?d (like|love|be (happy|glad)) to|would (like|love|be (happy|glad)) to|i can|i'?ll|i will|let me"
    r"|(i'?m )?happy to|glad to|i want to|i plan to|can i|could i|may i|i'?m going to)\b"
    r"[^.\n?!]{0,50}\b(work|take|fix|submit|open|send|pick|contribute|implement|look (into|at)|pr|pull request|patch)\b"
    r"|^\s*[/#.]?(assign|take)\s*$|\bassign (this |it |me)|\b(i'?m|i am|already|currently) working on"
    r"|\b(opened|submitted|raised|created|sent) (a |the )?(pr|pull request|fix|patch|#\d+)"
    r"|\bcandidate (fix|patch)|\b(have|got) (a|the) ([\w-]+ )?(fix|patch|pr)\b|\b(fix|patch|pr) (is )?(ready|coming|incoming|on the way)\b"
    r"|我来|认领|我可以(修|提|做)|我想(修|做|提)|正在修", re.I | re.M)
WILLING = re.compile(r"^\s*[-*] \[x\].*\b(willing|submit|contribute)\b.*\b(pr|pull request|fix)?", re.I | re.M)

PR_FIELDS = """... on PullRequest { number state author { login } comments(last: 3) { nodes { body author { login __typename } } }
  closed: timelineItems(last: 1, itemTypes: [CLOSED_EVENT]) { nodes { ... on ClosedEvent { actor { login __typename } } } } }"""
FIELDS = """number title url createdAt updatedAt body author { login __typename } authorAssociation
  assignees(first: 1) { totalCount } labels(first: 15) { nodes { name } }
  comments(last: 15) { totalCount nodes { body createdAt authorAssociation author { login __typename } } }
  timelineItems(last: 20, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT]) { nodes {
    ... on CrossReferencedEvent { source { PR_FIELDS } }
    ... on ConnectedEvent { subject { PR_FIELDS } } } }""".replace("PR_FIELDS", PR_FIELDS)


def fetch(repo: str, only: list[str] | None = None, pages: int = 2) -> list[dict]:
    """only：只要带其中任一标签的（GitHub 端过滤，名称要完全一致）。"""
    owner, name = repo.split("/")
    out, cursor = [], "null"
    by_label = f"labels: [{', '.join(map(quote, only))}], " if only else ""
    for _ in range(pages):
        data = graphql(f"""{{ repository(owner: {quote(owner)}, name: {quote(name)}) {{
          issues(first: 50, after: {cursor}, {by_label}states: OPEN, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
            pageInfo {{ hasNextPage endCursor }} nodes {{ {FIELDS} }} }} }} }}""")["repository"]["issues"]
        out += data["nodes"]
        if not data["pageInfo"]["hasNextPage"]:
            break
        cursor = quote(data["pageInfo"]["endCursor"])
    for i in out:
        i["repo"] = repo
    return out


def labels(issue: dict) -> list[str]:
    return [x["name"] for x in issue["labels"]["nodes"]]


def linked_pr(issue: dict) -> int | None:
    for n in issue["timelineItems"]["nodes"]:
        pr = n.get("source") or n.get("subject") or {}
        if pr.get("state") in ("OPEN", "MERGED"):
            return pr["number"]
    return None


def dead_prs(issue: dict) -> list[dict]:
    """以前提过、没合并就关掉的 PR。by：author / maintainer / bot。"""
    out = {}
    for n in issue["timelineItems"]["nodes"]:
        pr = n.get("source") or n.get("subject") or {}
        if pr.get("state") != "CLOSED":
            continue
        actor = (pr["closed"]["nodes"] or [{}])[0].get("actor")
        by = "bot" if not actor or is_bot(actor) else \
            "author" if actor["login"] == (pr["author"] or {}).get("login") else "maintainer"
        said = [c["body"][:300] for c in pr["comments"]["nodes"] if not is_bot(c["author"])]
        out[pr["number"]] = {"number": pr["number"], "by": by, "said": said}
    return list(out.values())


def prose(text: str, quotes: bool = False) -> str:
    """去掉代码块、引用和 HTML 注释，避免把日志或模板当成人说的话。quotes：保留引用块。"""
    text = re.sub(r"```.*?(```|\Z)|<!--.*?-->", " ", text or "", flags=re.S)
    return re.sub(r"^\s*[-*] \[ \].*$" if quotes else r"^\s*(>|[-*] \[ \]).*$", " ", text, flags=re.M)


def reject_reason(issue: dict, rules: dict, now: datetime) -> str | None:
    names = labels(issue)
    age = now - parse_time(issue["createdAt"])
    starter = any(STARTER.search(x) for x in names)
    if issue["assignees"]["totalCount"]:
        return "已指派"
    if pr := linked_pr(issue):
        return f"已有 PR #{pr}"
    if no := next((p for p in dead_prs(issue) if p["by"] == "maintainer"), None):
        return f"维护者关过 PR #{no['number']}"
    if is_bot(issue["author"]):
        return "机器人开的"
    if any(SKIP_LABEL.search(x) for x in names) or SKIP_TITLE.search(issue["title"]):
        return "提问 / RFC / 跟踪类"
    if age > timedelta(days=rules["starter_max_age_days"] if starter else rules["max_age_days"]):
        return "太旧"
    if issue["comments"]["totalCount"] > rules["max_comments"]:
        return "讨论太长"
    fresh_claim = now - timedelta(days=rules["claim_expires_days"])
    body = issue["body"] or ""
    if parse_time(issue["createdAt"]) > fresh_claim and (WILLING.search(body) or CLAIM.search(prose(body, quotes=True))):
        return "作者自己要修"
    for c in issue["comments"]["nodes"]:
        if not is_bot(c["author"]) and parse_time(c["createdAt"]) > fresh_claim \
                and CLAIM.search(prose(c["body"])):
            return "有人认领"
    return None
