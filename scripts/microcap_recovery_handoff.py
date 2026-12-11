"""Strict Auto-controlled recovery from a formal native latest-close export.

This module never refreshes markets, changes native code, or sends anything.
Native refresh-all/check remain prerequisites owned by the coordinator.  The
transport proof is independently checked before cloud or local adoption.
"""
from __future__ import annotations

import argparse
import base64
import copy
import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import importlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import zlib

from microcap_dec10_recovery_contract import CONSUMER as DEC10_FORMAL_PRODUCER
from microcap_dec10_recovery_contract import DATE as DEC10_R, NEXT_SESSION as DEC10_NEXT_SESSION

MODE = 'native_formal_gap_recovery_v1'
KEY = 'native_recovery_v1'
SCHEMA = 'member_formal_gap_recovery_v1'
BOOTSTRAP = 'recovery_formal_exports_v1'
CONTROLLER = 'auto_formal_gap_recovery_20261112_v1'
NATIVE = 'a7c1b9ac33454be4367880a0989dfc1466640503'
M8 = '95d896fe58cc7cb84c0fcb7bd76534f62c9430f4'
M9 = '906eca8a5dfede7fa1674fb17cd3c6ce12205e6d'
M10 = '074a40d762df73a09a00369d1cc841645212cf37'
M11 = '8467393b197b91d527395fe2024f6f1988afaced'
M12 = 'c16c59411ca8efa86728ed0cc136235be4e60170'
M13 = '712485bd14b5a7d860ccb4ab302a032b0d541e50'
M15 = 'df384741530a6fcd27c7526057b552c5ce138d53'
M16 = 'ede05731de7c78c9bcf2ebfd8ad5c58ee960a200'
M17 = 'b60ebfbc2a821e0fbf08fcd110da1360cfc21400'
MIGRATION_RUNTIME = '4608a82dd7a4b3828440523a28e19e0b8e4cbbca'
RETURN_GUARD_RUNTIME = 'e1e014b9af50eadaa9b52d6f881e3e0855ac4846'
NOTICE_RECEIVER_RUNTIME = 'c169efff1fc266d0b86e26e01a3257cbde382bb4'
DEC01_RECEIVER_RUNTIME = 'f0debc2fd3c9d36cdd25a0677b6b753bba6fae6c'
DEC01_ARCHIVE_RUNTIME = '1af499bbcce60eba035a4b932f74cd7c501d350a'
DEC01_RECEIVER_CONTROLLER = 'e59e59861a4f583da19af5f93ff1b88e4840be89f2b5c407eea8fb568376c60a'
PRE_DEC01_RECEIVER_CONTROLLER = '64fe6fd0bdf8c40f66be1a09fb4adc452fe876311818b8dfaf190fc6d62e6896'
PRE_NOTICE_RECEIVER_CONTROLLER = '4a5ff597449813f3416517bc60ef579bfa1db214e513d739f18aab0a1fd53fd0'
PRE_RETURN_GUARD_CONTROLLER = '987aaeed007b170e28fda8ee0550107c8b72b242e84995608c59d74e0cba72ce'
PRE_DEC10_CONTROLLER = 'e57d5497e28374edf9ae262e4945974026553942758497a0bc5b40f0b55566cc'
LEGACY_PRE_MIGRATION_CONTROLLER_SHA = 'de4e0fc68e6dab35de2ba948c6a3e4abc7b3100956776ef56cb517def80897bf'
LEGACY_PRE_M17_CONTROLLER_SHA = 'fa7053a0f9e4ac4cd92bcd526fc09a161b3b6ae61a3220bdf9d3cc3ffbc9c885'
LEGACY_PRE_M16_CONTROLLER_SHA = '397ba6e1f4fca4fb53b4047d83ec8e78cfdf12b5e86d57c8128225c9393dae0c'
LEGACY_PRE_M15_CONTROLLER_SHA = 'ab7ea66bfca0d12bbbd8313c9b2148120d0cdd865addba026b99aa053749e753'
LEGACY_PRE_M13_CONTROLLER_SHA = '878b3181744357409a26ea56f3a3801f7a128bd63cddb2e99497fb2ae9c79786'
LEGACY_PRE_M12_CONTROLLER_SHA = '462b523923adfd83085e1f829d6fba66a886f04a530bf8ce8010c7dcef6c92c1'
LEGACY_M11_CONTROLLER_SHA = '8558a05482f6054a06e5832933fd53287a80554fe42bc60ae4101fef9015ceb7'
REVIEWED_NATIVES = frozenset({NATIVE, M8, M9, M10, M11, M12, M13, M15, M16, M17, MIGRATION_RUNTIME,
    RETURN_GUARD_RUNTIME, NOTICE_RECEIVER_RUNTIME, DEC01_RECEIVER_RUNTIME, DEC01_ARCHIVE_RUNTIME, DEC10_FORMAL_PRODUCER})
LEGACY_M7_CONTROLLER_SHA = 'eea88c4886baaba42256a4b57050432a0e3a4e4dfe12e827f99086d3b0389b16'
LEGACY_M8_CONTROLLER_SHA = '8a52b8d9b1c6caaaba868cd447073f9d42c432d3d131e4646bfe9442814a2e4b'
LEGACY_M9_CONTROLLER_SHA = '6056bbc4a25bacefb74d554c3aec02eaae64ab7f824cb7768c9a08936ae8f958'
LEGACY_M10_CONTROLLER_SHA = '3f6beee9a2832e6d8f8f0e026f241215f1e9078a3b5650505976fd3bdd2e86fb'
CORE = 'ad4de441d35442616f91aa613146ffdf8cd479f3'
BRIDGE = 'hedge_precision_bridge_v1'
DEC11_PREFIX_REVIEW = 'exact_dec11_prefix_review'
# Original Dec 9 E1 receipt 16262010081 and the witnessed fourth Dec 11
# recovery (run 48783951996, artifacts 16529888412/16530469283).
DEC11_PREFIX_HASHES = {
    'parent_checkpoint': 'cd4250b5b90386f6569ebb14ac2c6ca904ef69ed05190238c0e30ec4af9404ab',
    'parent_history': 'fe2df6759a481fcc4192d9b8cccea03cd79c9da27acd1a7b3bedeff972e5a4bb',
    'formal_checkpoint': 'e9926c5c0c06e3c3baaffa9038b6325abb1f5e412dccdc1f724be771d5903380',
    'formal_history': 'e39f5d053c82edf91777bfa1d4179f8bc29fb9db792f651079a9af3bdf5f833f',
    'formal_manifest': '4245093e6f690318d60a0d1ef014c1ac97e0bc8ebcd74fb5d1353da75608a2e7',
    'parent_turnover': '67259ef5877adfbb043e706e693d91cc957a108bd9608c49f65a22ac18fd68f6',
    'formal_turnover': '5be10493c15c37c4e15a05554c30df2df2ae7ffcdb556a5f4da695ef0762609e',
}
DEC11_PREFIX_CHANGES = {
    '2026-12-01': {'hedge': ['6195.445', '6195.44']},
    '2026-12-02': {'microcap': ['262947.13448385557', '262947.1344838556'], 'hedge': ['6281.69', '6281.685']},
    '2026-12-04': {'microcap': ['255784.05644243193', '255784.05644243196'], 'hedge': ['6070.002', '6070.0']},
    '2026-12-07': {'microcap': ['246487.5605312247', '246487.56053122476']},
    '2026-12-08': {'microcap': ['261064.46047967626', '261064.46047967637'], 'hedge': ['6175.059', '6175.06']},
    '2026-12-09': {'microcap': ['254856.61511114644', '254856.61511114665']},
}
VERSIONS = ('v2.0', 'v2.3', 'v2.5')
REVISIONS = {'v2.0': 'plain_mom16_fixed1_20260904', 'v2.3': 'plain_lb25_hl2p5_r2off_no_overheat_20261029',
             'v2.5': 'plain_lb20_hl3_entry0_exit0_20260905'}
