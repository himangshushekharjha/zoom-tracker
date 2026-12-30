"""Send the report through Gmail SMTP using an app password.

Gmail app passwords need 2-Step Verification on the account. Credentials come
only from the ZT_GMAIL_USER and ZT_GMAIL_APP_PASSWORD environment variables.
"""
from __future__ import annotations

import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Iterable, Mapping

from .config import EmailConfig

USER_ENV = "ZT_GMAIL_USER"
PASSWORD_ENV = "ZT_GMAIL_APP_PASSWORD"
# Fixed types: Windows' registry can map .csv to application/vnd.ms-excel.
_TYPES = {".csv": ("text", "csv"), ".html": ("text", "html"), ".txt": ("text", "plain"),
          ".xlsx": ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")}


class EmailError(RuntimeError):
    pass


def build_message(sender: str, cfg: EmailConfig, subject: str, html_body: str,
                  attachments: Iterable[Path | str]) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(cfg.to)
    msg["Subject"] = f"{cfg.subject_prefix} {subject}".strip()
    msg.set_content("This report is best viewed as HTML. The full data is in the attached CSV.")
    msg.add_alternative(html_body, subtype="html")
    for path in map(Path, attachments):
        maintype, subtype = _TYPES.get(path.suffix.lower(), ("application", "octet-stream"))
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
    return msg


def send_report(cfg: EmailConfig, subject: str, html_body: str, attachments: Iterable[Path | str] = (),
                env: Mapping[str, str] = os.environ, smtp_factory=smtplib.SMTP_SSL, sleep=time.sleep,
                attempts: int = 3, backoff_s: float = 30.0) -> None:
    user, password = env.get(USER_ENV), env.get(PASSWORD_ENV)
    if not user or not password:
        raise EmailError(f"set the {USER_ENV} and {PASSWORD_ENV} environment variables")
    msg = build_message(user, cfg, subject, html_body, list(attachments))
    context = ssl.create_default_context()  # without one the server's certificate is not checked
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with smtp_factory(cfg.host, cfg.port, timeout=60, context=context) as smtp:
                smtp.login(user, password)
                smtp.send_message(msg)
            return
        except smtplib.SMTPAuthenticationError as e:
            raise EmailError(f"Gmail rejected the login (check the app password): {e}") from e
        except (smtplib.SMTPException, OSError) as e:
            last = e
            if attempt < attempts:
                sleep(backoff_s * attempt)
    raise EmailError(f"sending failed after {attempts} attempts: {last}")
