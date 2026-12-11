"""Identity of the original dated Dec 10 source-only recovery."""
import json
from pathlib import Path

DATE = '2026-12-10'
NEXT_SESSION = '2026-12-11'
KEY_PREFIX = 'microcap-recovery-v1-'
DISPATCH_KEY = KEY_PREFIX + DATE
CONSUMER = 'b70362d7152eae656a599950226c62ec26e06522'
PRODUCER = '7d6f253505e70be70b2b90bffe007d33bf089168'
PRODUCER_PROFILE_SHA = 'a79939781a6573bbca021635d8c74668750913266ca569b314ed9a35ff32e767'


def require_request(*, task, dispatch_key, target, consumer, producer):
    if (target not in (DATE, NEXT_SESSION)
            or (task, dispatch_key, consumer, producer) != (
                'rebalance_recovery', KEY_PREFIX + target, CONSUMER, PRODUCER,
            )):
        raise ValueError('Dec 10 source recovery requires its exact task, date, key and native roles')


def require_plan(path, target):
    if path is None:
        raise ValueError('Dec 10 source recovery requires the original native recovery plan')
    plan = json.loads(Path(path).read_bytes())
    if (plan.get('schema') != 'microcap_scoped_recovery_plan_v1'
            or plan.get('run') is not True
            or plan.get('scheduled_task') != 'rebalance_recovery'
            or plan.get('action') != 'rebalance_forward'
            or any(plan.get(field) != target for field in ('target', 'delivery_date', 'latest_completed_session'))
            or plan.get('consumer_sha') != CONSUMER
            or plan.get('recovery_R') != DATE or plan.get('required_rebalance_dates') != [DATE]
            or plan.get('recovery_next_session') != NEXT_SESSION
            or plan.get('parent_not_after_date') != '2026-12-09'):
        raise ValueError('Dec 10 source recovery plan differs from the original native date and parent')
