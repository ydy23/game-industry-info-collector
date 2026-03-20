import os
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
COLLECT_DIR = BASE_DIR / "信息收集文档"


def get_latest_md() -> Path | None:
    if not COLLECT_DIR.exists():
        return None
    files = sorted(COLLECT_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def main() -> int:
    sender = os.getenv("GAME_INFO_EMAIL_SENDER", "").strip()
    password = os.getenv("GAME_INFO_EMAIL_PASSWORD", "").strip()
    receiver = os.getenv("GAME_INFO_EMAIL_RECEIVER", "").strip()
    if not sender or not password or not receiver:
        print("Missing env: GAME_INFO_EMAIL_SENDER / GAME_INFO_EMAIL_PASSWORD / GAME_INFO_EMAIL_RECEIVER")
        return 1

    latest_md = get_latest_md()
    if latest_md is None or not latest_md.exists():
        print("No markdown file found in 信息收集文档")
        return 1

    body = latest_md.read_text(encoding="utf-8", errors="ignore")
    subject = f"游戏行业信息收集_{datetime.now():%Y%m%d}"

    message = MIMEMultipart()
    message["From"] = sender
    message["To"] = receiver
    message["Subject"] = subject
    message.attach(MIMEText(body, "plain", "utf-8"))

    server = smtplib.SMTP("smtp.qq.com", 587, timeout=30)
    server.starttls()
    server.login(sender, password)
    server.sendmail(sender, receiver, message.as_string())
    server.quit()
    print("Email sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

