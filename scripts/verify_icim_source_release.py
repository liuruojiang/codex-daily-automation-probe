"""Verify the checked-out immutable ICIM release before running a producer."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess


def verify(root, expected):
    root = Path(root).resolve(strict=True)
    if not re.fullmatch(r'[0-9a-f]{40}', expected):
        raise ValueError('expected strategy SHA must be immutable')
    observed = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    if observed != expected:
        raise ValueError('strategy checkout does not match the production pin')
    releases = {
        'docs/icim_price_ledger_20261221_v1_manifest.json': '20261221-price-ledger-v1',
        'docs/icim_valuation_basis_band_20261221_v2_manifest.json': '20261221-valuation-basis-band-v2',
        'docs/icim_valuation_basis_band_20261221_v1_manifest.json': '20261221-valuation-basis-band-v1',
        'docs/icim_monthly_put_20261218_v2_manifest.json': '20261218-monthly-put-v2',
        'docs/icim_monthly_put_20261218_v1_manifest.json': '20261218-monthly-put-v1',
        'docs/icim_intraday_carry_20261215_v2_manifest.json': '20261215-intraday-carry-v2',
        'docs/icim_intraday_carry_20261215_v1_manifest.json': '20261215-intraday-carry-v1',
        'docs/icim_510500_quote_contract_20261204_v1_manifest.json': '20261204-510500-quote-contract-v1',
        'docs/icim_510500_sina_close_identity_20261204_v1_manifest.json': '20261204-510500-sina-close-identity-v1',
        'docs/icim_510500_paired_source_audit_20261204_v2_manifest.json': '20261204-510500-paired-source-audit-v2',
        'docs/icim_510500_paired_source_20261204_v1_manifest.json': '20261204-510500-paired-source-v1',
        'docs/ic_im_fix12_adversarial_repair_20261203_v4_manifest.json': '20261203-fix12-adversarial-repair-v4',
        'docs/ic_im_same_session_fear_20261202_v2_manifest.json': '20261202-same-session-fear-v2',
        'docs/ic_im_same_session_fear_20261202_v1_manifest.json': '20261202-same-session-fear-v1',
        'docs/ic_im_fear_formal_page_20261202_v1_manifest.json': '20261202-fear-formal-page-v1',
        'docs/ic_im_report_close_observation_20261124_v3_manifest.json': '20261124-report-close-observation-v3',
        'docs/ic_im_report_close_curve_20261124_v2_manifest.json': '20261124-report-close-curve-v2',
        'docs/ic_im_report_index_basis_20261124_v1_manifest.json': '20261124-report-index-basis-v1',
        'docs/ic_im_previous_session_master_20261123_v1_manifest.json': '20261123-previous-session-master-v1',
        'docs/ic_im_monthly_old_leg_and_failure_digest_20261120_v1_manifest.json': '20261120-monthly-old-leg-digest-v1',
        'docs/ic_im_report_tenor_spreads_20261120_v1_manifest.json': '20261120-report-tenor-spreads-v1',
        'docs/ic_im_held_put_close_20261113_v2_manifest.json': '20261113-held-put-close-v2',
        'docs/ic_im_held_put_close_20261113_v1_manifest.json': '20261113-held-put-close-v1',
        'docs/ic_im_expert_release_20261112_v2_manifest.json': '20261112-expert-review-v5-r3',
        'docs/ic_im_expert_release_20261112_manifest.json': '20261112-expert-review-v5-r2',
        'docs/ic_im_fear_source_round2_20261109_manifest.json': '20261109-fear-source-round2-v3',
        'docs/ic_im_fear_source_adversarial_20261109_manifest.json': '20261109-fear-source-adversarial-v2',
        'docs/ic_im_fear_source_split_20261109_manifest.json': '20261109-fear-source-split-v1',
        'docs/ic_im_daily_release_20261023_repairs_v3_r3_manifest.json': '20261023-redteam-repairs-v3-r3',
    }
    committed_names = set(subprocess.check_output(
        ['git', '-C', str(root), 'ls-tree', '-r', '--name-only', expected, '--', *releases],
        text=True).splitlines())
    relative = next((name for name in releases if name in committed_names), None)
    if relative is None: raise ValueError('missing registered source manifest')
    if not (root / relative).is_file():
        raise ValueError('pinned release manifest is missing from the working tree')
    raw = (root / relative).read_bytes()
    committed = subprocess.check_output(['git', '-C', str(root), 'show', expected + ':' + relative])
    if raw != committed:
        raise ValueError('release manifest differs from the pinned commit')
    manifest = json.loads(raw)
    if manifest.get('release') != releases[relative]:
        raise ValueError('unregistered source release')
    files = manifest.get('files')
    if (manifest.get('schema') != 'icim_audited_daily_release_v1' or not isinstance(files, dict)
            or len(files) != (34 if manifest['release'] in {'20261202-same-session-fear-v1', '20261202-same-session-fear-v2', '20261203-fix12-adversarial-repair-v4', '20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'} else 32 if manifest['release'] in {'20261113-held-put-close-v1', '20261113-held-put-close-v2', '20261120-report-tenor-spreads-v1', '20261120-monthly-old-leg-digest-v1', '20261123-previous-session-master-v1', '20261124-report-index-basis-v1', '20261124-report-close-curve-v2', '20261124-report-close-observation-v3', '20261202-fear-formal-page-v1'} else 31 if manifest['release'] in {'20261112-expert-review-v5-r2', '20261112-expert-review-v5-r3'} else 29)
            or 'run_ic_im_v1_4_github_digest.py' not in files
            or 'ic_im_signal_evidence_v1.py' not in files or 'ic_im_evidence_adapter_v1.py' not in files):
        raise ValueError('incomplete execution inventory')
    if manifest['release'] in {'20261202-same-session-fear-v1', '20261202-same-session-fear-v2', '20261203-fix12-adversarial-repair-v4', '20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'} and not {
            'run_icim_preopen_confirmation.py', 'run_icim_preopen_fear.py'} <= files.keys():
        raise ValueError('incomplete preopen execution inventory')
    actual = {}
    for name, digest in files.items():
        path = Path(name)
        if (path.is_absolute() or '..' in path.parts or path.suffix != '.py'
                or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
            raise ValueError('invalid source inventory entry')
        resolved = (root / path).resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise ValueError('source path escapes the strategy checkout')
        actual[name] = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if actual[name] != digest:
            raise ValueError('source fingerprint mismatch: ' + name)
    support = manifest.get('support_files', {})
    if manifest['release'] in {'20261221-price-ledger-v1', '20261113-held-put-close-v1', '20261113-held-put-close-v2', '20261120-report-tenor-spreads-v1', '20261120-monthly-old-leg-digest-v1', '20261123-previous-session-master-v1', '20261124-report-index-basis-v1', '20261124-report-close-curve-v2', '20261124-report-close-observation-v3', '20261202-fear-formal-page-v1', '20261202-same-session-fear-v1', '20261202-same-session-fear-v2', '20261203-fix12-adversarial-repair-v4', '20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261112-expert-review-v5-r2', '20261112-expert-review-v5-r3'}:
        expected_support = {
            'requirements-poe-v1.4-server.txt',
            'data/exchange_calendar/state_council_2027_v1.json',
            'data/exchange_calendar/state_council_2027_notice_search_snapshot.txt',
        }
        if manifest['release'] in {'20261203-fix12-adversarial-repair-v4', '20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            specs = {'docs/ic_im_fix12_three_rules_20261203_v1_spec.md',
                     *(f'docs/ic_im_fix12_adversarial_repair_20261203_v{revision}_spec.md' for revision in (2, 3, 4))}
            expected_support.update(specs | {name + '.sha256' for name in specs})
        if manifest['release'] in {'20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            expected_support.update({'docs/icim_510500_paired_source_20261204_v1_spec.md', 'docs/icim_510500_paired_source_20261204_v1_spec.md.sha256'})
        if manifest['release'] in {'20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            expected_support.update({'docs/icim_510500_paired_source_audit_20261204_v2_spec.md', 'docs/icim_510500_paired_source_audit_20261204_v2_spec.md.sha256'})
        if manifest['release'] in {'20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            expected_support.update({'docs/icim_510500_sina_close_identity_20261204_v1_spec.md', 'docs/icim_510500_sina_close_identity_20261204_v1_spec.md.sha256'})
        if manifest['release'] in {'20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_510500_quote_contract_20261204_v1_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_intraday_carry_20261215_v1_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_intraday_carry_20261215_v2_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_monthly_put_20261218_v1_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_monthly_put_20261218_v2_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_valuation_basis_band_20261221_v1_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] in {'20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'}:
            spec = 'docs/icim_valuation_basis_band_20261221_v2_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if manifest['release'] == '20261221-price-ledger-v1':
            spec = 'docs/icim_price_ledger_20261221_v1_spec.md'
            expected_support.update({spec, spec + '.sha256'})
        if (not {'ic_im_expiry_evidence_v1.py', 'ic_im_state_council_calendar_v1.py'} <= files.keys()
                or set(support) != expected_support):
            raise ValueError('incomplete approved-calendar release dependencies')
    if manifest['release'] in {'20261113-held-put-close-v1', '20261113-held-put-close-v2', '20261120-report-tenor-spreads-v1', '20261120-monthly-old-leg-digest-v1', '20261123-previous-session-master-v1', '20261124-report-index-basis-v1', '20261124-report-close-curve-v2', '20261124-report-close-observation-v3', '20261202-fear-formal-page-v1', '20261202-same-session-fear-v1', '20261202-same-session-fear-v2', '20261203-fix12-adversarial-repair-v4', '20261204-510500-paired-source-v1', '20261204-510500-paired-source-audit-v2', '20261204-510500-sina-close-identity-v1', '20261204-510500-quote-contract-v1', '20261215-intraday-carry-v1', '20261215-intraday-carry-v2', '20261218-monthly-put-v1', '20261218-monthly-put-v2', '20261221-valuation-basis-band-v1', '20261221-valuation-basis-band-v2', '20261221-price-ledger-v1'} and 'ic_im_held_put_close_v1.py' not in files:
        raise ValueError('incomplete held-put close release dependencies')
    checked_support = {}
    for name, digest in support.items():
        path = (root / name).resolve(strict=True)
        if (not path.is_relative_to(root) or not isinstance(digest, str)
                or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            raise ValueError('invalid support inventory entry')
        checked_support[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        if checked_support[name] != digest:
            raise ValueError('support fingerprint mismatch: ' + name)
    return {'status': 'verified', 'release': manifest['release'], 'strategy_sha': expected,
            'manifest_sha256': hashlib.sha256(raw).hexdigest(), 'source_sha256': actual,
            **({'support_sha256': checked_support} if support else {}),
            'verified_at': datetime.now(timezone.utc).isoformat()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--strategy-root', required=True)
    p.add_argument('--expected-strategy-sha', required=True)
    p.add_argument('--output', required=True)
    args = p.parse_args()
    proof = verify(args.strategy_root, args.expected_strategy_sha)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(proof, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': proof['status'], 'release': proof['release'],
                      'strategy_sha': proof['strategy_sha'], 'files': len(proof['source_sha256'])}))


if __name__ == '__main__':
    main()


