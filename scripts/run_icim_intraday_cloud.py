"""Start IC/IM preparation and no-send realtime with the same verified ledger."""
from __future__ import annotations

import argparse
from datetime import datetime, time
from hashlib import sha256
import json
import os
from pathlib import Path
from time import sleep
import subprocess
import sys
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo('Asia/Shanghai')
PRODUCTS = {'IC', 'IM'}


def ledger_environment(directory):
    # This entry only opens a prior ledger or produces a pre-close estimate.
    # Neither same-day close feed is eligible in this slot. Keep snapshots,
    # including inherited secrets and file overrides, out of BOTH child processes.
    env = os.environ.copy()
    for key in ('ICIM_LEGULEGU_DAILY_SNAPSHOT', 'ICIM_LEGULEGU_SNAPSHOT_FILE',
                'ICIM_CHINABOND_SNAPSHOT_FILE'):
        env.pop(key, None)
    return {**env, 'ICIM_STATE_DIR': str(Path(directory).resolve()),
            'ICIM_REQUIRE_MIGRATION': '1', 'ICIM_DISABLE_INTERNAL_REFRESH': '1'}


def check_ledger(strategy, directory, anchor):
    # Import in the same process environment as the digest. Its imports start
    # the server coordinator before argparse can consume --state-dir.
    command = [
        sys.executable, '-B', '-X', 'utf8', '-c',
        'import json,sys; import run_ic_im_v1_4_github_digest; '
        'from poe_ic_im_v1_4_server import coordinator; '
        'row=coordinator.store.load_latest(); '
        'summary={k:row[k] for k in ("verified_day","sequence","digest")}; '
        'summary["monthly_put_locks"]={p:row["products"][p]["monthly_put_pending"]["plan"] '
        'for p in ("IC","IM") if row["products"][p].get("monthly_put_pending") is not None}; '
        'print(json.dumps(summary)); ',
    ]
    result = subprocess.check_output(command, cwd=strategy, env=ledger_environment(directory), timeout=45)
    ledger = json.loads(result.splitlines()[-1])
    if ledger['verified_day'] != anchor:
        raise ValueError('IC/IM native entry opened a different completed session')
    return ledger


INTRADAY_TIMING = 'intraday_hypothetical_if_now_close'


def _instant(value):
    stamp = datetime.fromisoformat(str(value))
    if stamp.tzinfo is None:
        raise ValueError('IC/IM timestamps require a timezone')
    return stamp.astimezone(BEIJING)