ROLES = ('period', 'history', 'turnover', 'version_state', 'prices')
MAX_BLOB = 8 * 1024 * 1024
MAX_PROOF = 16 * 1024 * 1024
PREFIX = 'microcap_top100_mom16_biweekly_live_v2_0_base'
PANEL = 'outputs/' + PREFIX + '_panel_refreshed.csv'
EXPORTS = {
    'proxy': 'outputs/wind_microcap_top_100_biweekly_thursday_16y_cached.csv',
    'panel': PANEL,
    'effective': 'outputs/' + PREFIX + '_proxy_effective_members.csv',
    'members': 'outputs/' + PREFIX + '_proxy_members.csv',
    'turnover': 'outputs/' + PREFIX + '_proxy_turnover.csv',
    **{v: 'outputs/microcap_top100_mom16_biweekly_live_' + v.replace('.', '_') + '_latest_signal.csv' for v in VERSIONS},
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')


def _hash(value):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise ValueError('Recovery needs an exact SHA256')
    return value


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Recovery needs canonical exchange dates')
    return value


def _number(value):
    if isinstance(value, bool):
        raise ValueError('Recovery history has an invalid number')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError('Recovery history has an invalid number') from exc
    if not result.is_finite() or result <= 0:
        raise ValueError('Recovery history has an invalid number')
    return result


def _blob(raw):
    if len(raw) > MAX_BLOB:
        raise ValueError('Recovery original object exceeds its budget')
    return dict(sha256=sha(raw), encoding='zlib+base64', base64=base64.b64encode(zlib.compress(raw)).decode('ascii'))


def _unblob(value):
    if not isinstance(value, dict) or set(value) not in ({'sha256', 'base64'}, {'sha256', 'base64', 'encoding'}):
        raise ValueError('Recovery original object is unbound')
    text = value['base64']
    if not isinstance(text, str) or len(text) > MAX_PROOF:
        raise ValueError('Recovery original object exceeds its budget')
    raw = base64.b64decode(text, validate=True)
    if value.get('encoding') == 'zlib+base64':
        decoder = zlib.decompressobj()
        raw = decoder.decompress(raw, MAX_BLOB + 1)
        if not decoder.eof or decoder.unconsumed_tail or decoder.unused_data:
            raise ValueError('Recovery compressed object is incomplete or exceeds its budget')
    elif 'encoding' in value:
        raise ValueError('Unknown recovery object encoding')
    if len(raw) > MAX_BLOB or sha(raw) != _hash(value['sha256']):
        raise ValueError('Recovery original object bytes changed')
    return raw


def _rows(raw):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError('Recovery CSV columns are ambiguous')
    result = list(reader)
    if any(None in row or any(v is None for v in row.values()) for row in result):
        raise ValueError('Recovery CSV row width differs')
    return result


def _history(raw):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    if reader.fieldnames != ['date', 'microcap', 'hedge']:
        raise ValueError('Recovery history columns differ')
    result = list(reader)
    days = [_day(row['date']) for row in result]
    if not days or days != sorted(set(days)):
        raise ValueError('Recovery history has missing/ambiguous order')
    for row in result:
        _number(row['microcap']); _number(row['hedge'])
    return result


def _bound(document, payload):
    if set(payload) != set(ROLES):
        raise ValueError('Recovery checkpoint payload closure differs')
    if document.get('schema') != 'member_daily_checkpoint_v1':
        raise ValueError('Recovery checkpoint schema differs')
    _day(document['as_of_date'])
    for role in ROLES:
        spec = document[role]
        if (not isinstance(spec.get('path'), str) or Path(spec['path']).name != spec['path']
                or any(c in spec['path'] for c in ('/', '\\', ':')) or spec['path'].endswith(('.', ' '))):
            raise ValueError('Recovery dependency has another path role')
        if sha(payload[role]) != spec['sha256']:
            raise ValueError('Recovery checkpoint original dependency changed: ' + role)
    history = _history(payload['history'])
    if history[-1]['date'] != document['as_of_date']:
        raise ValueError('Recovery checkpoint/history date differs')
    return json.loads(payload['period']), history


def _package(document, payload):
    period, history = _bound(document, payload)
    members = period.get('effective_members', [])
    symbols = [row.get('symbol') for row in members]
    if (period.get('schema') != 'member_period_v1' or len(symbols) != 100 or len(set(symbols)) != 100
            or any(re.fullmatch('[0-9]{6}', s or '') is None for s in symbols)
            or [int(row['rank']) for row in members] != list(range(1, 101))
            or any(_number(row.get('target_weight', '.01')) != Decimal('.01') for row in members)):
        raise ValueError('Recovery requires the original equally weighted effective 100')
    states = json.loads(payload['version_state'])['versions']
    if (set(states) != set(VERSIONS) or any(str(row.get('date', ''))[:10] != document['as_of_date'] for row in states.values())
            or any(row.get('strategy_revision') != REVISIONS[v] for v, row in states.items())):
        raise ValueError('Recovery three-version state dates differ')
    basis = json.loads(payload['prices'])
    if (basis.get('schema') != 'member_price_basis_v1' or basis.get('as_of_date') != document['as_of_date']
            or sorted(row['symbol'] for row in basis['rows']) != sorted(symbols)
            or any(row['previous_raw_date'] != document['as_of_date'] for row in basis['rows'])):
        raise ValueError('Recovery price basis is not its actual effective basket/date')
    for row in basis['rows']:
        _number(row['previous_raw_close'])
    return period, history, states


def _native(root):
    root = Path(root).resolve()
    sys.path.insert(0, str(root))
    handoff = importlib.import_module('scripts.member_period_handoff')
    daily = importlib.import_module('scripts.member_daily_signal')
    calendar = importlib.import_module('scripts.exchange_calendar')
    base = importlib.import_module('microcap_top100_mom16_biweekly_live_v2_0').base_mod
    precision = importlib.import_module('scripts.member_hedge_precision_bridge')
    return handoff, daily, calendar, base, precision


def _runtime(root):
    value = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True, encoding='utf-8').strip()
    if value not in REVIEWED_NATIVES:
        raise ValueError('Recovery requires an exact reviewed native runtime')
    return value


