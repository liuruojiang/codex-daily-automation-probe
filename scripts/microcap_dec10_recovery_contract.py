"""Identity of the original dated Dec 10 source-only recovery."""
import json
from pathlib import Path

DATE = '2026-12-10'
NEXT_SESSION = '2026-12-11'
KEY_PREFIX = 'microcap-recovery-v1-'
DISPATCH_KEY = KEY_PREFIX + DATE
CONSUMER = '5264e467ff211d1d09e177bf57a79d67ac5ea5d9'
PRODUCER = 'b0e8b550c42b1c0ff4a0dacbeca9d74df8dbad4a'
PRODUCER_PROFILE_SHA = '4da9307aed17a4f02cd8e881e7d4ee62890b5984fd572a04ea09a7014626bd74'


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