def _check_section(section, signal, partial):
    """Check the native product section against the published numerical fields."""
    def unique(prefix):
        rows = [line for line in section.splitlines() if line.startswith(prefix)]
        if len(rows) != 1:
            raise ValueError('Missing or duplicate IC/IM report row: ' + prefix)
        return rows[0]

    date_row = unique('信号日：').replace('期货下一交易日', '下一交易日')
    if date_row != (f"信号日：**{signal['market_date']}**；下一交易日：**{signal['next_trade_date']}**；"
                    "状态：**盘中值，必须等待本交易日收盘确认**。"):
        raise ValueError('IC/IM report dates or phase differ from the native result')
    pure = signal["market_date"] >= "2026-12-21"
    if pure:
        if (partial or any(row.startswith(("- 恐贪读数：", "- **百分位取数提示：")) for row in section.splitlines())
                or unique('- 纯估值网格：') != (
                    f"- 纯估值网格：估值分 **{signal['score']:.3f}**；网格来源 "
                    f"`{signal['grid_entry_source_current']}` → `{signal['grid_entry_source_target']}`。")):
            raise ValueError("IC/IM pure valuation disclosure differs")
    else:
        score = 'N/A（未核验/未发布）' if partial else signal['fear_greed_index']
        data_day = signal.get('fear_data_date') or '未发布'
        basis = ('以数据日及状态为准' if partial else
                 f'沿用上一交易日 {data_day}（当日未发布；盘中预估）' if signal['fear_fallback_applied'] else '当日读数')
        if not unique('- 恐贪读数：').startswith(
                f"- 恐贪读数：**{score}**；数据日 `{data_day}`；"
                f"数据状态 `{signal['fear_data_status']}`；使用口径：**{basis}**；"):
            raise ValueError('IC/IM report differs from its dated Fear observation')
    grid_delta = 'N/A'
    action = 'UNCONFIRMED'
    source = 'N/A（未确认）'
    if not partial:
        movement = signal['grid_target'] - signal['grid_current']
        grid_delta = f"{movement:+g}倍"
        action = 'ADD_GRID' if movement > 0 else 'EXIT_GRID' if movement < 0 else 'HOLD'
        source = signal.get('grid_entry_source_target', 'N/A')
    previous = signal.get('grid_entry_source_current', 'N/A')
    if pure:
        if (signal.get("grid_action") != action
                or unique('- 普通底仓校准') != '- ' + signal["core_calibration_text"]
                or unique('- 底仓买 Put 按') != '- 底仓买 Put 按连续持仓加权平均成本满三倍兑现并重买，减持不重置成本。'):
            raise ValueError("IC/IM valuation grid or core calibration differs")
    else:
        if (signal.get('grid_action') != action or not unique('- 恐贪读数：').endswith(
                f'；网格来源 `{previous}` → `{source}`。')):
            raise ValueError('IC/IM grid action or entry source differs')
        warning = signal.get('fear_source_warning')
        shown = warning or ('百分位CSV与网页读数一致，已完成双侧验证。'
                            if signal.get('fear_cross_validation') == 'matched' else '百分位来源验证状态以原始记录为准。')
        if unique('- **百分位取数提示：') != f'- **百分位取数提示：{shown}**':
            raise ValueError('IC/IM sentiment disclosure differs')
        if warning and warning in signal.get('data_notes', []) and '- 数据审计：' + warning not in section.splitlines():
            raise ValueError('IC/IM sentiment audit differs')
    if (not unique('| 裸滚核心袖').startswith(
            f"| 裸滚核心袖 | {signal['core_units_current']:g}倍 `{signal['core_current']}` | "
            f"{signal['core_units_target']:g}倍 `{signal['core_target']}` |")
            or not unique('| 动量指引袖').startswith(
                f"| 动量指引袖 | {signal['momentum_units_current']:g}倍（权重 {signal['momentum_current_weight']:g}） | "
                f"{signal['momentum_units_target']:g}倍（权重 {signal['momentum_next_weight']:g}） | "
                f"{signal['momentum_units_change']:+g}倍 |")):
        raise ValueError('IC/IM core or momentum differs')
    target = 'N/A' if partial else f"{signal['total_units_target']:g}倍"
    delta = 'N/A' if partial else f"{signal['total_units_change']:+g}倍"
    current = f"{signal['total_units_current']:g}倍"
    grid_label = "纯估值" if pure else "估值/恐慌"
    grid = 'N/A（当日恐慌未核验）' if partial else f"{signal['grid_target']}倍"
    if (unique('当前总期货：' if partial else '**当前总期货：').strip('*') !=
            f'当前总期货：{current}；下一交易日预估目标：{target}；净变化：{delta}。'
            or not unique('| **期货合计**').startswith(
                f'| **期货合计** | **{current}** | **{target}** | **{delta}** |')
            or not unique('| 独立网格').startswith(
                f"| 独立网格（{grid_label}） | {signal['grid_current']}倍 | {grid} | {grid_delta} |")):
        raise ValueError('IC/IM report grid or total differs from the native result')