def _calendar(root, target):
    _, _, calendar, base, _ = _native(root)
    import pandas as pd
    values = sorted({_day(str(d.date() if hasattr(d, 'date') else d)) for d in calendar.sessions_for_day(date.fromisoformat(target))})
    dates = pd.DatetimeIndex(values)
    rebalances = list(base.build_biweekly_rebalance_dates(dates).strftime('%Y-%m-%d'))
    if values != sorted(set(values)) or target not in values:
        raise ValueError('Independent calendar does not cover recovery target')
    if rebalances != _rebalances(values):
        raise ValueError('Native biweekly calendar differs from reviewed recovery contract')
    return values


def _latest(root, target):
    _, _, calendar, _, _ = _native(root)
    if calendar.latest_completed_session().isoformat() != target:
        raise ValueError('Recovery computation must use the actual latest completed exchange session')


def _rebalances(values):
    # This is only a transport recheck of the unchanged native W-WED grouping.
    # The builder also calls the actual native calendar implementation above.
    anchor = date(2016, 1, 7)
    groups = {}
    for value in values:
        day = date.fromisoformat(_day(value)); week = (day - anchor).days // 7
        if week % 2 == 0:
            groups.setdefault(week, value)
    return [groups[k] for k in sorted(groups)]


def _semantic_events(raw):
    date_keys = {'rebalance_date', 'constraint_trade_date', 'execution_date', 'effective_date', 'return_start_date'}
    result = []
    for row in _rows(raw):
        normalized = {}
        for key, value in row.items():
            if key in date_keys:
                normalized[key] = _day(value[:10]) if value else None
            else:
                try:
                    normalized[key] = Decimal(value) if value else None
                except InvalidOperation:
                    normalized[key] = value
        result.append(normalized)
    return result


def _preserved_turnover(old_events, new_events, parent_day, calendar):
    prefix = [copy.deepcopy(row) for row in new_events if row['rebalance_date'] <= parent_day]
    old = copy.deepcopy(old_events)
    if len(old) != len(prefix):
        raise ValueError('Recovery changed already earned turnover/cost events')
    for previous, current in zip(old, prefix):
        if previous.get('return_start_date') is None and current.get('return_start_date') is not None:
            execution = previous.get('execution_date')
            actual_next = next((day for day in calendar if day > execution), None)
            if actual_next != current['return_start_date']:
                raise ValueError('Recovery assigned a false first-return session')
            previous['return_start_date'] = actual_next
        if previous != current:
            raise ValueError('Recovery changed already earned turnover/cost events')


def _precision_record(record):
    """Portable recheck of the original exact EM/Sina source contract."""
    if not isinstance(record, dict) or set(record) != {'date', 'earned', 'formal'}:
        raise ValueError('Recovery precision witness schema differs')
    day = _day(record['date']); earned, formal = record['earned'], record['formal']
    if (earned.get('provider') != 'eastmoney' or earned.get('instrument') != '1.000852'
            or formal.get('provider') != 'sina_legacy' or formal.get('instrument') != 'sh000852'):
        raise ValueError('Recovery precision provider/instrument differs')
    quote = json.loads(_unblob(earned['hedge_json']), parse_float=Decimal)
    attempts = quote.get('source_attempts', [])
    stamp = datetime.fromisoformat(quote['collected_at'])
    from zoneinfo import ZoneInfo
    local = stamp.astimezone(ZoneInfo('Asia/Shanghai'))
    if (quote.get('source') != 'eastmoney' or quote.get('market_date') != day or quote.get('close_confirmed') is not True
            or not attempts or attempts[-1].get('source') != 'eastmoney' or attempts[-1].get('ok') is not True
            or stamp.tzinfo is None or local.date().isoformat() != day or (local.hour, local.minute) < (15, 0)):
        raise ValueError('Recovery precision earned source clock/receipt differs')
    bars = _rows(_unblob(earned['bar_csv']))
    old, new = _number(quote['close']), _number(formal['close'])
    if len(bars) != 1 or bars[0]['date'] != day or _number(bars[0]['close']) != old:
        raise ValueError('Recovery precision earned source bar differs')
    if (old == new or old.quantize(Decimal('.01')) != old or new.quantize(Decimal('.001')) != new
            or new.quantize(Decimal('.01'), rounding=ROUND_HALF_UP) != old):
        raise ValueError('Recovery precision does not satisfy exact quantization')
    _hash(formal['manifest_sha256']); _hash(formal['panel_sha256'])
    text = _unblob(formal['source_log']).decode('utf-8-sig')
    try:
        docs = [json.loads(text)]
    except ValueError:
        docs = [json.loads(line.split('[index-history] ', 1)[1]) for line in text.splitlines() if '[index-history] ' in line]
    if not any(isinstance(doc, dict) and doc.get('independent_history_source') == 'sina_legacy'
               and doc.get('independent_history_start', '') <= day <= doc.get('independent_history_end', '')
               and doc.get('independent_history_attempts') and doc['independent_history_attempts'][-1].get('source') == 'sina_legacy'
               and doc['independent_history_attempts'][-1].get('ok') is True for doc in docs):
        raise ValueError('Recovery precision lacks its actual formal source receipt')
    return day, old, new


def _compare_prefix(old, new, records):
    if len(new) < len(old):
        raise ValueError('Recovery cannot remove earned sessions')
    used = set()
    for earned, formal in zip(old, new):
        if earned['date'] != formal['date'] or _number(earned['microcap']) != _number(formal['microcap']):
            raise ValueError('Recovery cannot revise earned microcap/date history')
        if _number(earned['hedge']) == _number(formal['hedge']):
            continue
        record = records.get(earned['date'])
        if record is None:
            raise ValueError('Recovery hedge difference lacks its exact original witness')
        day, old_value, new_value = _precision_record(record)
        if old_value != _number(earned['hedge']) or new_value != _number(formal['hedge']):
            raise ValueError('Recovery precision witness values differ')
        used.add(day)
    return used


def _append(raw, rows):
    newline = '\r\n' if b'\r\n' in raw else '\n'
    stream = io.StringIO(newline='')
    csv.DictWriter(stream, fieldnames=['date', 'microcap', 'hedge'], lineterminator=newline).writerows(rows)
    return raw + (b'' if raw.endswith((b'\r', b'\n')) else newline.encode()) + stream.getvalue().encode('utf-8')


