"""Classify saved read-only IC or IM retry evidence without fetching or combining signals."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re


BEIJING = timezone(timedelta(hours=8))
WINDOW_END = time(15)
SHA256 = re.compile(r'[0-9a-f]{64}')


def day(value):
    if type(value) is date:
        return value
    if isinstance(value, str):
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    raise ValueError('Expected a canonical exchange session date')


def shanghai(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Retry time must include its time zone')
    return stamp.astimezone(BEIJING)


def classify(result, hashes, product, market_date):
    market_date = day(market_date)
    if (result.get('schema') != 'icim_single_product_retry_v1' or product not in ('IC', 'IM')
            or result.get('product') != product or result.get('requested_products') != [product]
            or day(result.get('market_date')) != market_date):
        raise ValueError('Retry evidence belongs to a different product or session')
    start, end = (shanghai(result[field]) for field in ('started_at', 'completed_at'))
    slot = time(14, 45 if market_date >= date(2026, 12, 22) else 15)
    if (start.date() != market_date or end.date() != market_date
            or not slot <= start.time() <= end.time() < WINDOW_END):
        raise ValueError('Retry occurred outside the original intraday session')
    before = hashes.get('before')
    anchor = result.get('ledger_before')
    if (result.get('persist_confirmed') is not False or result.get('ledger_hashes_unchanged') is not True
            or not isinstance(before, dict) or not before or before != hashes.get('after')
            or any(not SHA256.fullmatch(str(value)) for value in before.values())
            or not isinstance(anchor, dict) or anchor != result.get('ledger_after')
            or not SHA256.fullmatch(str(anchor.get('digest', ''))) or day(anchor.get('verified_day')) >= market_date):
        raise ValueError('Read-only ledger integrity could not be verified')
    signal = result.get('signal')
    complete = False
    if signal:
        if (not isinstance(signal, dict) or signal.get('product') != product
                or result.get('observed_products') != [product] or day(signal.get('market_date')) != market_date
                or signal.get('mode') != 'intraday' or day(signal.get('state_anchor_day')) != day(anchor['verified_day'])
                or signal.get('close_confirmed') is not False or signal.get('persistence_eligible') is not False):
            raise ValueError('Saved signal does not match the dated read-only retry')
        complete = signal.get('signal_complete') is True
    return dict(schema='icim_component_retry_classification_v1', product=product, market_date=market_date.isoformat(),
                status='complete_intraday_product_signal' if complete else 'component_unconfirmed',
                signal_complete=complete, pair_status='partial', close_confirmed=False,
                persistence_eligible=False, ledger_hashes_unchanged=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--result', type=Path, required=True)
    parser.add_argument('--ledger-hashes', type=Path, required=True)
    parser.add_argument('--product', choices=('IC', 'IM'), required=True)
    parser.add_argument('--market-date', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    raw, hashes = args.result.read_bytes(), args.ledger_hashes.read_bytes()
    try:
        value = classify(json.loads(raw), json.loads(hashes), args.product, args.market_date)
        value.update(source_result=str(args.result.resolve()), source_result_sha256=hashlib.sha256(raw).hexdigest(),
                     ledger_hashes=str(args.ledger_hashes.resolve()), ledger_hashes_sha256=hashlib.sha256(hashes).hexdigest())
        with args.out.open('x', encoding='utf-8') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write('\n')
    except (ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(value, ensure_ascii=False))
    return int(not value['signal_complete'])


if __name__ == '__main__':
    raise SystemExit(main())
