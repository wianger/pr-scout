"""把结果渲染成邮件。只用表格布局和内联样式，兼容 QQ 邮箱、Gmail、Apple Mail；支持深色模式。"""
from __future__ import annotations

import re
from datetime import date
from html import escape as h

BG, CARD, LINE = "#f4f4f5", "#ffffff", "#e4e4e7"
INK, BODY, MUTED = "#09090b", "#3f3f46", "#71717a"
ACCENT, ACCENT_SOFT, ACCENT_INK = "#0f766e", "#ecfdf5", "#115e59"
WARN_SOFT, WARN_INK = "#fffbeb", "#92400e"
FONT = ("-apple-system,BlinkMacSystemFont,'Segoe UI','Helvetica Neue','PingFang SC','Hiragino Sans GB',"
        "'Microsoft YaHei','Noto Sans CJK SC',sans-serif")
MONO = "ui-monospace,'SF Mono',Menlo,Consolas,monospace"
WEEK = "一二三四五六日"

CSS = """
  a { text-decoration:none }
  @media (max-width:480px) { .wrap { padding:20px 10px !important } .card { padding:16px !important } }
  @media (prefers-color-scheme: dark) {
    .bg { background:#09090b !important } .card { background:#18181b !important; border-color:#2e2e33 !important }
    .line { border-color:#2e2e33 !important }
    .track { background:#2e2e33 !important } .bar { background:#2dd4bf !important }
    .ink { color:#fafafa !important } .body { color:#d4d4d8 !important } .muted { color:#a1a1aa !important }
    .tint { background:#042f2e !important } .tint-ink { color:#99f6e4 !important }
    .warn { background:#2a1d05 !important } .warn-ink { color:#fcd34d !important }
    .btn { background:#2dd4bf !important; color:#042f2e !important }
  }"""


def pct(health: dict) -> str:
    days = f"，中位 {health['median_days']} 天合并" if health["median_days"] is not None else ""
    return f"新人合并率 {health['merge_rate']:.0%}（{health['merged']}/{health['newcomer_prs']}）{days}"


def recent(i: dict) -> str:
    a = i.get("attention")
    return f"近三周外部 PR {a['answered']}/{a['recent']} 有人回应" if a and a["recent"] else ""


def nearby(i: dict) -> str:
    return "、".join(f"#{n}" for n in i["overlap_prs"])


def div(content: str, style: str, cls: str = "") -> str:
    return f'<div class="{cls}" style="{style}">{content}</div>'


def table(rows: str, style: str = "") -> str:
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            f'style="border-collapse:collapse;{style}">{rows}</table>')


def code(text: str) -> str:
    """标题里的 `x` 显示成等宽字体。"""
    return re.sub(r"`([^`]+)`", rf'<span style="font-family:{MONO};font-size:.92em">\1</span>', h(text))


def label(text: str) -> str:
    return div(h(text), f"font-size:12px;font-weight:600;color:{MUTED};margin:0 0 3px", "muted")


def pill(score: float) -> str:
    return (f'<span class="tint tint-ink" style="display:inline-block;padding:3px 10px;border-radius:999px;'
            f'background:{ACCENT_SOFT};color:{ACCENT_INK};font:600 13px/1.4 {MONO}">{score:g}</span>')


def section(title: str, note: str = "") -> str:
    extra = f'<span class="muted" style="font-weight:400;color:{MUTED}"> · {h(note)}</span>' if note else ""
    return div(h(title) + extra, f"font-size:14px;font-weight:700;color:{INK};margin:30px 0 10px", "ink")


def bars(i: dict) -> str:
    cells = ""
    for name, key in (("简历分量", "resume"), ("契合度", "fit"), ("把握", "feasible")):
        cells += (f'<tr><td class="body" width="64" style="padding:4px 0;font-size:13px;color:{BODY};white-space:nowrap">{name}</td>'
                  f'<td style="padding:4px 10px"><div class="track" style="height:6px;border-radius:3px;background:{LINE}">'
                  f'<div class="bar" style="width:{i[key] * 10:.0f}%;height:6px;border-radius:3px;background:{ACCENT}"></div></div></td>'
                  f'<td class="ink" width="28" align="right" style="padding:4px 0;font:600 13px/1.4 {MONO};color:{INK}">{i[key]:g}</td></tr>')
    return table(cells, "margin:16px 0 0")