def _dec11_prefix_review(target, parent_checkpoint, old_history, formal_checkpoint, formal_history,
                         formal_manifest, old_turnover, formal_turnover, old_rows, formal_rows):
    hashes = {
        'parent_checkpoint': sha(parent_checkpoint), 'parent_history': sha(old_history),
        'formal_checkpoint': sha(formal_checkpoint), 'formal_history': sha(formal_history),
        'formal_manifest': sha(formal_manifest),
        'parent_turnover': sha(old_turnover), 'formal_turnover': sha(formal_turnover),
    }
    if target != DEC10_NEXT_SESSION or hashes != DEC11_PREFIX_HASHES:
        raise ValueError('Dec 11 exact prefix review requires the admitted original byte identities')
    tail = formal_rows[len(old_rows):]
    if len(old_rows) != 4111 or [row['date'] for row in tail] != [DEC10_R, DEC10_NEXT_SESSION]:
        raise ValueError('Dec 11 exact prefix review requires the two original dated suffix rows')
    changes = {}
    for earned, formal in zip(old_rows, formal_rows):
        if earned['date'] != formal['date']:
            raise ValueError('Dec 11 exact prefix review cannot change an earned session')
        differences = {key: [earned[key], formal[key]] for key in ('microcap', 'hedge') if earned[key] != formal[key]}
        if differences:
            changes[earned['date']] = differences
    if changes != DEC11_PREFIX_CHANGES:
        raise ValueError('Dec 11 exact prefix review contains different historical observations')
    derived = _append(old_history, tail)
    if derived != old_history + b''.join(formal_history.splitlines(keepends=True)[-2:]):
        raise ValueError('Dec 11 exact prefix review must preserve parent bytes and append the original two rows')
    old_events, formal_events = _semantic_events(old_turnover), _semantic_events(formal_turnover)
    reviewed_cost_change = {
        'rebalance_date': '2026-11-26', 'two_side_cost_rate': ['0.0006000000000000001', '0.0006'],
    }
    changes_in_events = [(old['rebalance_date'], key, str(value), str(formal[key]))
                         for old, formal in zip(old_events, formal_events)
                         for key, value in old.items() if value != formal[key]]
    expected_change = ('2026-11-26', 'two_side_cost_rate', *reviewed_cost_change['two_side_cost_rate'])
    new_event = formal_turnover.splitlines(keepends=True)[-1]
    if (len(old_events) != 436 or len(formal_events) != 437 or changes_in_events != [expected_change]
            or formal_events[-1]['rebalance_date'] != DEC10_R):
        raise ValueError('Dec 11 exact prefix review contains different executed turnover events')
    turnover = old_turnover + new_event
    if _semantic_events(turnover) != [*old_events, formal_events[-1]]:
        raise ValueError('Dec 11 exact prefix review must preserve parent turnover and append the original new event')
    review = dict(schema='member_exact_dec11_prefix_review_v1', target=target, hashes=hashes, changes=changes,
                  turnover_change=reviewed_cost_change, recovered_turnover_sha256=sha(turnover),
                  parent_artifact_id=16262010081, source_run_id=48783951996, formal_resume_artifact_id=16530469283)
    return review, derived, turnover


def _read_package(path, handoff):
    document = handoff.verify(path)
    payload = {role: handoff.read_bound(document, role) for role in ROLES}
    document = {k: v for k, v in document.items() if k != '_directory'}
    return document, payload


def _formal(root, target):
    manifest_raw = (root / 'outputs/top100_delivery_manifest.json').read_bytes()
    manifest = json.loads(manifest_raw)
    if (manifest.get('ok') is not True or manifest.get('status') != 'complete'
            or manifest.get('scope') != 'whole_workspace_delivery' or manifest.get('expected_date') != target):
        raise ValueError('Recovery requires the complete native latest-close formal manifest')
    if manifest.get('release_sha') != _runtime(root):
        raise ValueError('Recovery formal native release differs')
    hashes = {**manifest['inputs'], **manifest['artifacts']}
    for name, expected in hashes.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Formal manifest source escapes native root')
        raw = path.read_bytes()
        if sha(raw) != expected and (name.startswith('data/st_notice_evidence/') or sha(raw.replace(b'\r\n', b'\n')) != expected):
            raise ValueError('Recovery formal source changed: ' + name)
    exports = {}
    for name in EXPORTS.values():
        raw = (root / name).read_bytes()
        if name not in hashes or hashes[name] not in (sha(raw), sha(raw.replace(b'\r\n', b'\n'))):
            raise ValueError('Recovery export not bound by whole formal manifest: ' + name)
        exports[name] = raw
    return manifest_raw, exports


def bootstrap_formal_candidate(root, target, out):
    """Read a completed D export while retaining its actual last-R period."""
    root = Path(root).resolve(); out = Path(out).resolve(); target = _day(target)
    runtime = _runtime(root)
    _latest(root, target)
    h, _, _, _, _ = _native(root)
    manifest_raw, exports = _formal(root, target)
    calendar = _calendar(root, target)
    turnover = _rows(exports[EXPORTS['turnover']])
    member_rows = _rows(exports[EXPORTS['members']])
    anchors = sorted({_day(row['rebalance_date'][:10]) for row in member_rows if row['rebalance_date'][:10] <= target})
    if not anchors:
        raise ValueError('Recovery formal members have no original period anchor')
    anchor = anchors[-1]
    if anchor not in _rebalances(calendar):
        raise ValueError('Recovery formal period anchor is not an original rebalance')
    targets = [row for row in member_rows if row['rebalance_date'][:10] == anchor]
    if len(targets) != 100 or len({row['symbol'] for row in targets}) != 100:
        raise ValueError('Recovery formal target members incomplete')
    effective = sorted(_rows(exports[EXPORTS['effective']]), key=lambda row: int(row['rank']))
    if len(effective) != 100 or any(row['as_of_date'][:10] > target for row in effective):
        raise ValueError('Recovery current executed-member snapshot differs')
    names = {row['symbol'].zfill(6): row.get('name', '') for row in member_rows}
    members, prices, source_files = [], [], {name: sha(raw) for name, raw in exports.items()}
    for row in effective:
        symbol = row['symbol'].zfill(6)
        relative = '.microcap_index_cache/prices_raw/' + symbol + '.csv'
        raw = (root / relative).read_bytes(); source_files[relative] = sha(raw)
        closes = [bar for bar in _rows(raw) if bar['date'][:10] == target]
        if len(closes) != 1:
            raise ValueError('Recovery member raw close absent at latest target: ' + symbol)
        members.append(dict(rank=int(row['rank']), symbol=symbol, name=names.get(symbol, ''), target_weight=.01))
        prices.append(dict(symbol=symbol, previous_raw_date=target, previous_raw_close=float(_number(closes[0]['close_raw']))))
    proxy = _rows(exports[EXPORTS['proxy']]); panel = {row['date'][:10]: row for row in _rows(exports[EXPORTS['panel']])}
    if proxy[-1]['date'][:10] != target:
        raise ValueError('Recovery formal proxy does not reach D')
    history = io.StringIO(newline=''); writer = csv.DictWriter(history, fieldnames=['date', 'microcap', 'hedge']); writer.writeheader()
    for row in proxy:
        day = row['date'][:10]
        writer.writerow(dict(date=day, microcap=row['close'], hedge=panel[day]['1.000852']))
    states = {}
    for version in VERSIONS:
        values = _rows(exports[EXPORTS[version]])
        if len(values) != 1 or values[0]['date'][:10] != target:
            raise ValueError('Recovery formal version state does not reach D')
        states[version] = values[0]
    next_trade = next((day for day in calendar if day > target), None)
    next_r = next((day for day in _rebalances(calendar) if day > target), None)
    effective_from = next((day for day in calendar if day > anchor), None)
    if not next_trade or not next_r or not effective_from:
        raise ValueError('Recovery independent calendar lacks next session or period')
    events = [copy.deepcopy(row) for row in turnover if row['rebalance_date'][:10] == anchor]
    if not events:
        raise ValueError('Recovery formal period has no original close event')
    for event in events:
        if event.get('execution_timing') != 'close' or event.get('execution_date', '')[:10] != anchor:
            raise ValueError('Recovery formal event changed the close execution')
        if not event.get('return_start_date'):
            event.update(derived_return_start_date=effective_from, return_start_date_source='independent_calendar_next_session_after_native_close')
    period = dict(schema='member_period_v1', package_id=sha(encode(dict(seed_date=anchor, members=members, events=events))),
        anchor_day=anchor, member_as_of=anchor, next_rebalance_date=next_r, effective_from=effective_from,
        effective_members=members, target_members=targets, rebalance_events=events,
        source_files=source_files, source_manifest_sha256=sha(manifest_raw), transport_line_endings_lf_equivalent=[])
    _latest(root, target)
    result = h._write_package(out, {
        'period': ('period.json', encode(period)), 'history': ('history.csv', history.getvalue().encode()),
        'turnover': ('turnover.csv', exports[EXPORTS['turnover']]),
        'version_state': ('version_state.json', encode(dict(schema='member_version_state_v1', versions=states))),
        'prices': ('member_prices.json', encode(dict(schema='member_price_basis_v1', as_of_date=target, rows=prices))),
    }, dict(as_of_date=target, next_trade_date=next_trade, strategy_sha=runtime, bootstrap_source=BOOTSTRAP,
            bootstrap_controller=CONTROLLER))
    return result


