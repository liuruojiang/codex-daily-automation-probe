import hashlib
import html
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_etf_delivery import validate


class DeliveryGateTests(unittest.TestCase):
    def setUp(self):
        self.url = "https://example.com/research?a=1&b=2"
        self.metadata = {"body": f"# 完整日报\n\n- 链接：{self.url}\n\n**事实层**：来源事实。\n", "attachment": None, "html_body": '<html><body><a href="https://example.com/research?a=1&amp;b=2">完整文章</a></body></html>'}
        self.manifest = {"body_sha256": hashlib.sha256(self.metadata["body"].encode()).hexdigest(), "selected_items": [{"url": self.url}], "history_added_items": [{"url": self.url}]}

    def test_valid_full_email_passes(self):
        self.assertEqual(validate(self.metadata, self.manifest), [])

    def test_stale_us_strategy_or_mover_session_is_blocked(self):
        self.manifest["market_data"] = {
            "included": True,
            "us_expected_session": "2026-09-29",
            "us_reference_timestamp": 1_790_712_000,
            "us_strategy_expected_count": 1,
            "us_strategy_rows": [{"code": "QQQM", "date": "2026-09-28"}],
            "us_mover_session": "2026-09-28",
            "us_mover_row_count": 20,
        }
        errors = validate(self.metadata, self.manifest)
        self.assertTrue(any("strategy ETF rows" in error for error in errors))
        self.assertTrue(any("mover session" in error for error in errors))

    def test_complete_us_market_evidence_passes(self):
        self.manifest["market_data"] = {
            "included": True,
            "us_expected_session": "2026-09-29",
            "us_reference_timestamp": 1_790_712_000,
            "us_strategy_expected_count": 1,
            "us_strategy_rows": [{"code": "QQQM", "date": "2026-09-29"}],
            "us_mover_session": "2026-09-29",
            "us_mover_row_count": 20,
        }
        self.assertEqual(validate(self.metadata, self.manifest), [])

    def test_edited_body_after_collection_is_blocked(self):
        self.metadata["body"] += "被改动的报告"
        self.assertTrue(any("body_sha256" in e for e in validate(self.metadata, self.manifest)))

    def partial_market(self):
        self.manifest["market_data"] = {
            "included": True, "us_expected_session": "2026-11-09",
            "us_reference_timestamp": 1_794_258_000,
            "us_strategy_expected_count": 2,
            "us_strategy_expected_codes": ["QQQM", "VGLT"],
            "us_strategy_rows": [{"code": "QQQM", "date": "2026-11-09"}],
            "us_strategy_missing_codes": ["VGLT"],
            "us_mover_session": "2026-11-09", "us_mover_row_count": 20,
        }
        marker = "策略行情缺项（2026-11-09）：VGLT"
        self.metadata["body"] += marker
        self.metadata["html_body"] += f"<p>{marker}</p>"
        self.manifest["body_sha256"] = hashlib.sha256(self.metadata["body"].encode()).hexdigest()
        return self.manifest["market_data"]

    def test_disclosed_partial_strategy_market_passes(self):
        self.partial_market()
        self.assertEqual(validate(self.metadata, self.manifest), [])

    def test_partial_market_requires_plain_and_html_disclosure(self):
        self.partial_market()
        self.metadata["html_body"] = "<html></html>"
        self.assertTrue(any("both email bodies" in e for e in validate(self.metadata, self.manifest)))
        self.metadata["html_body"] += "策略行情缺项（2026-11-09）：VGLT"
        self.metadata["body"] = self.metadata["body"].replace("策略行情缺项", "未披露缺项")
        self.manifest["body_sha256"] = hashlib.sha256(self.metadata["body"].encode()).hexdigest()
        self.assertTrue(any("both email bodies" in e for e in validate(self.metadata, self.manifest)))

    def test_partial_market_still_blocks_stale_delivered_row(self):
        market = self.partial_market()
        market["us_strategy_rows"][0]["date"] = "2026-11-06"
        self.assertTrue(any("strategy ETF rows" in e for e in validate(self.metadata, self.manifest)))

    def test_partial_market_cannot_hide_or_duplicate_configured_symbols(self):
        import copy
        good = copy.deepcopy(self.partial_market())
        mutations = [
            {"us_strategy_missing_codes": []},
            {"us_strategy_expected_codes": ["QQQM", "VGLT", "IBIT"]},
            {"us_strategy_missing_codes": ["VGLT", "VGLT"]},
            {"us_strategy_rows": [{"code": "QQQM", "date": "2026-11-09"}] * 2},
            {"us_strategy_rows": [{"code": "VGLT", "date": "2026-11-09"}]},
            {"us_strategy_rows": [{"code": "OTHER", "date": "2026-11-09"}]},
            {"us_strategy_expected_codes": None},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.manifest["market_data"] = {**copy.deepcopy(good), **mutation}
                self.assertTrue(validate(self.metadata, self.manifest))

    def test_selection_hidden_by_section_cap_is_blocked(self):
        self.manifest["selected_items"].append({"url": "https://example.com/fifth-research"})
        self.assertTrue(any("selected_items differs" in e for e in validate(self.metadata, self.manifest)))

    def test_unrendered_history_addition_is_blocked(self):
        self.manifest["history_added_items"].append({"url": "https://example.com/hidden"})
        self.assertTrue(any("history_added_items differs" in e for e in validate(self.metadata, self.manifest)))

    def test_rendered_item_missing_from_history_is_blocked(self):
        self.manifest["history_added_items"] = []
        self.assertTrue(validate(self.metadata, self.manifest))

    def test_html_text_url_is_not_a_clickable_link(self):
        self.metadata["html_body"] = f"<p>{self.url}</p>"
        self.assertTrue(any("clickable" in e for e in validate(self.metadata, self.manifest)))

    def test_article_link_in_html_audit_is_not_a_rendered_article(self):
        article = f'<li>链接：<a href="{html.escape(self.url)}">原文</a></li>'
        self.metadata["html_body"] = f"<ul>{article}</ul>"
        self.assertTrue(any("html_body_sha256" in error for error in validate(
            self.metadata, self.manifest, require_html_integrity=True,
        )))
        self.manifest["html_body_sha256"] = hashlib.sha256(self.metadata["html_body"].encode()).hexdigest()
        self.assertEqual(validate(self.metadata, self.manifest, require_html_integrity=True), [])

        self.metadata["html_body"] = self.metadata["html_body"].replace("链接：", "待核验：")
        self.assertTrue(any("html_body_sha256" in error for error in validate(self.metadata, self.manifest)))
        self.manifest["html_body_sha256"] = hashlib.sha256(self.metadata["html_body"].encode()).hexdigest()
        self.assertTrue(any("article links differ" in error for error in validate(self.metadata, self.manifest)))

    def test_exact_records_and_article_order_are_checked(self):
        urls = [self.url, "https://example.com/second"]
        self.metadata["body"] = "\n".join(f"- 链接：{url}" for url in urls)
        self.metadata["html_body"] = "<ul>" + "".join(
            f'<li>链接：<a href="{html.escape(url)}">原文</a></li>' for url in urls
        ) + "</ul>"
        rows = [{"url": url, "title": str(index)} for index, url in enumerate(urls)]
        self.manifest.update(
            body_sha256=hashlib.sha256(self.metadata["body"].encode()).hexdigest(),
            html_body_sha256=hashlib.sha256(self.metadata["html_body"].encode()).hexdigest(),
            selected_items=rows,
            history_added_items=[row.copy() for row in rows],
        )
        self.assertEqual(validate(self.metadata, self.manifest), [])
        self.manifest["history_added_items"][0]["title"] = "Different title"
        self.assertTrue(any("identical records" in error for error in validate(self.metadata, self.manifest)))

        self.manifest["history_added_items"] = self.manifest["selected_items"] = list(reversed(rows))
        self.assertTrue(any("article order" in error for error in validate(self.metadata, self.manifest)))

    def test_attachments_and_missing_attachment_declaration_are_blocked(self):
        self.metadata["attachment"] = "report.md"
        self.assertTrue(validate(self.metadata, self.manifest))
        del self.metadata["attachment"]
        self.assertTrue(validate(self.metadata, self.manifest))

    def test_duplicate_rendering_is_blocked(self):
        self.metadata["body"] += f"- 链接：{self.url}\n"
        self.manifest["body_sha256"] = hashlib.sha256(self.metadata["body"].encode()).hexdigest()
        self.assertTrue(any("more than once" in e for e in validate(self.metadata, self.manifest)))

    def test_source_audit_link_is_not_counted_as_rendered_item(self):
        self.metadata["body"] += "| 未确认来源 | https://example.com/another |\n"
        self.manifest["body_sha256"] = hashlib.sha256(self.metadata["body"].encode()).hexdigest()
        self.assertEqual(validate(self.metadata, self.manifest), [])

    def test_disclosed_stale_candidate_is_advisory(self):
        source_id = "fixed_feed|fixture|https://example.com/feed"
        stale_url = "https://example.com/stale"
        self.metadata["body"] += f"发送前缺漏检查：FAILED\n- 待核验：{stale_url}\n"
        self.metadata["html_body"] = (
            self.metadata["html_body"]
            + f'<p>发送前缺漏检查：FAILED</p><a href="{stale_url}">待核验</a>'
        )
        self.manifest.update(
            schema_version=2,
            decision_policy="etf-candidates-v1",
            head_sha="fixture",
            cutoff_utc="2026-09-07T21:00:00Z",
            configured_sources=[source_id],
            source_audit=[{"source_id": source_id, "coverage": "complete", "evidence": {"captured_count": 1}}],
            candidates=[{
                "source_id": source_id,
                "url": stale_url,
                "title": "Old episode",
                "published": "2026-08-01T12:00:00Z",
                "pipeline_decision": {"reason": "research_backfill"},
                "summary": "A sufficiently detailed allocation discussion for the audit fixture.",
            }],
        )
        self.manifest["body_sha256"] = hashlib.sha256(self.metadata["body"].encode()).hexdigest()
        self.assertEqual(validate(self.metadata, self.manifest, {"items": []}), [])

    def test_cli_failure_really_returns_nonzero_before_send(self):
        # The CLI requires the new independent ledger, not just rendered URLs.
        source_id = "research|fixture|https://example.com/feed"
        self.manifest.update(schema_version=2, decision_policy="etf-candidates-v1",
                             head_sha="fixture", cutoff_utc="2026-09-07T21:00:00Z",
                             configured_sources=[source_id],
                             source_audit=[{"source_id": source_id, "coverage": "complete", "evidence": {"captured_count": 1}}],
                             candidates=[{"source_id": source_id, "url": self.url, "title": "Portfolio methodology",
                                          "published": "2026-09-07T12:00:00Z", "pipeline_decision": {"reason": "rendered"},
                                          "summary": "This study examines how different portfolio construction methods respond to changes in the underlying investment opportunity set. We compare the resulting allocations across multiple evaluation periods and document where the conclusions depend on assumptions about implementation and information availability."}])
        with tempfile.TemporaryDirectory() as directory:
            metadata_path = Path(directory) / "metadata.json"
            manifest_path = Path(directory) / "collection_manifest.json"
            metadata_path.write_text(json.dumps(self.metadata), encoding="utf-8")
            manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
            (Path(directory) / "history_before.json").write_text(json.dumps({"phase": "before_build", "head_sha": "fixture", "items": []}), encoding="utf-8")
            command = [sys.executable, str(ROOT / "scripts/validate_etf_delivery.py"), str(metadata_path)]
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            self.manifest["candidates"] = []
            manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
            manifest_path.unlink()
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["status"], "FAILED")