def issue_card(n: int, i: dict) -> str:
    number = i["url"].rstrip("/").rsplit("/", 1)[-1]
    out = [table(f'<tr><td class="muted" style="font-size:13px;color:{MUTED}">{h(i["repo"])} '
                 f'<span style="font-family:{MONO}">#{h(number)}</span></td>'
                 f'<td align="right" style="white-space:nowrap">{pill(i["score"])}</td></tr>'),
           div(f'<a class="ink" href="{h(i["url"])}" style="color:{INK}">{code(i["title"])}</a>',
               "font-size:18px;font-weight:700;line-height:1.45;margin:8px 0 0;word-break:break-word")]
    if i["tried"]:
        out.append(div(f"⚠️ 之前的 PR {h(i['tried'])} 没合并就关了，动手前先看原因",
                       f"margin:12px 0 0;padding:9px 12px;border-radius:8px;background:{WARN_SOFT};color:{WARN_INK};font-size:13px",
                       "warn warn-ink"))
    if i["overlap_prs"]:
        out.append(div(f"相关 PR {h(nearby(i))} 改的是相近的代码，动手前先看",
                       f"margin:12px 0 0;padding:9px 12px;border-radius:8px;background:{WARN_SOFT};color:{WARN_INK};font-size:13px",
                       "warn warn-ink"))
    out.append(div(h(i["why"]), f"margin:12px 0 0;font-size:15px;line-height:1.7;color:{BODY}", "body"))
    steps = [("第一步", i["first_step"]), ("风险", i["risk"])]
    out += [div(label(k) + div(h(v), f"font-size:14px;line-height:1.65;color:{BODY}", "body"), "margin:14px 0 0")
            for k, v in steps if v]
    if i["effort"]:
        out.append(div(f'<span class="muted" style="font-size:12px;font-weight:600;color:{MUTED}">工作量</span>&nbsp; {h(i["effort"])}',
                       f"margin:14px 0 0;font-size:14px;line-height:1.65;color:{BODY}", "body"))
    if i["resume_line"]:
        out.append(div(div("合并后简历可以写", f"font-size:12px;font-weight:600;color:{ACCENT_INK};margin:0 0 3px", "tint-ink")
                       + div(h(i["resume_line"]), f"font-size:14px;line-height:1.65;color:{INK}", "ink"),
                       f"margin:16px 0 0;padding:12px 14px;border-radius:10px;background:{ACCENT_SOFT}", "tint"))
    out.append(bars(i))
    foot = [x for x in (pct(i["health"]), recent(i), i["jobs"]) if x] + ([f"AI 政策：{i['policy']}"] if i["policy"] else [])
    out.append(div("<br>".join(map(h, foot)),
                   f"margin:14px 0 0;padding:12px 0 0;border-top:1px solid {LINE};font-size:12px;line-height:1.8;color:{MUTED}",
                   "muted line"))
    out.append(div(f'<a class="btn" href="{h(i["url"])}" style="display:inline-block;padding:9px 16px;border-radius:8px;'
                   f'background:{ACCENT};color:#ffffff;font-size:14px;font-weight:600">打开 issue</a>', "margin:14px 0 0"))
    return f'<a name="i{n}" id="i{n}"></a>' + card("".join(out))


def card(content: str) -> str:
    return div(content, f"margin:0 0 14px;padding:20px;border:1px solid {LINE};border-radius:14px;background:{CARD}", "card")


def overview(items: list[dict]) -> str:
    rows = ""
    for n, i in enumerate(items, 1):
        edge = "" if n == len(items) else f"border-bottom:1px solid {LINE};"
        rows += (f'<tr><td class="line" valign="top" width="52" style="padding:10px 0;{edge}">{pill(i["score"])}</td>'
                 f'<td class="line" style="padding:10px 0;{edge}"><a class="ink" href="#i{n}" style="color:{INK};font-size:14px;'
                 f'line-height:1.5;word-break:break-word">{code(i["title"])}</a>'
                 f'{div(h(i["repo"]), f"font-size:12px;color:{MUTED};margin:2px 0 0", "muted")}</td></tr>')
    return card(table(rows, "margin:-8px 0"))


def mine_cards(mine: list[dict]) -> str:
    out = ""
    for m in mine:
        out += div(div(h(m["todo"]), f"font-size:15px;font-weight:700;line-height:1.5;color:{WARN_INK}", "warn-ink")
                   + div(f'<a class="body" href="{h(m["url"])}" style="color:{BODY}">{h(m["title"])}</a>',
                         "font-size:14px;line-height:1.5;margin:4px 0 0")
                   + div(f"{h(m['repo'])} #{m['number']}", f"font-size:12px;color:{MUTED};margin:2px 0 0", "muted"),
                   f"margin:0 0 10px;padding:14px 16px;border-radius:12px;background:{WARN_SOFT}", "warn")
    return out


def funnel(s: dict) -> str:
    """这次筛了多少、复核没过的原因。"""
    why = "，".join(f"{k} {n} 个" for k, n in s["reasons"].items())
    return (f"{s['candidates']} 个候选，新评 {s['judged']} 个，{s['reviewed']} 个进入复核" + (f"；没过的：{why}" if why else "") + "。")