def reviewed_controller_identity(checkpoint):
    """Bind each native reader to the controller that could actually earn it."""
    runtime=checkpoint.get('strategy_sha')
    identity=checkpoint.get('recovery_controller',{})
    current=sha(Path(__file__).read_bytes().replace(b'\r\n',b'\n'))
    # Each preceding reader keeps only the producer relationships it reviewed.
    allowed={current}
    if runtime != MIGRATION_RUNTIME:
        allowed.add(LEGACY_PRE_MIGRATION_CONTROLLER_SHA)
    if runtime != M17:
        allowed.add(LEGACY_PRE_M17_CONTROLLER_SHA)
    if runtime not in (M16, M17):
        allowed.add(LEGACY_PRE_M16_CONTROLLER_SHA)
    if runtime not in (M15, M16, M17):
        allowed.add(LEGACY_PRE_M15_CONTROLLER_SHA)
    if runtime not in (M13, M15, M16, M17):
        allowed.add(LEGACY_PRE_M13_CONTROLLER_SHA)
    if runtime not in (M12, M13, M15, M16, M17):
        allowed.add(LEGACY_PRE_M12_CONTROLLER_SHA)
    if runtime not in (M11,M12,M13,M15,M16,M17):
        allowed.update({LEGACY_M10_CONTROLLER_SHA, LEGACY_M11_CONTROLLER_SHA})
    if runtime in (NATIVE,M8,M9):
        allowed.add(LEGACY_M9_CONTROLLER_SHA)
    if runtime in (NATIVE,M8):
        # The deployed M8 controller predates the parser-only M9 runtime.
        allowed.add(LEGACY_M8_CONTROLLER_SHA)
    if runtime==NATIVE:
        # Keep earned M7 packages readable after the source-only reader update.
        # This old controller never produced M8 and cannot be used to claim it.
        allowed.add(LEGACY_M7_CONTROLLER_SHA)
    if runtime == MIGRATION_RUNTIME:
        allowed = {current, PRE_RETURN_GUARD_CONTROLLER}
    if runtime == RETURN_GUARD_RUNTIME:
        allowed = {current, PRE_NOTICE_RECEIVER_CONTROLLER}
    if runtime == NOTICE_RECEIVER_RUNTIME:
        allowed = {current, PRE_DEC01_RECEIVER_CONTROLLER}
    if runtime == DEC01_RECEIVER_RUNTIME:
        allowed = {current, DEC01_RECEIVER_CONTROLLER}
    if runtime == DEC01_ARCHIVE_RUNTIME:
        allowed = {current}
    if runtime == DEC10_FORMAL_PRODUCER:
        allowed = {current}
    else:
        allowed.add(PRE_DEC10_CONTROLLER)
    if (runtime not in REVIEWED_NATIVES or checkpoint.get('handoff_mode')!=MODE
            or not isinstance(identity,dict) or set(identity)!={'revision','source_sha256'}
            or identity.get('revision')!=CONTROLLER or identity.get('source_sha256') not in allowed):
        raise ValueError('Unreviewed recovery controller source or native relationship')
    return dict(identity)


