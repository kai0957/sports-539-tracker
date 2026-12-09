#!/usr/bin/env python3
"""Optional Gmail delivery script so Gemini Scheduled Actions (@Gmail) can read daily reports live.

Reads environment variables:
- GMAIL_USER: sender Gmail address (required to enable)
- GMAIL_APP_PASSWORD: 16-char Google App Password (required to enable)
- GMAIL_TO: recipient email (defaults to GMAIL_USER)

If secrets are not set, exits 0 cleanly without failing the workflow.
"""

from __future__ import annotations

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from render_report import DATA_DIR, TARGETS, build_html_page, build_markdown_summary
from targets.common import load_json_file, today_taipei_str


def main() -> int:
    user = os.environ.get("GMAIL_USER", "").strip()
    app_pw = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.environ.get("GMAIL_TO", "").strip() or user

    if not user or not app_pw:
        print("GMAIL_USER / GMAIL_APP_PASSWORD not configured; skipping email push.")
        return 0

    datasets = {name: load_json_file(DATA_DIR / f"{name}.json") for name in TARGETS}
    plain_body = build_markdown_summary(datasets)
    html_body = build_html_page(datasets)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[sports-539-tracker] 每日純數據基準與對獎報表 ({today_taipei_str()})"
    msg["From"] = user
    msg["To"] = recipient
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
        server.login(user, app_pw)
        server.sendmail(user, [recipient], msg.as_string())

    print(f"Sent daily report email to {recipient}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