def _check_current_result(out, result, ledger, finished, started, raw):
    # The producer saves a diagnostic copy before validating the native result.
    # Both copies must describe the same no-send calculation.
    from build_ic_im_v1_4_digest import validate_success_payload

    signals = result['signals']
    if (set(signals) != PRODUCTS or any(not isinstance(row, dict) or not row for row in signals.values())
            or result.get('signal_timing') != INTRADAY_TIMING
            or type(result.get('sequence')) is not int or type(ledger.get('sequence')) is not int
            or result['sequence'] != ledger['sequence']
            or type(result['advanced_sessions']) is not int):
        raise ValueError('IC/IM current result lacks two signals or matches a different ledger')
    begin = _instant(result['generated_at'])
    end = _instant(result['report_generated_at'])
    # Header and signal timestamps have only whole-second precision.
    second = begin.replace(microsecond=0)
    slot = finished.replace(hour=14, minute=collection_slot(finished.date().isoformat()).minute, second=0, microsecond=0)
    if (not slot <= begin <= finished
            or not second <= end <= finished or (started is not None and begin < _instant(started))):
        raise ValueError('IC/IM report falls outside this collection')
    diagnostic = out / 'diagnostic_report.md'
    if diagnostic.is_symlink() or not diagnostic.is_file() or diagnostic.read_bytes() != raw:
        raise ValueError('IC/IM report differs from the original native diagnostic')
    parts = raw.decode('utf8').split('\n### ')
    if len(parts) != 3 or parts[0].splitlines()[0] != (
            f"## IC / IM 1.4 实时信号（联网刷新）｜构建 {result['build']}（{begin:%Y-%m-%d %H:%M:%S} 北京时间）"):
        raise ValueError('IC/IM native report header or product sections differ')
    missing = []
    for product, section in zip(('IC', 'IM'), parts[1:]):
        row = signals[product]
        if result['market_date'] >= '2026-12-18':
            # A valid contract and execution date do not identify the earlier decision.
            expected = ledger.get('monthly_put_locks', {}).get(product)
            if row.get('monthly_put_locked') != expected:
                raise ValueError(f'{product} intraday monthly Put differs from the opened ledger')
        pure = result['market_date'] >= '2026-12-21'
        partial = not pure and row.get('fear_greed_index') is None
        first = _instant(row['signal_calculation_started_at' if pure else 'fear_fetch_started_at'])
        last = first if pure else _instant(row['fear_retrieved_at'])
        expected = ['grid', 'total_futures'] if partial else []
        missing.extend(f'{product}.{key}' for key in expected)
        if (not section.startswith(product + ' 1.4 / ') or row.get('mode') != 'intraday'
                or row.get('persistence_eligible') is not False
                or row.get('signal_generation_timing') != INTRADAY_TIMING
                or row.get('signal_complete') is not (not partial)
                or row.get('incomplete_components', []) != expected
                or row.get('signal_completeness', 'complete') != ('partial' if partial else 'complete')
                or row.get('grid_target_confirmed', True) is not (not partial)
                or row.get('total_units_target_confirmed', True) is not (not partial)
                or not second <= first <= last
                <= _instant(row['signal_generated_at']) <= end):
            raise ValueError(f'{product} result is inconsistent with the intraday collection')
        _check_section(section, row, partial)
    if (result.get('status') != ('partial' if missing else 'ok')
            or result.get('signal_completeness', 'complete') != ('partial' if missing else 'complete')
            or sorted(result.get('incomplete_components', [])) != sorted(missing)):
        raise ValueError('IC/IM incomplete products differ from the native manifest')
    # Offline delivery validator covers calendar, session, sources, grid, quantities
    # and the hidden-target rules for partial reports. It neither sends nor persists.
    validate_success_payload(result)



def collection_slot(day):
    return time(14, 45 if day >= '2026-12-22' else 15)


def report_readback(out, result, day, ledger, finished, *, started=None):
    if day >= '2026-12-15':
        finished = _instant(finished)
    if (result.get('publication_mode') != 'realtime' or result.get('market_date') != day
            or result.get('verified_day') != ledger['verified_day']
            or result.get('completed_day') != ledger['verified_day']
            or result.get('digest') != ledger['digest'] or result.get('advanced_sessions') != 0
            or (finished.date().isoformat() != day or finished.time() >= time(15))):
        raise ValueError('IC/IM result differs from its intraday session or opened ledger')
    if result.get('report_file') != 'ic_im_v1_4_realtime_signal.md':
        raise ValueError('The native report has a different publication mode')
    report = out / result['report_file']
    if report.is_symlink() or not report.is_file():
        raise ValueError('Missing or linked native report')
    raw = report.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != result.get('report_sha256'):
        raise ValueError('IC/IM intraday report differs from the native result')
    incomplete = result.get('incomplete_components', [])
    signals = result.get('signals', {})
    if (not isinstance(incomplete, list) or not isinstance(signals, dict)
            or any(not isinstance(key, str) or key.split('.', 1)[0] not in PRODUCTS for key in incomplete)):
        raise ValueError('Invalid native product results')
    if day >= '2026-12-15':
        try:
            _check_current_result(out, result, ledger, finished, started, raw)
        except (KeyError, TypeError, RuntimeError, IndexError) as exc:
            raise ValueError('Invalid current native result: ' + str(exc)) from exc
    products = {}
    for name in sorted(PRODUCTS):
        components = [key for key in incomplete if key.startswith(name + '.')]
        products[name] = 'missing' if name not in signals else 'partial' if components else 'verified'
    complete = (result.get('status') == 'ok' and set(signals) == PRODUCTS and not incomplete)
    return dict(status='verified' if complete else 'partial', products=products,
                incomplete_components=incomplete, report_sha256=digest)