def validate_recovery_payload(checkpoint, payload_bytes):
    """Pure transport validation; native calculation is a separate build gate.

    Daily descendants keep the original proof and immutable recovered prefix.
    Original ancestor proof blobs are hash-bound, budgeted objects, never
    recursively interpreted as a new adoption instruction.
    """
    period = json.loads(payload_bytes['period'])
    proof = period.get(KEY)
    reviewed_bootstrap = {
        MIGRATION_RUNTIME: '71b3eff81d8d57d772f61fd2f796801dc156f1721fc63e721058f0e38f4922bd',
        RETURN_GUARD_RUNTIME: 'ece51cbdbe2208207bd2946fbe01b27323636cb7a761583b0d4aeff276695165',
    }.get(checkpoint.get('strategy_sha'))
    if (reviewed_bootstrap is not None and proof is None
            and (period.get('anchor_day') != '2026-11-26'
                 or checkpoint.get('bootstrap_source') != 'existing_formal_exports'
                 or sha(payload_bytes['period']) != reviewed_bootstrap)):
        raise ValueError('Migration checkpoint must retain its reviewed bootstrap period or formal recovery proof')
    # M8/M9/M10 were admitted only through formal recovery. Mode/controller fields
    # are untrusted transport data and cannot opt these producers out of proof.
    if checkpoint.get('strategy_sha') in (M8, M9, M10, M11, M12, M13, M15, M16, M17) and checkpoint.get('handoff_mode') != MODE:
        raise ValueError('The reviewed M8/M9/M10 producer requires its formal recovery proof route')
    if proof is None:
        if (checkpoint.get('strategy_sha') in (NOTICE_RECEIVER_RUNTIME, DEC01_RECEIVER_RUNTIME, DEC01_ARCHIVE_RUNTIME,
                                               DEC10_FORMAL_PRODUCER, M8, M9, M10, M11, M12, M13, M15, M16, M17)
                or checkpoint.get('handoff_mode') == MODE or 'recovery_controller' in checkpoint):
            raise ValueError('Recovery checkpoint lacks its proof')
        return None
    if len(encode(proof)) > MAX_PROOF or proof.get('schema') != SCHEMA or proof.get('controller') != CONTROLLER:
        raise ValueError('Recovery proof contract or budget differs')
    runtime=checkpoint.get('strategy_sha')
    if checkpoint.get('handoff_mode') != MODE or runtime not in REVIEWED_NATIVES:
        raise ValueError('Recovery producer/mode differs')
    controller = reviewed_controller_identity(checkpoint)
    if controller != proof.get('controller_identity') or controller.get('revision') != CONTROLLER:
        raise ValueError('Recovery controller identity differs')
    target = _day(proof['target']); parent = proof['parent']; formal = proof['formal']
    if runtime==DEC10_FORMAL_PRODUCER and (target not in (DEC10_R,DEC10_NEXT_SESSION)
            or proof.get('rebalance_sessions')!=[DEC10_R]):
        raise ValueError('B703 recovery proof must certify the original Dec 10 period and its exact delivery window')
    stamp = datetime.fromisoformat(proof['verified_at'])
    now = datetime.now(timezone.utc)
    close = datetime.fromisoformat(target + 'T15:00:00+08:00')
    current_close = datetime.fromisoformat(_day(checkpoint['as_of_date']) + 'T15:00:00+08:00')
    if stamp.tzinfo is None or not close <= stamp <= now or current_close > now:
        raise ValueError('Recovery source clock is future or predates its actual close')
    if proof.get('historical_rewrite') is not False or proof.get('SMTP') is not False:
        raise ValueError('Recovery proof does not preserve no-rewrite/no-send boundaries')
    parent_checkpoint = _unblob(parent['checkpoint'])
    formal_checkpoint = _unblob(formal['checkpoint'])
    current_doc = json.loads(parent_checkpoint)
    if runtime==DEC10_FORMAL_PRODUCER and current_doc.get('as_of_date')!='2026-12-09':
        raise ValueError('B703 recovery proof requires the confirmed Dec 9 parent')
    candidate = json.loads(formal_checkpoint)
    old_payload = {key: _unblob(parent[key]) for key in ROLES}
    formal_payload = {key: _unblob(formal[key]) for key in ROLES}
    old_period, old_rows, _ = _package(current_doc, old_payload)
    new_period, new_rows, formal_states = _package(candidate, formal_payload)
    _, actual_rows, actual_states = _package(checkpoint, payload_bytes)
    if current_doc.get('period_status', 'current') != 'current' or current_doc['as_of_date'] >= target:
        raise ValueError('Recovery parent must be an earlier confirmed current checkpoint')
    if old_period.get('next_rebalance_date', '') <= current_doc['as_of_date']:
        raise ValueError('Recovery parent is an overdue reference period')
    if current_doc.get('strategy_sha') not in (CORE, *REVIEWED_NATIVES, '1634a27c5a609a46ab35fc29ca2c65b94182671b', '14e9a9fa6f0487f1d5547598435089c43f2f9fd1'):
        raise ValueError('Recovery parent producer differs')
    if candidate.get('strategy_sha') != runtime or candidate.get('bootstrap_source') not in (BOOTSTRAP, 'existing_formal_exports') or candidate['as_of_date'] != target:
        raise ValueError('Recovery formal candidate identity differs')
    if candidate.get('bootstrap_source') == BOOTSTRAP and candidate.get('bootstrap_controller') != CONTROLLER:
        raise ValueError('Recovery formal bootstrap controller differs')
    if checkpoint.get('handoff_from') != old_period['package_id']:
        raise ValueError('Recovery parent period lineage differs')
    calendar = proof['calendar_sessions']
    if not isinstance(calendar, list) or calendar != sorted(set(calendar)) or any(_day(d) != d for d in calendar):
        raise ValueError('Recovery calendar is ambiguous')
    suffix = [day for day in calendar if current_doc['as_of_date'] < day <= target]
    if not suffix or suffix != [row['date'] for row in new_rows[len(old_rows):]] or current_doc['next_trade_date'] != suffix[0]:
        raise ValueError('Recovery cannot skip or invent an exchange session')
    rebalances = [day for day in _rebalances(calendar) if current_doc['as_of_date'] < day <= target]
    if proof['sessions'] != suffix or proof['rebalance_sessions'] != rebalances:
        raise ValueError('Recovery native session/period order differs')
    descendant_days = [day for day in calendar if target < day <= checkpoint['as_of_date']]
    if (checkpoint['as_of_date'] not in calendar
            or descendant_days != [row['date'] for row in actual_rows[len(new_rows):]]
            or checkpoint.get('next_trade_date') != next((day for day in calendar if day > checkpoint['as_of_date']), None)):
        raise ValueError('Recovery daily descendant skips a session or has a false next-session clock')
    expected_phase = 'awaiting_handoff' if period['next_rebalance_date'] <= checkpoint['as_of_date'] else 'current'
    if checkpoint.get('period_status', 'current') != expected_phase:
        raise ValueError('Recovery daily descendant has a false current/reference phase')
    if rebalances and (old_period['anchor_day'] >= rebalances[0] or new_period['anchor_day'] != rebalances[-1]):
        raise ValueError('Recovery does not cover every missing native period')
    if not rebalances and any(new_period.get(key) != old_period.get(key) for key in ('anchor_day', 'effective_from', 'effective_members', 'target_members', 'rebalance_events')):
        raise ValueError('No-rebalance recovery changed its executed period')
    records = {row['date']: row for row in proof['precision_records']}
    if len(records) != len(proof['precision_records']):
        raise ValueError('Recovery precision witness duplicate')
    manifest_raw = _unblob(formal['manifest'])
    recovered_turnover = formal_payload['turnover']
    if DEC11_PREFIX_REVIEW in proof:
        review, derived, recovered_turnover = _dec11_prefix_review(
            target, parent_checkpoint, old_payload['history'], formal_checkpoint, formal_payload['history'],
            manifest_raw, old_payload['turnover'], formal_payload['turnover'], old_rows, new_rows)
        if proof[DEC11_PREFIX_REVIEW] != review or proof['precision_records'] or proof['used_precision_dates']:
            raise ValueError('Recovery Dec 11 exact prefix review facts differ')
    else:
        used = _compare_prefix(old_rows, new_rows, records)
        if sorted(used) != proof['used_precision_dates']:
            raise ValueError('Recovery precision witness use differs')
        derived = _append(old_payload['history'], new_rows[len(old_rows):])
    if (sha(derived) != proof['recovered_history_sha256'] or proof['recovered_history_bytes'] != len(derived)
            or not payload_bytes['history'].startswith(derived) or checkpoint['as_of_date'] < target):
        raise ValueError('Recovery changed its earned history prefix')
    if [row['date'] for row in actual_rows[:len(new_rows)]] != [row['date'] for row in new_rows]:
        raise ValueError('Recovery descendant removed recovered sessions')
    if period.get(BRIDGE) != old_period.get(BRIDGE):
        raise ValueError('Recovery discarded or rewrote its original precision bridge')
    expected_period = {key: value for key, value in new_period.items() if key != BRIDGE}
    actual_period = {key: value for key, value in period.items() if key not in (KEY, BRIDGE)}
    if actual_period != expected_period:
        raise ValueError('Recovery changed the formal executed-member period')
    old_events, new_events = _semantic_events(old_payload['turnover']), _semantic_events(recovered_turnover)
    old_day = current_doc['as_of_date']
    _preserved_turnover(old_events, new_events, old_day, calendar)
    actual_new_r = sorted({row['rebalance_date'] for row in new_events if old_day < row['rebalance_date'] <= target})
    if actual_new_r != rebalances or any(row['rebalance_date'] > target for row in new_events):
        raise ValueError('Recovery formal turnover omits a native period')
    if payload_bytes['turnover'] != recovered_turnover:
        raise ValueError('Recovery current turnover differs from its verified source')
    manifest = json.loads(manifest_raw)
    if (manifest.get('ok') is not True or manifest.get('status') != 'complete'
            or manifest.get('scope') != 'whole_workspace_delivery' or manifest.get('expected_date') != target or manifest.get('release_sha') != runtime
            or new_period['source_manifest_sha256'] != sha(manifest_raw)):
        raise ValueError('Recovery formal whole-delivery proof differs')
    hashes = {**manifest['inputs'], **manifest['artifacts']}
    exports = {name: _unblob(spec) for name, spec in formal['exports'].items()}
    if set(exports) != set(EXPORTS.values()):
        raise ValueError('Recovery formal export closure differs')
    for name, raw in exports.items():
        if (new_period['source_files'].get(name) != sha(raw)
                or hashes.get(name) not in (sha(raw), sha(raw.replace(b'\r\n', b'\n')))):
            raise ValueError('Recovery formal export source binding differs')
    member_rows = _rows(exports[EXPORTS['members']])
    anchors = sorted({_day(row['rebalance_date'][:10]) for row in member_rows if row['rebalance_date'][:10] <= target})
    if not anchors:
        raise ValueError('Recovery formal member source lacks its last real period')
    last_r = anchors[-1]
    future = next((day for day in calendar if day > target), None)
    future_r = next((day for day in _rebalances(calendar) if day > target), None)
    first_return = next((day for day in calendar if day > last_r), None)
    if (last_r not in _rebalances(calendar) or new_period['anchor_day'] != last_r
            or new_period['member_as_of'] != last_r or new_period['effective_from'] != first_return
            or new_period['next_rebalance_date'] != future_r or candidate['next_trade_date'] != future):
        raise ValueError('Recovery formal period clocks differ from original calendar')
    targets = [row for row in member_rows if row['rebalance_date'][:10] == last_r]
    if targets != new_period['target_members'] or len(targets) != 100 or len({row['symbol'] for row in targets}) != 100:
        raise ValueError('Recovery formal target member source differs')
    effective = sorted(_rows(exports[EXPORTS['effective']]), key=lambda row: int(row['rank']))
    names = {row['symbol'].zfill(6): row.get('name', '') for row in member_rows}
    actual_members = [dict(rank=int(row['rank']), symbol=row['symbol'].zfill(6), name=names.get(row['symbol'].zfill(6), ''), target_weight=.01) for row in effective]
    if (len(effective) != 100 or actual_members != new_period['effective_members']
            or any(row['as_of_date'][:10] > target for row in effective)):
        raise ValueError('Recovery executed members differ from formal effective source')
    events = [copy.deepcopy(row) for row in _rows(exports[EXPORTS['turnover']]) if row['rebalance_date'][:10] == last_r]
    for event in events:
        if (event.get('execution_timing') != 'close' or event.get('execution_date', '')[:10] != last_r
                or event.get('effective_date', '')[:10] != last_r):
            raise ValueError('Recovery formal event changes native close timing')
        if not event.get('return_start_date'):
            event.update(derived_return_start_date=first_return, return_start_date_source='independent_calendar_next_session_after_native_close')
        elif event['return_start_date'][:10] != first_return:
            raise ValueError('Recovery formal event first-return date differs')
    if not events or events != new_period['rebalance_events'] or new_period['package_id'] != sha(encode(dict(seed_date=last_r, members=actual_members, events=events))):
        raise ValueError('Recovery original period event/package identity differs')
    panel = {row['date'][:10]: row for row in _rows(exports[PANEL])}
    proxy = _rows(exports[EXPORTS['proxy']])
    if len(proxy) != len(new_rows) or any(row['date'][:10] != h['date'] or _number(row['close']) != _number(h['microcap'])
        or _number(panel[h['date']]['1.000852']) != _number(h['hedge']) for row, h in zip(proxy, new_rows)):
        raise ValueError('Recovery formal history is not its original index/panel')
    derived_state_raw = _unblob(proof['derived_state'])
    derived_states = json.loads(derived_state_raw)['versions']
    native_csv = proof['native_signal_csv']
    if set(native_csv) != set(VERSIONS):
        raise ValueError('Recovery native calculation CSV closure differs')
    from microcap_member_report_contract import _typed_csv_value
    import pandas as pd
    for version in VERSIONS:
        values = _rows(exports[EXPORTS[version]])
        if len(values) != 1 or values[0] != formal_states[version]:
            raise ValueError('Recovery formal version state differs from original CSV')
        for key in ('current_holding', 'next_holding', 'strategy_revision'):
            if str(derived_states[version].get(key)) != str(formal_states[version].get(key)):
                raise ValueError('Recovery native model state is not equivalent')
        calculated_rows = _rows(_unblob(native_csv[version]))
        if len(calculated_rows) != 1 or set(calculated_rows[0]) != set(derived_states[version]):
            raise ValueError('Recovery native calculated CSV/JSON full fields differ')
        typed = {key: _typed_csv_value(calculated_rows[0][key], value, key) for key, value in derived_states[version].items()}
        canonical = json.loads(pd.Series(typed).to_json(date_format='iso', force_ascii=False))
        if canonical != derived_states[version]:
            changed = [key for key in canonical if canonical[key] != derived_states[version].get(key)]
            raise ValueError('Recovery native calculated CSV/JSON full values differ: ' + version + ':' + ','.join(changed))
    if checkpoint['as_of_date'] == target and payload_bytes['version_state'] != derived_state_raw:
        raise ValueError('Recovery native derived state changed')
    return dict(target=target, parent=current_doc['as_of_date'], sessions=suffix, rebalance_sessions=rebalances)


