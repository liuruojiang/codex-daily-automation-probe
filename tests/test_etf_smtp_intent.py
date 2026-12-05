"""Exercise the ETF intent/SMTP boundary without opening a network connection."""
import hashlib
import json
from pathlib import Path
import smtplib
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_daily_digest_delivery as gate
import mail_utils
import send_report


class BeijingMorning(datetime):
    @classmethod
    def now(cls, tz=None):
        instant = datetime(2026, 12, 5, 1, 47, tzinfo=timezone.utc)
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


@pytest.fixture
def delivery(monkeypatch, tmp_path):
    for key, value in {
        "GITHUB_REPOSITORY": "liuruojiang/codex-daily-automation-probe",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ID": "71",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_SHA": "a" * 40,
        "MAIL_SERVER": "localhost.invalid",
        "MAIL_PORT": "465",
        "MAIL_USERNAME": "fixture-login",
        "MAIL_PASSWORD": "fixture-secret",
        "MAIL_FROM": "sender@example.invalid",
        "MAIL_TO": "reader@example.invalid",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(send_report, "datetime", BeijingMorning)
    paths = {name: tmp_path / (name + ".json") for name in ("metadata", "intent", "receipt")}
    meta = {"subject": "美股 ETF 与资产配置日报 - 2026-12-05", "body": "fixture body", "html_body": "<p>fixture</p>"}
    paths["metadata"].write_text(json.dumps(meta), encoding="utf-8")
    intent = {
        "schema_version": 1,
        "status": "send_intent",
        "family": "etf",
        "workflow": "etf-allocation-digest.yml",
        "report_date": "2026-12-05",
        "run_id": "71",
        "run_attempt": "2",
        "head_sha": "a" * 40,
        "metadata_sha256": hashlib.sha256(paths["metadata"].read_bytes()).hexdigest(),
        "created_at": "2026-12-05T01:46:59+00:00",
    }
    paths["intent"].write_text(json.dumps(intent), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "send_report.py", str(paths["metadata"]), "--receipt", str(paths["receipt"]),
        "--etf-send-intent", str(paths["intent"]),
    ])
    return paths, intent


@pytest.mark.parametrize("quit_error", [False, True])
def test_full_data_acceptance_writes_bound_receipt_before_smtp_teardown(monkeypatch, delivery, quit_error):
    paths, intent = delivery

    class FixtureSmtp:
        __exit__ = smtplib.SMTP.__exit__

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def close(self):
            pass

        def login(self, *args):
            pass

        def send_message(self, message):
            self.message_id = str(message["Message-ID"])
            assert not paths["receipt"].exists()
            return {}

        def docmd(self, command):
            assert command == "QUIT"
            assert json.loads(paths["receipt"].read_text(encoding="utf-8"))["message_id"] == self.message_id
            return (451 if quit_error else 221), b"fixture teardown"

    monkeypatch.setattr(mail_utils.smtplib, "SMTP_SSL", FixtureSmtp)
    assert send_report.main() == 0
    receipt = json.loads(paths["receipt"].read_text(encoding="utf-8"))
    assert receipt["status"] == "smtp_accepted"
    assert receipt["accepted_at"] == "2026-12-05T01:47:00+00:00"
    for field in ("run_id", "run_attempt", "head_sha", "report_date", "metadata_sha256"):
        assert receipt[field] == intent[field]
    assert receipt["send_intent_sha256"] == hashlib.sha256(paths["intent"].read_bytes()).hexdigest()
    assert receipt["recipient_count"] == 1 and "recipients" not in receipt
    evidence = {}
    for artifact, fixture in (
        ("metadata.json", "metadata"), ("send_intent.json", "intent"), ("delivery_receipt.json", "receipt"),
    ):
        raw = paths[fixture].read_bytes()
        evidence[artifact] = (raw, json.loads(raw))
    run = {
        "id": 71, "run_attempt": 2, "head_sha": "a" * 40, "attempt_count": 2,
        "created_at": "2026-12-05T01:46:00Z", "updated_at": "2026-12-05T01:48:00Z",
    }
    day = gate.report_day(evidence["metadata.json"][1], "etf")
    assert gate.etf_bound_receipt(evidence, run, day)


@pytest.mark.parametrize("target", ["run_attempt", "body", "html_body", "date", "branch"])
def test_active_intent_and_exact_metadata_are_required_before_opening_smtp(monkeypatch, delivery, target):
    paths, intent = delivery
    if target == "run_attempt":
        intent["run_attempt"] = "1"
    elif target in {"body", "html_body"}:
        meta = json.loads(paths["metadata"].read_text(encoding="utf-8"))
        meta[target] += " modified"
        paths["metadata"].write_text(json.dumps(meta), encoding="utf-8")
    elif target == "date":
        meta = json.loads(paths["metadata"].read_text(encoding="utf-8"))
        meta["subject"] = meta["subject"].replace("2026-12-05", "2026-12-04")
        paths["metadata"].write_text(json.dumps(meta), encoding="utf-8")
        intent["report_date"] = "2026-12-04"
        intent["metadata_sha256"] = hashlib.sha256(paths["metadata"].read_bytes()).hexdigest()
    else:
        monkeypatch.setenv("GITHUB_REF", "refs/heads/stale-branch")
    paths["intent"].write_text(json.dumps(intent), encoding="utf-8")

    def unexpected_connection(*args, **kwargs):
        pytest.fail("SMTP connection opened for an invalid intent")

    monkeypatch.setattr(mail_utils.smtplib, "SMTP_SSL", unexpected_connection)
    with pytest.raises((ValueError, RuntimeError)):
        send_report.main()
    assert not paths["receipt"].exists()


def test_partial_acceptance_never_becomes_a_complete_etf_receipt(monkeypatch, delivery):
    paths, _ = delivery
    monkeypatch.setenv("MAIL_TO", "one@example.invalid, two@example.invalid")

    class PartialSmtp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def login(self, *args):
            pass

        def send_message(self, message):
            return {"two@example.invalid": (450, b"fixture refusal")}

    monkeypatch.setattr(mail_utils.smtplib, "SMTP_SSL", PartialSmtp)
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        send_report.main()
    assert not paths["receipt"].exists()
