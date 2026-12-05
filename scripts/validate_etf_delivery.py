"""Validate delivery integrity; disclosed editorial omissions are advisory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

from etf_preflight import canonical
from etf_candidate_audit import audit_candidates


class LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: set[str] = set()
        self.article_links: list[str] = []
        self._list_item_prefix: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "li":
            self._list_item_prefix = []
        if tag == "a":
            is_article_link = self._list_item_prefix is not None and "".join(self._list_item_prefix).strip() in {
                "链接：", "原文链接：",
            }
            self._list_item_prefix = None
            for name, value in attrs:
                if name == "href" and value and value.startswith(("https://", "http://")):
                    url = canonical(value)
                    self.links.add(url)
                    if is_article_link:
                        self.article_links.append(url)
                    break

    def handle_data(self, data: str) -> None:
        if self._list_item_prefix is not None:
            self._list_item_prefix.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "li":
            self._list_item_prefix = None


def validate(
    metadata: dict, manifest: dict, history_before: dict | None = None, *,
    require_candidate_audit: bool = False, require_html_integrity: bool = False,
) -> list[str]:
    errors: list[str] = []
    body = metadata.get("body")
    if not isinstance(body, str) or not body.strip():
        return ["metadata.body must contain the complete nonempty report"]
    if manifest.get("body_sha256") != hashlib.sha256(body.encode("utf-8")).hexdigest():
        errors.append("body_sha256 does not match the exact email text")
    if "attachment" not in metadata or metadata["attachment"] is not None:
        errors.append("attachment must explicitly be null")
    raw_links = re.findall(r"(?m)^- (?:链接|原文链接)：\s*(https?://\S+)\s*$", body)
    ordered_links = [canonical(url) for url in raw_links]
    actual = set(ordered_links)
    check_article_plan = require_html_integrity or "html_body_sha256" in manifest
    if len(raw_links) != len(actual):
        errors.append("the same article is rendered more than once")
    for field in ("selected_items", "history_added_items"):
        records = manifest.get(field)
        if not isinstance(records, list) or any(not isinstance(row, dict) or not isinstance(row.get("url"), str) or not row["url"].startswith(("http://", "https://")) for row in records):
            errors.append(f"{field} must be an explicit list of URL-bearing items")
            continue
        ordered_records = [canonical(row["url"]) for row in records]
        recorded = set(ordered_records)
        if len(records) != len(recorded):
            errors.append(f"{field} contains duplicate articles")
        if recorded != actual:
            missing = sorted(actual - recorded)
            extra = sorted(recorded - actual)
            errors.append(f"{field} differs from the actual email article links; missing={missing}, extra={extra}")
        elif check_article_plan and ordered_records != ordered_links:
            errors.append(f"{field} differs from the email article order")
    if manifest.get("selected_items") != manifest.get("history_added_items"):
        errors.append("selected_items and history_added_items must contain identical records")
    html = metadata.get("html_body")
    parser = LinkParser()
    if not isinstance(html, str) or not html.strip():
        errors.append("html_body must contain the complete report")
    else:
        if check_article_plan and manifest.get("html_body_sha256") != hashlib.sha256(html.encode("utf-8")).hexdigest():
            errors.append("html_body_sha256 does not match the exact HTML email")
        try:
            parser.feed(html)
        except Exception as exc:
            errors.append(f"html_body cannot be parsed: {type(exc).__name__}")
        missing = actual - parser.links
        if missing:
            errors.append(f"html_body is missing clickable article links: {sorted(missing)}")
        elif check_article_plan and parser.article_links != ordered_links:
            errors.append("html_body article links differ from the plain-text article list or order")
    market_data = manifest.get("market_data")
    if isinstance(market_data, dict) and market_data.get("included"):
        expected_session = market_data.get("us_expected_session")
        strategy_rows = market_data.get("us_strategy_rows")
        expected_count = market_data.get("us_strategy_expected_count")
        if not isinstance(expected_session, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expected_session):
            errors.append("market_data.us_expected_session must be an exact trading date")
        if not isinstance(strategy_rows, list):
            errors.append("US strategy ETF rows must be an explicit list")
        elif any(not isinstance(row, dict) or row.get("date") != expected_session for row in strategy_rows):
            errors.append("US strategy ETF rows must match the completed US session")
        expected_codes = market_data.get("us_strategy_expected_codes")
        missing_codes = market_data.get("us_strategy_missing_codes", [])
        # Legacy complete manifests remain valid. Partial delivery requires an
        # exact accounting of every configured symbol and visible disclosure.
        if expected_codes is not None or missing_codes:
            def symbol_list(value: object) -> bool:
                return (isinstance(value, list)
                        and all(isinstance(code, str) and bool(code) for code in value)
                        and len(value) == len(set(value)))

            row_codes = [row.get("code") if isinstance(row, dict) else None
                         for row in strategy_rows] if isinstance(strategy_rows, list) else None
            if not all(symbol_list(value) for value in (expected_codes, missing_codes, row_codes)):
                errors.append("strategy ETF expected, delivered and missing codes must be unique symbol lists")
            elif (type(expected_count) is not int or expected_count != len(expected_codes)
                  or set(row_codes) & set(missing_codes)
                  or set(row_codes) | set(missing_codes) != set(expected_codes)):
                errors.append("strategy ETF delivered and missing codes must partition the configured symbols")
            if symbol_list(missing_codes) and missing_codes:
                marker = f"策略行情缺项（{expected_session}）：{', '.join(sorted(missing_codes))}"
                if marker not in body or marker not in (html or ""):
                    errors.append("missing strategy ETF quotes must be disclosed in both email bodies")
        elif isinstance(strategy_rows, list) and len(strategy_rows) != expected_count:
            errors.append("all configured US strategy ETFs must have close-aligned rows or disclosed missing codes")
        if market_data.get("us_mover_session") != expected_session:
            errors.append("US mover session must match the completed US session")
        if not isinstance(market_data.get("us_mover_row_count"), int) or market_data["us_mover_row_count"] <= 0:
            errors.append("US mover table must contain close-aligned rows")
        if not isinstance(market_data.get("us_reference_timestamp"), int):
            errors.append("US market session must be backed by a close-aligned SPY quote")
    if require_candidate_audit or history_before is not None:
        candidate_result = audit_candidates(manifest, history_before)
        # Candidate-audit findings describe editorial/source-quality risks.  They
        # must be disclosed in the email, but must not prevent a complete,
        # internally consistent report from being delivered.
        if candidate_result["status"] != "PASS":
            marker = f"发送前缺漏检查：{candidate_result['status']}"
            if marker not in body or marker not in (html or ""):
                errors.append("unresolved candidate/source coverage must be disclosed in both email bodies")
            for row in candidate_result["failures"]:
                if row.get("url"):
                    url = canonical(row["url"])
                    if url not in {canonical(u) for u in re.findall(r"https?://[^\s<>]+", body)} or (isinstance(html, str) and url not in parser.links):
                        errors.append(f"candidate warning must include a clickable source: {url}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--history-before", type=Path)
    parser.add_argument("--require-html-integrity", action="store_true")
    args = parser.parse_args()
    manifest_path = args.manifest or args.metadata.with_name("collection_manifest.json")
    candidate_result = None
    market_warnings: list[str] = []
    try:
        metadata = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        history_path = args.history_before or args.metadata.with_name("history_before.json")
        history_before = json.loads(history_path.read_text(encoding="utf-8-sig"))
        if not isinstance(metadata, dict) or not isinstance(manifest, dict):
            raise ValueError("metadata and manifest must be JSON objects")
        errors = validate(
            metadata, manifest, history_before,
            require_candidate_audit=True, require_html_integrity=args.require_html_integrity,
        )
        market_data = manifest.get("market_data")
        missing_codes = market_data.get("us_strategy_missing_codes") if isinstance(market_data, dict) else None
        if isinstance(missing_codes, list):
            market_warnings = [code for code in missing_codes if isinstance(code, str)]
        candidate_result = audit_candidates(manifest, history_before)
        args.metadata.with_name("candidate_audit.json").write_text(json.dumps(candidate_result, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError, TypeError) as exc:
        errors = [f"cannot validate delivery artifacts: {exc}"]
    warnings = candidate_result["failures"] + candidate_result["gaps"] if candidate_result else []
    status = "FAILED" if errors else "PASS_WITH_WARNINGS" if warnings or market_warnings else "PASS"
    print(json.dumps({"status": status, "errors": errors,
                      "candidate_audit_status": candidate_result["status"] if candidate_result else None,
                      "warning_count": len(warnings) + len(market_warnings),
                      "missing_strategy_etfs": market_warnings}, ensure_ascii=False, indent=2))
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(f"## ETF delivery validation: {status}\n\n")
            if market_warnings:
                summary.write(f"Missing strategy quotes (disclosed, omitted): {', '.join(market_warnings)}\n\n")
            if candidate_result:
                summary.write(f"Content audit: **{candidate_result['status']}**; {len(warnings)} findings. Disclosed content warnings do not block delivery.\n\n")
                for row in candidate_result["failures"]:
                    summary.write(f"- {row['reason']}: {row.get('title', '')} {row.get('url', '')}\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
