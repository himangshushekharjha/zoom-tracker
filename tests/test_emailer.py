import smtplib
import ssl

import pytest

from zt.config import EmailConfig
from zt.emailer import PASSWORD_ENV, USER_ENV, EmailError, send_report

ENV = {USER_ENV: "me@gmail.com", PASSWORD_ENV: "app-pass"}
CFG = EmailConfig(to=("a@x.com", "b@x.com"))


class FakeSMTP:
    def __init__(self, failures=0, auth_error=False):
        self.failures, self.auth_error = failures, auth_error
        self.calls, self.sent, self.login_args = [], [], None

    def __call__(self, host, port, timeout, context=None):
        self.calls.append((host, port))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        if self.auth_error:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        if self.failures:
            self.failures -= 1
            raise smtplib.SMTPServerDisconnected("dropped")
        self.login_args = (user, password)

    def send_message(self, msg):
        self.sent.append(msg)


def test_sends_html_with_csv_attachment(tmp_path):
    csv_path = tmp_path / "report.csv"
    csv_path.write_text("id,name\n5,Asha\n", encoding="utf-8")
    smtp = FakeSMTP()
    send_report(CFG, "2026-11-04", "<p>hi</p>", [csv_path], env=ENV, smtp_factory=smtp, sleep=lambda s: None)
    msg = smtp.sent[0]
    assert smtp.calls == [("smtp.gmail.com", 465)] and smtp.login_args == ("me@gmail.com", "app-pass")
    assert msg["To"] == "a@x.com, b@x.com" and msg["Subject"] == "[Seminar tracker] 2026-11-04"
    assert msg.get_body(preferencelist=("html",)).get_content().strip() == "<p>hi</p>"
    attachments = list(msg.iter_attachments())
    assert attachments[0].get_filename() == "report.csv"
    assert attachments[0].get_content_type() == "text/csv"


def test_missing_credentials():
    with pytest.raises(EmailError, match=USER_ENV):
        send_report(CFG, "s", "<p/>", env={}, smtp_factory=FakeSMTP())


def test_retries_transient_failures():
    smtp, waits = FakeSMTP(failures=2), []
    send_report(CFG, "s", "<p/>", env=ENV, smtp_factory=smtp, sleep=waits.append)
    assert len(smtp.sent) == 1 and waits == [30.0, 60.0]


def test_gives_up_after_attempts():
    smtp, waits = FakeSMTP(failures=5), []
    with pytest.raises(EmailError, match="3 attempts"):
        send_report(CFG, "s", "<p/>", env=ENV, smtp_factory=smtp, sleep=waits.append)
    assert len(waits) == 2


def test_auth_error_is_not_retried():
    smtp = FakeSMTP(auth_error=True)
    with pytest.raises(EmailError, match="rejected"):
        send_report(CFG, "s", "<p/>", env=ENV, smtp_factory=smtp, sleep=lambda s: None)
    assert len(smtp.calls) == 1


def test_the_server_certificate_and_name_are_checked():
    seen = {}

    def factory(host, port, timeout, context=None):
        seen["context"] = context
        return FakeSMTP()

    send_report(CFG, "s", "<p/>", env=ENV, smtp_factory=factory, sleep=lambda s: None)
    context = seen["context"]
    assert context is not None and context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
