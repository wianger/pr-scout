"""发送邮件。"""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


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
