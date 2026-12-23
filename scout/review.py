"""给初评过线的 issue 收集复核材料：正文提到的 PR、同一处代码的其他 PR、提交者的其他 issue。"""
from __future__ import annotations

import re

from .github import graphql, is_bot, quote
from .issues import linked_pr, prose

MAX_MENTIONS = 10
PR = """number title state createdAt body author { login __typename } files(first: 15) { nodes { path } }
  comments(last: 4) { nodes { body authorAssociation author { login __typename } } }
  reviews(last: 3) { nodes { state body authorAssociation author { login __typename } } }"""


def mentions(issue: dict) -> list[int]:
    """正文和真人评论里提到的本仓库编号。代码块里的 #0、#1 多半是调用栈，不算。"""
    repo = re.escape(issue["repo"])
    texts = [issue["body"] or ""] + [c["body"] or "" for c in issue["comments"]["nodes"] if not is_bot(c["author"])]
    found = re.findall(rf"(?:github\.com/{repo}/(?:pull|issues)/|\b{repo}#|(?<![\w/&#])#)(\d{{2,7}})\b",
                       "\n".join(prose(t, quotes=True) for t in texts), re.I)
    return [n for n in dict.fromkeys(map(int, found)) if n != issue["number"]][:MAX_MENTIONS]


def brief(pr: dict, how: str) -> dict:
    said = [f"[{c['authorAssociation']}] {c['body'][:400]}" for c in pr["comments"]["nodes"] + pr["reviews"]["nodes"]
            if c["body"] and not is_bot(c["author"])]
    return {"number": pr["number"], "来源": how, "state": pr["state"], "title": pr["title"], "created": pr["createdAt"][:10],
            "author": (pr["author"] or {}).get("login"), "files": [f["path"] for f in (pr["files"] or {"nodes": []})["nodes"]],
            "body": prose(pr["body"])[:900].strip(), "讨论": said}


def related(issue: dict, keywords: list[str]) -> list[dict]:
    """正文提到的 PR，加上按函数名 / 文件名搜到的近期 PR（不论状态：合并了的可能已经修好）。"""
    owner, name = issue["repo"].split("/")
    out: dict[int, dict] = {}
    if nums := mentions(issue):
        q = " ".join(f"m{n}: issueOrPullRequest(number: {n}) {{ ... on PullRequest {{ {PR} }} }}" for n in nums)
        repo = graphql(f"{{ repository(owner: {quote(owner)}, name: {quote(name)}) {{ {q} }} }}", allow_missing=True)["repository"]
        out.update({p["number"]: brief(p, "正文或评论提到") for p in repo.values() if p})  # 提到的是 issue 时为空
    terms = [k for k in (re.sub(r'["\\\s]+', " ", k).strip() for k in keywords) if len(k) >= 5][:3]
    if terms:
        since = issue["createdAt"][:10]
        q = " ".join(f"k{i}: search(type: ISSUE, first: 5, query: "
                     + quote(f'repo:{issue["repo"]} is:pr "{t}" updated:>={since} sort:updated-desc')
                     + f") {{ nodes {{ ... on PullRequest {{ {PR} }} }} }}" for i, t in enumerate(terms))
        found = graphql("{" + q + "}")
        for i, t in enumerate(terms):
            for p in filter(None, found[f"k{i}"]["nodes"]):
                out.setdefault(p["number"], brief(p, f"搜索 {t}"))
    return list(out.values())


def siblings(issue: dict, pool: list[dict]) -> dict:
    """同一个人在这批 issue 里提了多少，其中多少已经有 PR：看这类 issue 抢得多快。"""
    me = (issue["author"] or {}).get("login")
    same = [i for i in pool if i["number"] != issue["number"] and me and (i["author"] or {}).get("login") == me]
    return {"同一提交者的其他开放 issue": len(same), "其中已有 PR": sum(linked_pr(i) is not None for i in same)}
