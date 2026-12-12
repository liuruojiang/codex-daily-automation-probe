from __future__ import annotations

import os
import re
import smtplib
import ssl
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid
from pathlib import Path


def mail_addresses() -> tuple[str, list[str]]:
    sender_config = os.environ["MAIL_FROM"]
    recipient_config = os.environ["MAIL_TO"]
    if any(char in sender_config + recipient_config for char in "\r\n"):
        raise ValueError("Mail address configuration cannot contain line breaks")
    senders = [address for _, address in getaddresses([sender_config])]
    recipients = [address for _, address in getaddresses([recipient_config])]
    if len(senders) != 1 or not recipients or any(
        address.count("@") != 1 or not all(address.split("@"))
        or any(char.isspace() for char in address)
        for address in senders + recipients
    ):
        raise ValueError("Invalid sender or recipient configuration")
    return senders[0], recipients


def send_mail(
    subject: str,
    body: str,
    attachment: str | Path | None = None,
    html_body: str | None = None,
    *,
    on_accepted: Callable[[str], None] | None = None,
    message_id: str | None = None,
) -> str:
    required = [
        "MAIL_SERVER",
        "MAIL_PORT",
        "MAIL_USERNAME",
        "MAIL_PASSWORD",
        "MAIL_FROM",
        "MAIL_TO",
    ]
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise SystemExit("Missing required mail secrets: " + ", ".join(missing))

    sender, _ = mail_addresses()
    domain = sender.rsplit("@", 1)[1]
    if message_id is None:
        message_id = make_msgid(domain=domain)
    if not re.fullmatch(r"<[A-Za-z0-9.!#$%&'*+/=?^_{}|~\x60-]+@[A-Za-z0-9.-]+>", message_id) or not message_id.endswith("@" + domain + ">"):
        raise ValueError("Message-ID does not bind the configured sender domain")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.environ["MAIL_FROM"]
    message["To"] = os.environ["MAIL_TO"]
    message["Date"] = format_datetime(datetime.now(timezone.utc))
    message["Message-ID"] = message_id
    message.set_content(body)
    if html_body:
        message.add_alternative(html_body, subtype="html")

    if attachment:
        path = Path(attachment)
        maintype, subtype = ("application", "zip") if path.suffix.lower() == ".zip" else ("text", "markdown")
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=path.name,
        )

    server = os.environ["MAIL_SERVER"]
    port = int(os.environ["MAIL_PORT"])
    use_ssl = os.environ.get("MAIL_USE_SSL", "").strip().lower() in {"1", "true", "yes"} or port == 465
    context = ssl.create_default_context()
    connection = (
        smtplib.SMTP_SSL(server, port, context=context, timeout=30)
        if use_ssl else smtplib.SMTP(server, port, timeout=30)
    )
    acceptance_recorded = False
    try:
        with connection as smtp:
            if not use_ssl:
                smtp.starttls(context=context)
            smtp.login(os.environ["MAIL_USERNAME"], os.environ["MAIL_PASSWORD"])
            refused = smtp.send_message(message)
            if refused:
                raise smtplib.SMTPRecipientsRefused(refused)
            if on_accepted is not None:
                on_accepted(message_id)
                acceptance_recorded = True
    except OSError:
        # The DATA transaction has already completed when only QUIT fails.
        # A receipt write failure or partial recipient acceptance never reaches this state.
        if not acceptance_recorded:
            raise
        print("SMTP teardown reported an error after acceptance was recorded.", file=sys.stderr)
    return message_id