class WorkflowDeliveryGateTests(unittest.TestCase):
    def test_no_send_dispatch_keeps_build_validation_and_artifact(self):
        workflow = (ROOT / ".github/workflows/etf-allocation-digest.yml").read_text(encoding="utf-8")
        self.assertIn("send_email:\n        description:", workflow)
        self.assertIn("type: boolean\n        default: true", workflow)
        self.assertLess(workflow.index("name: Build US ETF"), workflow.index("name: Validate ETF delivery artifacts"))
        self.assertLess(workflow.index("name: Validate ETF delivery artifacts"), workflow.index("name: Send Gmail"))
        self.assertIn("inputs.send_email == false && 'true' || 'false'", workflow)
        self.assertIn('--validation-only', workflow)
        guard = "if: steps.delivery_gate.outputs.should_send == 'true'"
        send = workflow.split("- name: Send Gmail", 1)[1].split("\n      - ", 1)[0]
        self.assertIn(guard, send)
        history = workflow.split("- name: Persist digest history", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("steps.delivery_gate.outputs.should_send == 'true'", history)
        self.assertIn("steps.smtp_receipt.outcome == 'success'", history)
        validation = workflow.split("- name: Validate ETF delivery artifacts", 1)[1].split("\n      - ", 1)[0]
        self.assertNotIn("if:", validation)
        self.assertIn("python scripts/validate_etf_delivery.py artifacts/metadata.json --require-html-integrity", validation)
        self.assertIn("if: always()", workflow)


if __name__ == "__main__":
    unittest.main()
