"""Run the deployed Worker module against isolated GitHub transport counterexamples."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "cloudflare-workers/microcap-post-close-trigger/worker.js"
NODE = shutil.which("node")

HARNESS = r"""
import fs from 'node:fs';
const scenario = JSON.parse(process.argv[1]);
globalThis.setTimeout = (callback) => { callback(); return 1; };
const calls = [];
const reads = [];
globalThis.fetch = async (url, options) => {
  if (options.method !== 'POST') {
    reads.push(url);
    const sent = calls[0];
    const stamp = scenario.scheduledTime || Date.parse('2026-11-06T01:00:00Z');
    const family = sent?.url.includes('/etf-allocation-digest.yml/') ? 'etf' :
      sent?.url.includes('/ic-im-v1-4-daily-digest.yml/') ? 'icim' : 'microcap';
    const run = sent && {display_title: family + '-dispatch:' + sent.body.inputs.dispatch_key,
      head_branch: 'main', event: 'workflow_dispatch',
      path: '.github/workflows/' + sent.url.split('/').at(-2),
      created_at: new Date(stamp).toISOString(),
      repository: {full_name: 'liuruojiang/codex-daily-automation-probe'},
      ...scenario.lookupMutation};
    return {ok: true, status: 200,
      json: async () => ({workflow_runs: scenario.acceptThenLose || scenario.acceptedHttpError ? [run] : []})};
  }
  calls.push({url, body: JSON.parse(options.body)});
  if (scenario.networkError || scenario.acceptThenLose) throw new Error('isolated connection failure');
  const status = calls.length < (scenario.succeedOn || 100) ? scenario.status : 204;
  return {ok: status === 204, status,
    text: async () => {
      if (scenario.bodyError) throw new Error('isolated response body failure');
      return 'isolated response';
    }};
};
const worker = (await import('data:text/javascript;base64,' +
  fs.readFileSync(process.argv[2]).toString('base64'))).default;
