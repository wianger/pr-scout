"""GitHub GraphQL 客户端：只读，只用标准库。"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from functools import lru_cache

API = "https://api.github.com/graphql"
_token_lock = threading.Lock()


class GitHubError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _load_token() -> str:
    if t := os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"):
        return t
    try:
        return subprocess.run(["gh", "auth", "token"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        raise GitHubError("没有 GitHub token：设置 GITHUB_TOKEN 或先 gh auth login") from e


def token() -> str:
    with _token_lock:  # 多个线程同时启动时，只取一次
        return _load_token()


def graphql(query: str, attempts: int = 4, allow_missing: bool = False) -> dict:
    """返回 data。部分字段出错时也抛异常：宁可报错，也不拿残缺数据当结论。

    allow_missing：查的编号可能不存在，这时对应字段为 null，不算错。
    """
    body = json.dumps({"query": query}).encode()
    last = ""
    wait = 0.0
    for i in range(attempts):
        if i:
            time.sleep(wait)
        wait = 4.0 * 2 ** i
        req = urllib.request.Request(API, body, {
            "Authorization": f"Bearer {token()}", "Content-Type": "application/json",
            "User-Agent": "pr-scout"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.load(r)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read()[:500].decode(errors='replace')}"
            if e.code in (403, 429):  # 短时间查询太多：按 GitHub 给的时间等，没给就等一分钟
                after = e.headers.get("Retry-After") or ""
                wait = min(120.0, float(after)) if after.isdigit() else 60.0
            if e.code in (400, 401, 404):
                break
            continue
        except (OSError, ValueError, http.client.HTTPException) as e:  # 含读到一半断开
            last = f"{type(e).__name__}: {e}"
            continue
        missing = [x.get("type") == "NOT_FOUND" for x in out.get("errors") or []]
        if all(missing) and (allow_missing or not missing):
            return out["data"]
        last = "; ".join(x.get("message", "?") for x in out["errors"][:3])
        if any(x.get("type") == "NOT_FOUND" for x in out["errors"]):
            break
    raise GitHubError(last)


def quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def is_bot(author: dict | None) -> bool:
    if not author:
        return False
    login = author.get("login", "").lower()
    return author.get("__typename") == "Bot" or login.endswith(("bot", "[bot]")) \
        or login in {"claassistant", "copilot", "codecov-commenter"}