def split(i: dict) -> str:
    return f"简历 {i['resume']:g} · 契合 {i['fit']:g} · 把握 {i['feasible']:g}"


def near_cards(near: list[dict]) -> str:
    out = ""
    for i in near:
        number = i["url"].rstrip("/").rsplit("/", 1)[-1]
        out += card(table(f'<tr><td class="muted" style="font-size:12px;color:{MUTED}">{h(i["repo"])} #{h(number)}</td>'
                          f'<td align="right" style="white-space:nowrap">{pill(i["score"])}</td></tr>')
                    + div(f'<a class="ink" href="{h(i["url"])}" style="color:{INK}">{code(i["title"])}</a>',
                          "font-size:15px;font-weight:700;line-height:1.5;margin:6px 0 0;word-break:break-word")
                    + div(h(i["why"]), f"margin:8px 0 0;font-size:14px;line-height:1.65;color:{BODY}", "body")
                    + (div(label("差在哪") + div(h(i["risk"]), f"font-size:14px;line-height:1.65;color:{BODY}", "body"), "margin:12px 0 0")
                       if i["risk"] else "")
                    + (div(f"相关 PR {h(nearby(i))}，动手前先看", f"margin:10px 0 0;font-size:13px;color:{WARN_INK}", "warn-ink")
                       if i["overlap_prs"] else "")
                    + (div(f"之前的 PR {h(i['tried'])} 没合并就关了", f"margin:10px 0 0;font-size:13px;color:{WARN_INK}", "warn-ink")
                       if i["tried"] else "")
                    + div(h(split(i)) + (f"<br>AI 政策：{h(i['policy'])}" if i["policy"] else ""),
                          f"margin:12px 0 0;font-size:12px;line-height:1.7;color:{MUTED}", "muted"))
    return out


def before_card(before: list[dict]) -> str:
    rows = ""
    for n, b in enumerate(before, 1):
        edge = "" if n == len(before) else f"border-bottom:1px solid {LINE};"
        color, cls = (INK, "ink") if b["free"] else (MUTED, "muted")
        state, state_cls = (ACCENT_INK, "tint-ink") if b["free"] else (MUTED, "muted")
        rows += (f'<tr><td class="line" style="padding:9px 0;{edge}"><a class="{cls}" href="{h(b["url"])}" style="color:{color};font-size:13px;'
                 f'line-height:1.5;word-break:break-word">{code(b["title"])}</a>'
                 f'{div(h(b["repo"]) + f" #{b["number"]}", f"font-size:12px;color:{MUTED};margin:2px 0 0", "muted")}</td>'
                 f'<td class="line {state_cls}" align="right" valign="top" width="96" style="padding:9px 0 9px 10px;{edge}font-size:12px;'
                 f'font-weight:600;line-height:1.6;color:{state}">{h(b["status"])}</td></tr>')
    return card(table(rows, "margin:-8px 0"))


def health_card(repos: list[dict]) -> str:
    rows = ""
    for n, r in enumerate(repos, 1):
        x = r["health"]
        edge = "" if n == len(repos) else f"border-bottom:1px solid {LINE};"
        color, cls = (INK, "ink") if r["ok"] else (MUTED, "muted")
        speed = f"{x['median_days']:g} 天" if x["median_days"] is not None else "—"
        paused = "" if r["ok"] else div(h("暂停：" + r["why"]), f"font-size:12px;color:{MUTED}", "muted")
        cell = f"padding:7px 0;{edge}font-size:13px;color:{color}"
        rows += (f'<tr><td class="line {cls}" style="{cell}">{h(r["name"])}{paused}</td>'
                 f'<td class="line {cls}" align="right" style="{cell};font-family:{MONO};font-weight:600">{x["merge_rate"]:.0%}</td>'
                 f'<td class="line {cls}" align="right" width="70" style="{cell};font-family:{MONO}">{speed}</td></tr>')
    top = "".join(f'<td class="muted" {a} style="padding:0 0 4px;font-size:12px;white-space:nowrap;color:{MUTED}">{t}</td>'
                  for t, a in (("仓库", ""), ("新人合并率", 'align="right"'), ("合并用时", 'align="right"')))
    return card(table(f"<tr>{top}</tr>{rows}"))