const work = [];
let error = '';
try {
  await worker.scheduled({cron: scenario.cron, scheduledTime: scenario.scheduledTime || Date.parse('2026-11-06T01:00:00Z')},
    scenario.missingToken ? {} : {GITHUB_TOKEN: 'isolated-test-only', MEMBER_DAILY_ENABLED: scenario.memberDaily ? 'true' : 'false',
      ICIM_PREOPEN_ENABLED: scenario.icimPreopen ? 'true' : 'false'},
    {waitUntil: promise => work.push(promise)});
  await Promise.all(work);
} catch (failure) { error = String(failure.message); }
console.log('RESULT ' + JSON.stringify({calls, reads, error}));
"""


def execute(**scenario):
    assert NODE, "Node is required for the actual Worker transport audit"
    scenario.setdefault("cron", "0 8 * * MON-FRI")
    result = subprocess.run([NODE, "--input-type=module", "-e", HARNESS,
                             json.dumps(scenario), str(WORKER)],
                            capture_output=True, text=True, timeout=8, check=True)
    line = next(line for line in result.stdout.splitlines() if line.startswith("RESULT "))
    return json.loads(line[7:])


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
@pytest.mark.parametrize("body_error", [False, True])
def test_permanent_http_failure_is_not_retried(status, body_error):
    result = execute(status=status, bodyError=body_error)
    assert len(result["calls"]) == 1
    assert f"({status})" in result["error"]


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_retryable_http_failure_has_three_attempt_limit(status):
    result = execute(status=status)
    assert len(result["calls"]) == 3
    assert f"({status})" in result["error"]


def test_connection_failure_is_bounded():
    result = execute(networkError=True)
    assert len(result["calls"]) == 1
    assert "connection failure" in result["error"]
    assert 'acceptance unknown' in result['error']


def test_streaming_retryable_http_failure_retains_status_and_budget():
    result = execute(status=503, bodyError=True)
    assert len(result["calls"]) == 3
    assert "(503)" in result["error"]


@pytest.mark.parametrize("cron,workflow", [
    ("0 8 * * MON-FRI", "microcap-realtime-digest.yml"),
    ("0 12 * * MON-FRI", "ic-im-v1-4-daily-digest.yml"),
])
def test_each_cron_dispatches_only_its_own_close_confirmed_workflow(cron, workflow):
    result = execute(cron=cron, succeedOn=1)
    assert not result["error"]
    assert len(result["calls"]) == 1
    assert all(call["url"].endswith(f"/{workflow}/dispatches") for call in result["calls"])
    inputs = {"correction": False, "external_schedule": True, "publication_mode": "close_confirmed"}
    if workflow == "ic-im-v1-4-daily-digest.yml":
        inputs["dispatch_key"] = "icim-close-2026-11-06"
    assert result["calls"][0]["body"] == {"ref": "main", "inputs": inputs}


def test_missing_credential_never_sends():
    result = execute(missingToken=True)
    assert result["calls"] == []
    assert "Missing GITHUB_TOKEN" in result["error"]


def test_preopen_uses_distinct_dated_key_and_keeps_the_other_0900_routes():
    result = execute(cron="0 1 * * *", succeedOn=1, icimPreopen=True, memberDaily=True)
    calls = {c["url"].split("/")[-2]: c["body"]["inputs"] for c in result["calls"]}
    assert not result["error"] and len(calls) == 3
    assert calls["ic-im-v1-4-daily-digest.yml"] == {"preopen": True, "dispatch_key": "icim-preopen-2026-11-06"}
    assert calls["microcap-member-maintenance.yml"]["task"] == "maintenance"
    assert calls["ai-hot-digest.yml"] == {"send_email": True}


@pytest.mark.parametrize("cron", ["0 9 * * MON-FRI", "30 21 * * *"])
def test_unknown_cron_never_sends(cron):
    result = execute(cron=cron)
    assert result["calls"] == []
    assert "Unexpected cron" in result["error"]


def test_actual_config_keeps_existing_clocks_and_groups_late_portfolio_checks():
    config = json.loads((WORKER.parent / "wrangler.jsonc").read_text(encoding="utf-8"))
    assert config["name"] == "china-post-close-digests"
    assert len(config["triggers"]["crons"]) == 4
    assert set(config["triggers"]["crons"]) == {
        "0 8,12 * * MON-FRI", "30,40,50 9,10,11,12,13 * * MON-FRI",
        "*/5 * * * *",
        "0,5,10,15,20,25,40,45,55 1,2,3,6,7,12,13,14 * * MON-FRI",
    }
    assert config["vars"]["SUBA_ENABLED"] == "true"
    assert config["vars"]["PORTFOLIO_ENABLED"] == "true"
    assert config["workers_dev"] is False and config["preview_urls"] is False
    assert {
        "name": "icim-legulegu-daily",
        "binding": "ICIM_LEGULEGU_DAILY",
        "class_name": "IcimLeguleguDaily",
    } in config["workflows"]


def test_a_share_and_fix12_worker_transport_regressions():
    assert NODE, "Node is required for the A-share and FIX12 Worker transport audit"
    subprocess.run([NODE, "--test", str(WORKER.with_name("worker.test.mjs")),
                    str(WORKER.with_name("icim-nav-continuation.test.mjs")),
                    str(WORKER.with_name("task-clock.test.mjs")),
                    str(WORKER.with_name("task-clock-audit.test.mjs")),
                    str(WORKER.with_name("task-clock-recovery.test.mjs"))],
                   capture_output=True, encoding="utf-8", timeout=15, check=True)


@pytest.mark.parametrize('cron', ['10 7 * * MON-FRI'])
def test_unactivated_new_maintenance_crons_do_not_dispatch(cron):
    assert execute(cron=cron)['calls'] == []


@pytest.mark.parametrize('cron,workflow,inputs', [
    ('10 7 * * MON-FRI', 'microcap-member-maintenance.yml', {'task': 'rebalance'}),
    ('0 8 * * MON-FRI', 'microcap-member-daily.yml', {'validation_only': False, 'external_schedule': True, 'publication_mode': 'close_confirmed'}),
    ('0 12 * * MON-FRI', 'ic-im-v1-4-daily-digest.yml', {'correction': False, 'external_schedule': True, 'publication_mode': 'close_confirmed'}),
])
def test_activated_split_dispatches_exactly_one_workflow(cron, workflow, inputs):
    value=execute(cron=cron,memberDaily=True,succeedOn=1)
    assert not value['error'] and len(value['calls']) == 1
    assert value['calls'][0]['url'].endswith('/'+workflow+'/dispatches')
    if workflow.startswith('microcap-member-'):
        inputs = {**inputs, 'dispatch_key': 'microcap-'+inputs.get('task','daily')+'-20261106T010000000Z'}
    if workflow.startswith('ic-im-'):
        inputs = {**inputs, 'dispatch_key': 'icim-close-2026-11-06'}
    assert value['calls'][0]['body']=={'ref':'main','inputs':inputs}


@pytest.mark.parametrize("cron,workflow", [
    ("30 23 * * *", "etf-allocation-digest.yml"),
    ("0 1 * * *", "ai-hot-digest.yml"),
])
def test_daily_digests_receive_only_their_supported_inputs(cron, workflow):
    result = execute(cron=cron, succeedOn=1)
    assert not result["error"]
    assert len(result["calls"]) == 1
    call = result["calls"][0]
    assert call["url"].endswith(f"/{workflow}/dispatches")
    inputs = {"send_email": True}
    if workflow == "etf-allocation-digest.yml":
        inputs["dispatch_key"] = "etf-2026-11-06"
    assert call["body"] == {"ref": "main", "inputs": inputs}


@pytest.mark.parametrize("scenario", [{"acceptThenLose": True}, {"status": 502, "acceptedHttpError": True}])
def test_etf_recovers_the_exact_accepted_beijing_slot_without_another_dispatch(scenario):
    value = execute(cron="30 23 * * *", scheduledTime=1796513400000, **scenario)
    assert len(value["calls"]) == len(value["reads"]) == 1
    assert value["calls"][0]["body"]["inputs"] == {"send_email": True, "dispatch_key": "etf-2026-12-06"}
    assert "/etf-allocation-digest.yml/runs?" in value["reads"][0]
    assert not value["error"]


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504])
def test_etf_does_not_repeat_an_ambiguous_dispatch_without_exact_slot_evidence(status):
    value = execute(cron="30 23 * * *", status=status, acceptedHttpError=True,
                    lookupMutation={"display_title": "etf-dispatch:etf-2026-11-05"})
    assert len(value["calls"]) == 1 and len(value["reads"]) == 3
    assert "acceptance unknown" in value["error"]


@pytest.mark.parametrize('stamp,count', [('2026-11-06T01:00:00Z',2),('2026-11-07T01:00:00Z',1)])
def test_maintenance_reuses_nine_am_trigger_without_changing_ai_digest(stamp,count):
    value=execute(cron='0 1 * * *',memberDaily=True,scheduledTime=stamp,succeedOn=1)
    assert not value['error'] and len(value['calls'])==count
    assert value['calls'][-1]['url'].endswith('/ai-hot-digest.yml/dispatches')
    if count==2:
        assert value['calls'][0]['body']['inputs']=={'task':'maintenance','dispatch_key':'microcap-maintenance-20261106T010000000Z'}


@pytest.mark.parametrize('cron', ['0 8 * * MON-FRI','10 7 * * MON-FRI','0 1 * * *'])
def test_accepted_post_with_lost_reply_is_reconciled_without_another_dispatch(cron):
    value = execute(cron=cron, memberDaily=True, acceptThenLose=True)
    # The 09:00 cron independently dispatches AI Hot as before. Check only the
    # microcap POST and its exact read; no real HTTP or SMTP exists in this test.
    microcap = [item for item in value['calls'] if 'microcap-' in item['url']]
    assert len(microcap) == 1
    assert len(value['reads']) == 1
    if cron != '0 1 * * *':
        assert not value['error']
    assert microcap[0]['body']['inputs']['dispatch_key'].startswith('microcap-')


@pytest.mark.parametrize('status', [408,500,502,503,504])
def test_ambiguous_microcap_http_acceptance_never_repeats_the_post(status):
    missing = execute(memberDaily=True, status=status)
    assert len(missing['calls']) == 1 and len(missing['reads']) == 3
    assert 'acceptance unknown' in missing['error']
    accepted = execute(memberDaily=True, status=status, acceptedHttpError=True)
    assert len(accepted['calls']) == 1 and len(accepted['reads']) == 1
    assert not accepted['error']


@pytest.mark.parametrize("scenario", [
    {"status": 503, "acceptedHttpError": True, "succeedOn": 2},
    {"acceptThenLose": True},
])
def test_icim_reconciles_original_accepted_post_without_a_second_request(scenario):
    value = execute(cron="0 12 * * MON-FRI", scheduledTime=1795694400000, **scenario)
    assert len(value["calls"]) == len(value["reads"]) == 1
    assert value["calls"][0]["body"]["inputs"]["dispatch_key"] == "icim-close-2026-11-26"
    assert "/ic-im-v1-4-daily-digest.yml/runs?" in value["reads"][0]
    assert not value["error"]


@pytest.mark.parametrize("scenario", [
    {"status": 503},
    {"status": 503, "acceptedHttpError": True,
     "lookupMutation": {"display_title": "icim-dispatch:icim-close-2026-11-25"}},
])
def test_icim_unconfirmed_original_slot_does_not_repeat_the_post(scenario):
    value = execute(cron="0 12 * * MON-FRI", scheduledTime=1795694400000, **scenario)
    assert len(value["calls"]) == 1 and len(value["reads"]) == 3
    assert "acceptance unknown" in value["error"]


@pytest.mark.parametrize('mutation', [
    {'head_branch':'other'}, {'event':'push'},
    {'path':'.github/workflows/other.yml'},
    {'repository':{'full_name':'other/repository'}},
    {'created_at':'2026-11-05T01:00:00Z'},
    {'display_title':'microcap-dispatch:wrong-slot'},
])
def test_reconciliation_cannot_borrow_a_different_workflow_or_slot(mutation):
    value = execute(memberDaily=True, acceptThenLose=True, lookupMutation=mutation)
    assert len(value['calls']) == 1 and len(value['reads']) == 3
    assert 'acceptance unknown' in value['error']


def test_uncertain_lookup_is_bounded_and_safe_rejection_still_retries():
    lost = execute(memberDaily=True, networkError=True)
    assert len(lost['calls']) == 1 and len(lost['reads']) == 3
    assert 'no repeat POST' in lost['error']
    rejected = execute(memberDaily=True, status=429, succeedOn=2)
    assert len(rejected['calls']) == 2 and not rejected['error']
    assert rejected['calls'][0]['body'] == rejected['calls'][1]['body']


def test_member_workflow_titles_expose_the_same_slot_for_read_only_reconciliation():
    import yaml
    for name in ('microcap-member-daily.yml','microcap-member-maintenance.yml'):
        value = yaml.safe_load((ROOT/'.github/workflows'/name).read_text(encoding='utf-8'))
        assert "format('microcap-dispatch:{0}', inputs.dispatch_key)" in value['run-name']
        trigger = value.get('on',value.get(True))
        assert trigger['workflow_dispatch']['inputs']['dispatch_key']['default'] == ''