def intraday_inputs(result, report, expected):
    """Bind the as-of disclosure to the actual native signals and report.

    ic_im_daily_valuation.resolve and ic_im_chinabond.resolve require same-day
    data at/after 15:00 and 17:30 respectively. No official snapshot can pass
    in this slot, even if the supplier has already returned a response.
    """
    rows = {}
    lines = [f"## IC / IM 盘中估值和利率核对｜{result['market_date']}（北京时间）", "",
             "本次计算早于两项日终数据的最早准入时间，未请求日终快照。"
             "原报告中的未收到或未接入指本次没有使用日终快照，不能据此推断供应商故障。",
             "乐咕当日 PE/PB 最早 15:00 可用，中债十年期国债收益率最早 17:30 可用。"
             "以上是策略时间门槛，实际发布时间另核。", ""]
    sections = report.decode('utf8').split('\n### ')
    if len(sections) != 3:
        raise ValueError('Missing intraday product sections')
    for name, section in zip(('IC', 'IM'), sections[1:]):
        signal = result['signals'][name]
        at = _instant(signal['signal_generated_at'])
        provenance = signal.get('valuation_provenance') or {}
        rate = provenance.get('gov10y') or {}
        if (not section.startswith(name + ' 1.4 / ') or at.date().isoformat() != result['market_date']
                or not collection_slot(result["market_date"]) <= at.time() < time(15)
                or provenance.get('market_date') != result['market_date']
                or provenance.get('mode') != 'proxy' or rate.get('mode') != 'frozen_fallback'
                or provenance.get('revision') != 'legulegu_daily_v1'
                or rate.get('revision') != 'chinabond_10y_daily_v1'
                or rate.get('source') != 'https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh'
                or any(item.get(k) is not None for item in (provenance, rate)
                       for k in ('fetched_at', 'real_data_date', 'observed_date'))):
            raise ValueError(f'{name} daily input evidence conflicts with the pre-close slot')
        anchor = provenance.get('proxy_anchor_date')
        yield_date = rate.get('used_date')
        value = rate.get('yield_decimal')
        if (anchor != yield_date or anchor != expected['anchor'] or value != expected[name]
                or not isinstance(anchor, str)
                or datetime.strptime(anchor, '%Y-%m-%d').date() >= at.date()
                or type(value) not in (int, float) or not -0.05 <= value <= 0.30):
            raise ValueError(f'{name} invalid native fallback')
        # Check both rendered copies, without rewriting the original signed-off report.
        if '真实PE/PB：乐咕VIP' in section or '国债利率：中债官方10年期' in section:
            raise ValueError(f'{name} conflicting daily input disclosure')
        vip_reason = '未收到VIP估值快照'
        bond_reason = '未接入中债当日快照'
        auxiliary = '股息和相对估值阈值沿用原冻结口径'
        if (provenance.get('reason') != vip_reason or rate.get('reason') != bond_reason
                or provenance.get('auxiliary_inputs') != auxiliary):
            raise ValueError(f'{name} unsupported fallback reason')
        # Match the pinned renderer and both visible copies against the underlying notes.
        text = (f'代理估值／非当日真实PE、PB：{vip_reason}；可用真实数据日期 未收到/未通过校验；'
                f'代理锚点 {anchor}，按指数价格比例推算。国债利率回退：{bond_reason}；'
                f'沿用 {yield_date} 冻结值 {value:.4%}，非当日利率；本次源日期 未取得（估值与期权定价共用）。'
                f'{auxiliary}。')
        notes = signal.get('data_notes')
        if (not isinstance(notes, list) or [n for n in notes if '代理估值／' in n] != [text]
                or [line for line in section.splitlines() if '代理估值／' in line]
                != ['**' + text + '**', '- 数据审计：' + text]):
            raise ValueError(f'{name} native report differs from the valuation or rate evidence')
        rows[name] = dict(as_of=at.isoformat(), valuation_mode='proxy', valuation_anchor=anchor,
                          gov10y_mode='frozen_fallback', gov10y_used_date=yield_date, yield_decimal=value)
        lines.append(f"- {name} {at:%H:%M:%S} 按当日指数价格与 {anchor} 锚点的比例估算 PE/PB，"
                     f"十年期国债利率沿用 {yield_date} 冻结值 {value:.4%}。")
    if rows['IC']['valuation_anchor'] != rows['IM']['valuation_anchor'] or (
            rows['IC']['yield_decimal'] != rows['IM']['yield_decimal']):
        raise ValueError('IC and IM have inconsistent fallback evidence')
    lines.extend(["", "网格估值使用代理 PE/PB，股权风险溢价与期权定价共用冻结利率。"
                  "盘中结果仅供预估，不推进账本，收盘须独立核验。", ""])
    note = '\n'.join(lines).encode('utf8')
    return dict(status='before_daily_eligibility', timezone='Asia/Shanghai',
                valuation_earliest='15:00', gov10y_earliest='17:30', products=rows,
                note='intraday-inputs.md', note_sha256=sha256(note).hexdigest(),
                report_sha256=sha256(report).hexdigest()), note


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'intraday'))
    parser.add_argument('--strategy', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--session', required=True)
    parser.add_argument('--anchor', required=True)
    parser.add_argument('--ledger-artifact', type=int, required=True)
    args = parser.parse_args()
    root, state, out = (p.resolve() for p in (args.strategy, args.state_dir, args.out))
    if out.is_relative_to(state) or state.is_relative_to(out) or args.ledger_artifact <= 0:
        parser.error('Use distinct ledger and evidence directories and the verified artifact ID')
    out.mkdir(parents=True, exist_ok=False)
    now = datetime.now(BEIJING)
    value = dict(schema='icim_cloud_intraday_entry_v1', phase=args.phase,
                 session=args.session, anchor=args.anchor, ledger_artifact_id=args.ledger_artifact,
                 started_at=now.isoformat(), sending='skipped', production_writes=False)
    try:
        ledger = check_ledger(root, state, args.anchor)
        # Keep the plan in memory only. The public handoff retains its original schema.
        value.update(ledger={k: ledger[k] for k in ('verified_day', 'sequence', 'digest')},
                     status='ledger_verified')
        if args.phase == 'intraday':
            current = datetime.now(BEIJING)
            admit = current.replace(hour=14, minute=collection_slot(args.session).minute, second=0, microsecond=0)
            if current.date().isoformat() != args.session or (admit - current).total_seconds() > 600:
                raise ValueError('IC/IM cloud preparation is outside the current intraday slot')
            while (remaining := (admit - datetime.now(BEIJING)).total_seconds()) > 0:
                sleep(min(remaining, 15))
            start = datetime.now(BEIJING)
            if start.date().isoformat() != args.session or not collection_slot(args.session) <= start.time() < time(15):
                raise ValueError('IC/IM native collection is outside the authorized intraday window')
            value['collection_started_at'] = start.isoformat()
            remaining = (start.replace(hour=15, minute=0, second=0, microsecond=0) - start).total_seconds()
            subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(root / 'run_ic_im_v1_4_github_digest.py'),
                 '--state-dir', str(state), '--out-dir', str(out), '--mode', 'realtime',
                 '--max-sessions', '1', '--network-budget-per-product', '90',
                 '--expected-market-date', args.session],
                cwd=root, env=ledger_environment(state), timeout=min(275, remaining), check=True,
            )
            finish = datetime.now(BEIJING)
            if check_ledger(root, state, args.anchor) != ledger:
                raise ValueError('Realtime calculation advanced the prepared ledger')
            result = json.loads((out / 'result.json').read_bytes())
            checked = report_readback(out, result, args.session, ledger, finish, started=start)
            inputs, note = intraday_inputs(result, (out / result['report_file']).read_bytes(),
                                           json.loads(os.environ['NATIVE_INTRADAY_ANCHORS']))
            if inputs['report_sha256'] != checked['report_sha256']:
                raise ValueError('Native report changed during intraday input audit')
            (out / inputs['note']).write_bytes(note)
            value.update(checked, auxiliary_inputs=inputs, report_ready_at=finish.isoformat())
    except Exception as error:
        value.update(status='blocked', error_type=type(error).__name__, reason=str(error)[:500])
        raise
    finally:
        value['finished_at'] = datetime.now(BEIJING).isoformat()
        (out / 'cloud-entry.json').write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n',
                                              encoding='utf8')


if __name__ == '__main__':
    main()