def render_html(items: list[dict], mine: list[dict], repos: list[dict] | None, warnings: list[str], today: date,
                before: list[dict] = (), near: list[dict] = (), stats: dict | None = None) -> str:
    title = f"今天 {len(items)} 个 issue 值得做" if items else "今天没有过线的 issue"
    body = [table(f'<tr><td class="ink" style="font-size:14px;font-weight:700;color:{INK}">'
                  f'<span class="bar" style="display:inline-block;width:8px;height:8px;border-radius:2px;background:{ACCENT};margin-right:8px"></span>PR Scout</td>'
                  f'<td class="muted" align="right" style="font-size:12px;color:{MUTED}">{today:%Y-%m-%d} 周{WEEK[today.weekday()]}</td></tr>'),
            div(title, f"font-size:26px;font-weight:800;line-height:1.3;color:{INK};margin:16px 0 {8 if stats else 18}px", "ink")]
    if stats:
        body.append(div(h(funnel(stats)), f"font-size:13px;line-height:1.7;color:{MUTED};margin:0 0 18px", "muted"))
    if mine:
        body += [section("你的 PR 需要处理", f"{len(mine)} 个"), mine_cards(mine)]
    if items:
        body += [section("今日速览")] if mine else []
        body.append(overview(items))
        body.append(section("详情"))
        body += [issue_card(n, i) for n, i in enumerate(items, 1)]
        body.append(div("动手前先在 issue 下留言说明思路，等维护者回应再写大改动。",
                        f"font-size:13px;line-height:1.7;color:{MUTED};margin:4px 2px 0", "muted"))
    if near:
        body += [section("差一点的", "没有硬伤，只是分数不够，你来决定"), near_cards(near)]
    if before:
        body += [section("之前推荐的现状", f"{sum(b['free'] for b in before)} 个还没人做"), before_card(before)]
    if repos:
        body += [section("仓库健康度", "每周重测"), health_card(repos)]
    if warnings:
        body += [section("这次没查到的"),
                 div("<br>".join(map(h, warnings)), f"font-size:12px;line-height:1.7;color:{MUTED};word-break:break-word", "muted")]
    return (f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="light dark"><style>{CSS}</style></head>'
            f'<body class="bg" style="margin:0;padding:0;background:{BG}">'
            + table(f'<tr><td class="bg wrap" align="center" style="padding:28px 16px;background:{BG}">'
                    f'<div style="max-width:640px;margin:0 auto;text-align:left;font-family:{FONT}">{"".join(body)}</div></td></tr>')
            + "</body></html>")


def render_text(items: list[dict], mine: list[dict], repos: list[dict] | None, warnings: list[str],
                before: list[dict] = (), near: list[dict] = (), stats: dict | None = None) -> str:
    out = [] if items else ["今天没有过线的 issue"]
    if stats:
        out.append(funnel(stats) + "\n")
    if mine:
        out.append("## 你的 PR 需要处理")
        out += [f"- {m['repo']} #{m['number']} {m['title']}\n  {m['todo']}\n  {m['url']}" for m in mine]
    if items:
        out.append("\n## 今天值得做的 issue")
    for i in items:
        rows = [("为什么", i["why"]), ("第一步", i["first_step"]), ("工作量", i["effort"]), ("风险", i["risk"]),
                ("之前没合并的 PR", i["tried"]), ("相近的 PR", nearby(i)), ("近期审核", recent(i)), ("简历可写", i["resume_line"]), ("招聘", i["jobs"]), ("AI 政策", i["policy"]),
                ("分项", split(i))]
        out.append(f"- [{i['score']:g}] {i['repo']} {i['title']}\n  {i['url']}\n  {pct(i['health'])}\n"
                   + "\n".join(f"  {k}：{v}" for k, v in rows if v))
    if near:
        out.append("\n## 差一点的（没有硬伤，只是分数不够）")
    for i in near:
        rows = [("为什么", i["why"]), ("差在哪", i["risk"]), ("相近的 PR", nearby(i)), ("之前没合并的 PR", i["tried"]),
                ("AI 政策", i["policy"]), ("分项", split(i))]
        out.append(f"- [{i['score']:g}] {i['repo']} {i['title']}\n  {i['url']}\n" + "\n".join(f"  {k}：{v}" for k, v in rows if v))
    if before:
        out.append("\n## 之前推荐的现状")
        out += [f"- {b['status']}：{b['repo']} #{b['number']} {b['title']}\n  {b['url']}" for b in before]
    if repos:
        out.append("\n## 仓库健康度（每周）")
        out += [f"- {r['name']}：{pct(r['health'])} · {'监控中' if r['ok'] else '暂停：' + r['why']}" for r in repos]
    if warnings:
        out += ["\n## 这次没查到的"] + [f"- {w}" for w in warnings]
    return "\n".join(out).strip() + "\n"


def render(items: list[dict], mine: list[dict], repos: list[dict] | None, warnings: list[str], today: date,
           before: list[dict] = (), near: list[dict] = (), stats: dict | None = None) -> tuple[str, str]:
    """返回（HTML，纯文本）。repos 只在每周重测后给出；before 是之前推荐的 issue 的现状；near 是差一点过线的。"""
    return (render_html(items, mine, repos, warnings, today, before, near, stats),
            render_text(items, mine, repos, warnings, before, near, stats))
