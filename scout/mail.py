"""渲染并发送邮件。"""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from html import escape as h

MUTED = "color:#5c636a;font-size:13px"


def pct(health: dict) -> str:
    days = f"，中位 {health['median_days']} 天合并" if health["median_days"] is not None else ""
    return f"新人合并率 {health['merge_rate']:.0%}（{health['merged']}/{health['newcomer_prs']}）{days}"


def render(items: list[dict], mine: list[dict], repos: list[dict] | None, warnings: list[str]) -> tuple[str, str]:
    """返回（HTML，纯文本）。repos 只在每周重测后给出。"""
    html, text = [], []

    def head(s: str) -> None:
        html.append(f'<h2 style="font-size:17px;margin:24px 0 8px">{h(s)}</h2>')
        text.append(f"\n## {s}")

    if mine:
        head("你的 PR 需要处理")
        for m in mine:
            html.append(f'<p style="margin:8px 0"><a href="{h(m["url"])}">{h(m["repo"])} #{m["number"]}</a> '
                        f'{h(m["title"])}<br><b>{h(m["todo"])}</b></p>')
            text.append(f"- {m['repo']} #{m['number']} {m['title']}\n  {m['todo']}\n  {m['url']}")
    if items:
        head("今天值得看的 issue")
        for i in items:
            rows = [("为什么", i["why"]), ("简历可写", i["resume_line"]), ("第一步", i["first_step"]),
                    ("工作量", i["effort"]), ("风险", i["risk"]),
                    ("提过的 PR", i["tried"] and i["tried"] + " 没合并就关了，动手前先看原因"), ("招聘", i["jobs"]), ("AI 政策", i["policy"]),
                    ("分项", f"简历 {i['resume']:g} · 契合 {i['fit']:g} · 把握 {i['feasible']:g}")]
            rows = [(k, v) for k, v in rows if v]
            html.append(
                f'<div style="border:1px solid #d9dde1;border-radius:8px;padding:12px;margin:10px 0">'
                f'<div style="{MUTED}">{h(i["repo"])} · {i["score"]:g} 分 · {h(pct(i["health"]))}</div>'
                f'<div style="font-size:16px;margin:4px 0"><a href="{h(i["url"])}">{h(i["title"])}</a></div>'
                + "".join(f'<div><b>{k}：</b>{h(v)}</div>' for k, v in rows) + "</div>")
            text.append(f"- [{i['score']:g}] {i['repo']} {i['title']}\n  {i['url']}\n  {pct(i['health'])}\n"
                        + "\n".join(f"  {k}：{v}" for k, v in rows))
        html.append(f'<p style="{MUTED}">动手前先在 issue 下留言说明思路，等维护者回应再写大改动。</p>')
    if repos:
        head("仓库健康度（每周）")
        for r in repos:
            mark = "监控中" if r["ok"] else f"暂停：{r['why']}"
            html.append(f'<div>{h(r["name"])}：{h(pct(r["health"]))} · {h(mark)}</div>')
            text.append(f"- {r['name']}：{pct(r['health'])} · {mark}")
    if warnings:
        head("这次没查到的")
        for w in warnings:
            html.append(f"<div>{h(w)}</div>")
            text.append(f"- {w}")
    page = ('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="font:15px/1.6 sans-serif;'
            'max-width:680px;margin:auto;padding:12px;color:#212529">' + "\n".join(html) + "</body></html>")
    return page, "\n".join(text).strip() + "\n"


def send(conf: dict, subject: str, html: str, text: str) -> None:
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    if not (user and password):
        raise RuntimeError("缺少 SMTP_USER / SMTP_PASSWORD")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, f"PR Scout <{user}>", user
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    with smtplib.SMTP_SSL(conf["host"], conf["port"], timeout=30) as s:
        s.login(user, password)
        s.send_message(msg)
