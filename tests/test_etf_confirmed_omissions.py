import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import daily_reports as dr
from etf_candidate_audit import audit_candidates
from etf_preflight import rendered_urls
from validate_etf_delivery import LinkParser, validate


class ConfirmedOmissionTests(unittest.TestCase):
    def test_duplicate_and_unrenderable_forum_posts_do_not_block_delivery(self) -> None:
        row = {
            "origin_run_id": "old-run", "origin_report_date": "2026-09-22",
            "source": "Bogleheads.org Forum", "title": "Personal Investments • A minimalist portfolio in retirement",
            "zh_title": "养老金覆盖支出时如何构造极简退休组合",
            "url": "https://www.bogleheads.org/forum/viewtopic.php?p=8911245",
            "published": "2026-09-21T20:00:00+00:00",
            "summary": (
                "The forum member discusses a retirement budget mostly covered by pension and Social Security income. "
                "They compare broad US equity funds with a globally diversified fund and consider keeping a cash buffer for spending."
            ),
            "zh_summary": "楼主比较养老金覆盖支出后的股票地域配置和现金缓冲。",
            "evidence_level": "forum_original_post",
            "verify_next": "核对退休现金流及地域敞口。",
        }
        reply = dr.Item(row["source"], row["title"], "https://www.bogleheads.org/forum/viewtopic.php?p=8911915#p8911915",
                        "2026-09-27T20:00:00+00:00", row["summary"])
        broken = dr.Item("Bogleheads.org Forum", "Invalid forum link", "https://example.com/broken link",
                         reply.published, row["summary"])
        valid = dr.Item("Bogleheads.org Forum", "Another portfolio discussion", "https://example.com/valid-forum",
                        reply.published, row["summary"])
        feed_url = "https://example.com/forum/feed"

        def collect_forum():
            items = [reply, broken, valid]
            dr.record_etf_source("forum", reply.source, feed_url, items)
            return items

        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            old_cwd = Path.cwd()
            os.chdir(temp)
            stack.callback(os.chdir, old_cwd)
            Path("digest_history").mkdir()
            Path("digest_history/etf.json").write_text('{"items": []}', encoding="utf-8")
            Path("digest_history/etf_confirmed_omissions.json").write_text(
                json.dumps({"schema_version": 1, "items": [row]}), encoding="utf-8")
            stack.enter_context(patch.dict(os.environ, {"GITHUB_RUN_ID": "new-run", "GITHUB_SHA": "new-sha"}))
            stack.enter_context(patch.object(dr, "now_bj", return_value=datetime(2026, 9, 28, 5, tzinfo=dr.BJ)))
            for name in ("ETF_RESEARCH_FEEDS", "ETF_FIXED_MONITOR_FEEDS", "ETF_FIXED_PAGE_MONITORS",
                         "ETF_FORUM_SUBREDDITS"):
                stack.enter_context(patch.object(dr, name, ()))
            stack.enter_context(patch.object(dr, "ETF_EXTERNAL_FORUM_FEEDS", ((reply.source, feed_url, 3),)))
            stack.enter_context(patch.object(dr, "collect_etf_forum_items", side_effect=collect_forum))
            stack.enter_context(patch.object(dr, "select_etf_forum_items", side_effect=lambda items, **_: items))
            stack.enter_context(patch.object(dr, "ensure_non_reddit_forum_mix", side_effect=lambda picked, *_args, **_kwargs: picked))
            stack.enter_context(patch.object(dr, "forum_thread_summary_points", return_value=[row["summary"]]))
            stack.enter_context(patch.object(dr, "forum_has_specific_summary_evidence", return_value=True))
            stack.enter_context(patch.object(dr, "forum_has_lightweight_summary_evidence", return_value=True))
            out = Path(temp) / "artifacts"
            dr.build_etf(out)
            metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
            manifest = json.loads((out / "collection_manifest.json").read_text(encoding="utf-8"))
            history = json.loads(Path("digest_history/etf.json").read_text(encoding="utf-8"))
            before = json.loads((out / "history_before.json").read_text(encoding="utf-8"))
            self.assertEqual(validate(metadata, manifest, before), [])
            self.assertIn("前期确认漏项补送", metadata["body"])
            self.assertIn("跳过「Invalid forum link」", metadata["body"])
            self.assertIn("跳过「Invalid forum link」", metadata["html_body"])
            accepted = {row["url"], valid.url}
            self.assertEqual(rendered_urls(metadata["body"]), accepted)
            html_links = LinkParser()
            html_links.feed(metadata["html_body"])
            self.assertTrue(accepted <= html_links.links)
            self.assertNotIn(dr.canonical_url(reply.url), html_links.links)
            self.assertEqual({item["url"] for item in manifest["selected_items"]}, accepted)
            self.assertEqual({item["url"] for item in manifest["history_added_items"]}, accepted)
            self.assertEqual({item["url"] for item in history["items"]}, accepted)

    def test_queue_renders_once_and_audits_after_primary_window(self) -> None:
        row = {
            "origin_run_id": "old-run", "origin_report_date": "2026-09-22",
            "source": "Publisher", "title": "A missed ETF research article",
            "zh_title": "此前遗漏的 ETF 研究",
            "url": "https://example.com/research/one",
            "published": "2026-09-21T20:00:00+00:00",
            "summary": (
                "The publisher describes how the fund's index definition excludes several large companies that many investors expect to own. "
                "It also explains that combining the fund with a broad market fund can increase concentration in the companies already held by both funds."
            ),
            "zh_summary": "原文讨论指数行业分类和持仓重合。",
            "evidence_level": "publisher_full_article",
            "verify_next": "复核指数规则和当期持仓。",
        }
        cutoff = datetime(2026, 10, 20, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp:
            old_cwd = Path.cwd()
            try:
                os.chdir(temp)
                path = Path("digest_history/etf_confirmed_omissions.json")
                path.parent.mkdir()
                path.write_text(json.dumps({"schema_version": 1, "items": [row]}), encoding="utf-8")
                token = dr.ETF_BUILD_CUTOFF.set(cutoff)
                snapshot_token = dr.ETF_COLLECTION_SNAPSHOT.set({"source_audit": [], "candidates": []})
                try:
                    entries = dr.load_etf_confirmed_omissions({"items": []})
                    self.assertEqual(len(entries), 1)
                    lines: list[str] = []
                    dr.append_etf_confirmed_omissions(lines, entries)
                    self.assertEqual(rendered_urls("\n".join(lines)), {row["url"]})
                    snapshot = dr.ETF_COLLECTION_SNAPSHOT.get()
                finally:
                    dr.ETF_COLLECTION_SNAPSHOT.reset(snapshot_token)
                    dr.ETF_BUILD_CUTOFF.reset(token)
            finally:
                os.chdir(old_cwd)
        manifest = {
            "schema_version": 2, "decision_policy": "etf-candidates-v1",
            "cutoff_utc": cutoff.isoformat(), "head_sha": "fixture",
            "configured_sources": [snapshot["source_audit"][0]["source_id"]],
            "source_audit": snapshot["source_audit"], "candidates": snapshot["candidates"],
            "selected_items": [{"title": row["title"], "url": row["url"]}],
        }
        manifest["candidates"][0]["pipeline_decision"] = {"reason": "rendered", "evidence_gate": True}
        history = {"phase": "before_build", "head_sha": "fixture", "items": []}
        result = audit_candidates(manifest, history)
        self.assertEqual(result["status"], "PASS", result)
        # The original feed may still list the same URL with an empty excerpt.
        original_capture = dict(snapshot["candidates"][0])
        original_capture.update({"source_id": "research|Publisher|https://example.com/feed",
                                 "summary": "", "confirmed_omission": False,
                                 "pipeline_decision": {"reason": "body_insufficient"}})
        manifest["configured_sources"].append(original_capture["source_id"])
        manifest["source_audit"].append({"source_id": original_capture["source_id"],
                                         "coverage": "partial", "status": "bounded_listing_read",
                                         "evidence": {"captured_count": 1}})
        manifest["candidates"].append(original_capture)
        result = audit_candidates(manifest, history)
        self.assertEqual(result["failures"], [], result)

    def test_sent_history_suppresses_queue_item(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            old_cwd = Path.cwd()
            try:
                os.chdir(temp)
                path = Path("digest_history/etf_confirmed_omissions.json")
                path.parent.mkdir()
                path.write_text(json.dumps({"schema_version": 1, "items": [{
                    "origin_run_id": "old-run", "origin_report_date": "2026-09-22",
                    "source": "Publisher", "title": "Already sent", "zh_title": "已发",
                    "url": "https://example.com/already-sent",
                    "published": "2026-09-21T20:00:00+00:00",
                    "summary": "A complete original summary with enough detail for a fact-based reader to understand the item.",
                    "zh_summary": "已发内容。", "evidence_level": "publisher_full_article",
                    "verify_next": "无。",
                }]}), encoding="utf-8")
                token = dr.ETF_BUILD_CUTOFF.set(datetime(2026, 9, 25, tzinfo=timezone.utc))
                try:
                    result = dr.load_etf_confirmed_omissions({"items": [{
                        "sent_date": "2026-09-24", "title": "Already sent",
                        "url": "https://example.com/already-sent",
                    }]})
                finally:
                    dr.ETF_BUILD_CUTOFF.reset(token)
                self.assertEqual(result, [])
            finally:
                os.chdir(old_cwd)

    def test_delivery_outside_dedupe_window_records_today_and_suppresses_later_builds(self) -> None:
        row = {
            "origin_run_id": "prior-run", "origin_report_date": "2026-09-22",
            "source": "Publisher", "title": "Long-term ETF portfolio construction",
            "url": "https://example.com/long-term-etf-portfolio",
            "zh_title": "长期 ETF 组合构建", "published": "2026-09-21T20:00:00+00:00",
            "summary": (
                "The publisher compares portfolio weights, regional allocation and historical ETF costs. "
                "It also documents differences in benchmark composition across global stock funds."
            ),
            "zh_summary": "比较全球股票 ETF 的指数覆盖、地域权重和费用差异。",
            "evidence_level": "publisher_full_article", "verify_next": "复核指数规则和实际费率。",
        }
        first_delivery = datetime(2026, 9, 27, 5, tzinfo=dr.BJ)
        next_day = datetime(2026, 9, 28, 5, tzinfo=dr.BJ)
        old_date = "2025-09-22"
        expected_dates = [old_date, first_delivery.date().isoformat()]
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            original_cwd = Path.cwd()
            os.chdir(temp)
            stack.callback(os.chdir, original_cwd)
            history_path = Path("digest_history/etf.json")
            history_path.parent.mkdir()
            history_path.write_text(json.dumps({"items": [{
                "sent_date": old_date, "source": row["source"], "title": row["title"], "url": row["url"],
            }]}), encoding="utf-8")
            Path("digest_history/etf_confirmed_omissions.json").write_text(
                json.dumps({"schema_version": 1, "items": [row]}), encoding="utf-8")
            for name in ("ETF_RESEARCH_FEEDS", "ETF_FIXED_MONITOR_FEEDS", "ETF_FIXED_PAGE_MONITORS",
                         "ETF_FORUM_SUBREDDITS", "ETF_EXTERNAL_FORUM_FEEDS"):
                stack.enter_context(patch.object(dr, name, ()))
            stack.enter_context(patch.object(dr, "collect_etf_forum_items", return_value=[]))

            cases = (("first", first_delivery, [row["url"]]), ("retry", first_delivery, []), ("next", next_day, []))
            for label, started, expected_urls in cases:
                with self.subTest(run=label), patch.object(dr, "now_bj", return_value=started):
                    out = Path(label)
                    dr.build_etf(out)
                    manifest = json.loads((out / "collection_manifest.json").read_text(encoding="utf-8"))
                    history = json.loads(history_path.read_text(encoding="utf-8"))
                    self.assertEqual([item["url"] for item in manifest["history_added_items"]], expected_urls)
                    self.assertEqual([item["sent_date"] for item in history["items"]], expected_dates)


if __name__ == "__main__":
    unittest.main()