def build(root, current_checkpoint, candidate_path, target, out, hedge_precision_witness=None, *,
          exact_dec11_prefix_review=False):
    if exact_dec11_prefix_review and hedge_precision_witness is not None:
        raise ValueError('The Dec 11 exact prefix review and the ordinary precision witness are mutually exclusive')
    root = Path(root).resolve(); out = Path(out).resolve(); target = _day(target)
    _runtime(root)
    _latest(root, target)
    h, daily, _, _, precision = _native(root)
    current, old_payload = _read_package(Path(current_checkpoint), h)
    candidate, candidate_payload = _read_package(Path(candidate_path), h)
    validate_recovery_payload(current, old_payload)
    old_period, old_rows, _ = _package(current, old_payload)
    formal_period, formal_rows, formal_states = _package(candidate, candidate_payload)
    precision.checked_bridge(old_period, old_payload['history'], current['as_of_date'], version_state_raw=old_payload['version_state'])
    manifest_raw, exports = _formal(root, target)
    if formal_period['source_manifest_sha256'] != sha(manifest_raw):
        raise ValueError('Recovery formal candidate does not bind current complete manifest')
    for name, expected in formal_period['source_files'].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or sha(path.read_bytes()) != expected:
            raise ValueError('Recovery formal candidate source changed: ' + name)
    calendar = _calendar(root, target)
    records = {item['date']: copy.deepcopy(item) for item in old_period.get(BRIDGE, {}).get('records', [])}
    if hedge_precision_witness is not None:
        witness = json.loads(Path(hedge_precision_witness).read_bytes())
        if (witness.get('schema') != 'member_hedge_precision_witness_v1'
                or witness.get('current_checkpoint_sha256') != sha(Path(current_checkpoint).read_bytes())
                or witness.get('candidate_checkpoint_sha256') != sha(Path(candidate_path).read_bytes())):
            raise ValueError('Recovery precision witness binds another pair')
        for item in witness['records']:
            day, _, _ = precision.checked_record(item)
            precision._formal_binding(item, formal_period)
            if day in records and records[day] != item:
                raise ValueError('Recovery precision witness revises an existing source')
            records[day] = item
    parent_checkpoint = Path(current_checkpoint).read_bytes()
    formal_checkpoint = Path(candidate_path).read_bytes()
    recovered_turnover = candidate_payload['turnover']
    if exact_dec11_prefix_review:
        review, history, recovered_turnover = _dec11_prefix_review(
            target, parent_checkpoint, old_payload['history'], formal_checkpoint, candidate_payload['history'],
            manifest_raw, old_payload['turnover'], candidate_payload['turnover'], old_rows, formal_rows)
        used = set()
    else:
        used = _compare_prefix(old_rows, formal_rows, records)
        history = _append(old_payload['history'], formal_rows[len(old_rows):])
    import pandas as pd
    frame = pd.read_csv(io.BytesIO(history)).set_index('date'); frame.index = pd.to_datetime(frame.index)
    turnover = pd.read_csv(io.BytesIO(recovered_turnover))
    old_frame = pd.read_csv(io.BytesIO(old_payload['history'])).set_index('date'); old_frame.index = pd.to_datetime(old_frame.index)
    old_turnover = pd.read_csv(io.BytesIO(old_payload['turnover']))
    old_states = json.loads(old_payload['version_state'])['versions']
    states = {}; native_csv = {}
    for version, module in daily.native_modules().items():
        previous, _ = daily.calculate_native(version, module, old_frame, old_turnover)
        for key in ('current_holding', 'next_holding', 'strategy_revision'):
            if str(previous.iloc[0].get(key)) != str(old_states[version].get(key)):
                raise ValueError('Recovery parent model state does not match its earned history: ' + version)
        computed, _ = daily.calculate_native(version, module, frame, turnover)
        row = computed.iloc[0].to_dict()
        state = daily.clean(row)
        for key in ('current_holding', 'next_holding', 'strategy_revision'):
            if str(state.get(key)) != str(formal_states[version].get(key)):
                raise ValueError('Recovery changes the formal native model state: ' + version)
        # Context flags belong to the independently passed full-D export. Math
        # fields come from the unchanged native calculation on earned history.
        for key in ('official_close_confirmed_signal', 'signal_timing'):
            if key in formal_states[version]:
                row[key] = formal_states[version][key]
        computed = pd.DataFrame([row])
        state = daily.clean(row)
        # Native JSON uses ISO midnight for Timestamp dates, while DataFrame
        # CSV defaults to YYYY-MM-DD. Publish the JSON's exact date spelling;
        # the session itself is independently fixed to D above.
        if str(row['date'])[:10] != str(state['date'])[:10] or str(state['date'])[:10] != target:
            raise ValueError('Recovery native calculation has another session')
        computed['date'] = state['date']
        native_csv[version] = _blob(computed.to_csv(index=False).encode('utf-8'))
        states[version] = state
    state_raw = encode(dict(schema='member_version_state_v1', versions=states))
    identity = dict(revision=CONTROLLER, source_sha256=sha(Path(__file__).read_bytes().replace(b'\r\n', b'\n')))
    proof = dict(schema=SCHEMA, controller=CONTROLLER, controller_identity=identity, target=target,
        calendar_sessions=calendar, sessions=[d for d in calendar if current['as_of_date'] < d <= target],
        rebalance_sessions=[d for d in _rebalances(calendar) if current['as_of_date'] < d <= target],
        parent=dict(checkpoint=_blob(parent_checkpoint), **{k: _blob(v) for k, v in old_payload.items()}),
        formal=dict(checkpoint=_blob(formal_checkpoint), manifest=_blob(manifest_raw),
                    exports={name: _blob(raw) for name, raw in exports.items()}, **{k: _blob(v) for k, v in candidate_payload.items()}),
        precision_records=[records[d] for d in sorted(used)], used_precision_dates=sorted(used),
        recovered_history_sha256=sha(history), recovered_history_bytes=len(history), derived_state=_blob(state_raw), native_signal_csv=native_csv,
        verified_at=datetime.now(timezone.utc).isoformat(), historical_rewrite=False, SMTP=False)
    if exact_dec11_prefix_review:
        proof[DEC11_PREFIX_REVIEW] = review
    if len(encode(proof)) > MAX_PROOF:
        raise ValueError('Recovery proof exceeds its explicit small-checkpoint budget')
    period = copy.deepcopy(formal_period)
    if BRIDGE in old_period:
        period[BRIDGE] = copy.deepcopy(old_period[BRIDGE])
    period[KEY] = proof
    payload = dict(candidate_payload, period=encode(period), history=history, turnover=recovered_turnover, version_state=state_raw)
    metadata = dict(as_of_date=target, next_trade_date=candidate['next_trade_date'], strategy_sha=candidate['strategy_sha'],
        period_status='current', handoff_mode=MODE, handoff_from=old_period['package_id'], recovery_controller=identity)
    names = dict(period='period.json', history='history.csv', turnover='turnover.csv', version_state='version_state.json', prices='member_prices.json')
    precheck = dict(schema='member_daily_checkpoint_v1', **metadata, **{k: dict(path=names[k], sha256=sha(v)) for k, v in payload.items()})
    validate_recovery_payload(precheck, payload)
    _latest(root, target)
    result = h._write_package(out, {k: (names[k], v) for k, v in payload.items()}, metadata)
    h.verify(out / 'checkpoint.json')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('bootstrap', 'recover'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--current-checkpoint', type=Path)
    parser.add_argument('--candidate', type=Path)
    precision = parser.add_mutually_exclusive_group()
    precision.add_argument('--hedge-precision-witness', type=Path)
    precision.add_argument('--exact-dec11-prefix-review', action='store_true')
    args = parser.parse_args(argv)
    if args.action == 'bootstrap':
        if args.exact_dec11_prefix_review:
            parser.error('--exact-dec11-prefix-review only applies to recover')
        result = bootstrap_formal_candidate(args.root, args.target, args.out)
    else:
        if args.current_checkpoint is None or args.candidate is None:
            parser.error('recover needs --current-checkpoint and --candidate')
        result = build(args.root, args.current_checkpoint, args.candidate, args.target, args.out, args.hedge_precision_witness,
                       exact_dec11_prefix_review=args.exact_dec11_prefix_review)
    print(json.dumps({k: v for k, v in result.items() if k != '_directory'}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
