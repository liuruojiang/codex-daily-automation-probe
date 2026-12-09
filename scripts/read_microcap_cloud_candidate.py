"""Recover the exact archived candidate proposal without granting production authority."""
from __future__ import annotations

import argparse
from base64 import b64decode
from datetime import date
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, urlsplit

from check_microcap_morning_publication import published_asset
from dispatch_microcap_recovery import REPO, gh_api
from microcap_reviewed_runtime_recovery import read_archive_acceptance
from microcap_scoped_settings import asset
from prepare_microcap_local import atomic, encode


FROZEN = re.compile(r'microcap-accept-v1-([1-9][0-9]*)-([0-9a-f]{40})-([0-9a-f]{16})')
CANDIDATE_WORKFLOW = '.github/workflows/microcap-candidate-acceptance.yml'
PROPOSAL_WORKFLOW = '.github/workflows/microcap-source-proposal.yml'


def api(path):
    return gh_api('GET', f'repos/{REPO}/{path}')


def read_config(head, stem):
    value = api(f'contents/config/{stem}.json?ref={head}')
    return json.loads(b64decode(value['content']))


def whole_asset(seed):
    tag, name = urlsplit(seed['url']).path.split('/')[-2:]
    release = api('releases/tags/' + quote(tag, safe=''))
    assets = [asset for asset in release['assets'] if asset['name'] == name]
    if (len(assets) != 1 or release['tag_name'] != tag or release['draft'] or release['prerelease']
            or assets[0]['state'] != 'uploaded' or assets[0]['browser_download_url'] != seed['url']
            or assets[0]['digest'] != 'sha256:' + seed['sha256']):
        raise ValueError('Original whole archive Release differs from its candidate')
    return assets[0]


def existing_registration(name, expected, api_reader=api):
    listing = api_reader(f'actions/artifacts?name={name}&per_page=100')
    rows = listing['artifacts']
    if len(rows) != listing['total_count']:
        raise ValueError('Candidate registration inventory is incomplete')
    for row in rows:
        if row.get('expired') or row.get('name') != name:
            continue
        origin = row['workflow_run']
        run = api_reader(f"actions/runs/{origin['id']}")
        if (run['path'] == PROPOSAL_WORKFLOW and run['head_branch'] == 'main'
                and run['head_sha'] == origin['head_sha'] and run['id'] == origin['id']
                and run['display_title'] == f"Microcap candidate evidence {expected}"
                and run['head_repository']['full_name'] == REPO
                and run['repository']['full_name'] == REPO and run['conclusion'] == 'success'):
            return row['id']
    return None


def register_candidate(run_id, out):
    run = api(f'actions/runs/{run_id}')
    tag = FROZEN.fullmatch(run.get('head_branch', ''))
    if (tag is None or run['id'] != run_id or run['head_sha'] != tag[2]
            or run['path'] != CANDIDATE_WORKFLOW or run['event'] != 'push'
            or run['status'] != 'completed' or run['conclusion'] != 'success'
            or run['display_title'] != 'microcap-dispatch:' + tag[0]
            or run['repository']['full_name'] != REPO or run['head_repository']['full_name'] != REPO):
        raise ValueError('Requested run is not the original successful frozen candidate acceptance')
    reference = api('git/ref/tags/' + tag[0])
    if reference['object'].get('sha') != tag[2] or reference['object'].get('type') != 'commit':
        raise ValueError('Candidate frozen ref no longer selects the exact acceptance source')
    number = int(tag[1])
    pr = api(f'pulls/{number}')
    if (pr['head']['sha'] != tag[2] or pr['base']['ref'] != 'main'
            or pr['head']['repo']['full_name'] != REPO or pr['base']['repo']['full_name'] != REPO):
        raise ValueError('The original pull request no longer binds this exact source')
    host = read_config(tag[2], 'microcap_local_maintenance')
    scoped = read_config(tag[2], 'microcap_scoped_rebalance')
    role = read_config(tag[2], 'microcap_local_producer_runtime')
    if (set(host) != {'schema', 'owner', 'scoped_inputs'}
            or host['schema'] != 'microcap_local_maintenance_host_v1' or host['owner'] not in ('local', 'cloud')
            or scoped['schema'] != 'microcap_scoped_rebalance_runtime_v1'
            or role['schema'] != 'microcap_local_source_runtime_v1' or role['role'] != 'source_preparation_only'
            or role['max_candidates'] != 300 or role['runtime_sha'] != scoped['producer_sha']
            or any(not re.fullmatch(r'[0-9a-f]{40}', scoped[key]) for key in ('runtime_sha', 'producer_sha'))):
        raise ValueError('Frozen candidate role and scoped contracts do not agree')
    asset(scoped['whole_seed'], 'whole-state seed')
    asset(scoped['weekly_roster'], 'weekly roster')
    source, seed = host['scoped_inputs'], scoped['whole_seed']
    target = source['target']
    asset({'url':source['url'], 'sha256':source['sha256'], 'date':target}, 'source package')
    if (date.fromisoformat(target).isoformat() != target or target != seed['date']
            or seed['sha256'][:16] != tag[3] or source['runtime_sha'] != scoped['producer_sha']
            or scoped['enabled'] is not True):
        raise ValueError('Candidate tag and source/whole pointers differ')
    source_asset, whole = published_asset(gh_api, source), whole_asset(seed)
    listing = api(f'actions/runs/{run_id}/artifacts?per_page=100')
    if listing['total_count'] != len(listing['artifacts']):
        raise ValueError('Original acceptance artifact inventory is incomplete')
    diagnostics = [item for item in listing['artifacts'] if not item['expired']
                   and item['name'] == 'microcap-scoped-maintenance-scoped_acceptance']
    if len(diagnostics) != 1:
        raise ValueError('No unique active original acceptance diagnostics')
    item = diagnostics[0]
    item = api(f"actions/artifacts/{item['id']}")
    if (item['workflow_run']['id'] != run_id or item['workflow_run']['head_sha'] != tag[2]
            or not 0 < item['size_in_bytes'] < 32 * 2**20):
        raise ValueError('Original diagnostic artifact identity differs')
    out.mkdir(parents=True, exist_ok=True)
    archive = out / 'original-diagnostics.zip'
    if not archive.is_file():
        command = ['gh', 'api', '--method', 'GET', f"repos/{REPO}/actions/artifacts/{item['id']}/zip"]
        atomic(archive, subprocess.check_output(command, timeout=60))
    proof = read_archive_acceptance(archive, item['digest'].removeprefix('sha256:'))
    if (proof['seed_date'] != target or proof['runtime_sha'] != scoped['runtime_sha']
            or proof['bundle_sha256'] != seed['sha256']):
        raise ValueError('Native acceptance proof differs from the immutable candidate pointers')
    selected = api('git/ref/heads/main')['object']['sha']
    state = 'candidate_evidence_verified'
    if pr['merged']:
        state = 'original_candidate_merged_formal_readback_separate'
    elif pr['state'] != 'open' or selected != pr['base']['sha']:
        state = 'candidate_base_or_pull_request_changed'
    return dict(schema='microcap_cloud_candidate_evidence_v1', status=state, target=target,
                frozen_tag=tag[0], candidate_run=run_id, pull_request=number,
                candidate_sha=tag[2], observed_main=selected, source_asset_id=source_asset['id'],
                source_bundle_sha256=source['sha256'], whole_asset_id=whole['id'],
                whole_bundle_sha256=seed['sha256'], acceptance_artifact_id=item['id'],
                acceptance_digest=item['digest'], reader_sha=proof['runtime_sha'],
                streams_verified=len(proof['streams']), formal_activation=False,
                original_owner_approval_required=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True, type=int)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--register', action='store_true')
    args = parser.parse_args()
    name = f'microcap-source-proposal-{args.run_id}'
    prior = existing_registration(name, args.run_id) if args.register else None
    if prior is not None:
        print(json.dumps(dict(status='existing_candidate_evidence', artifact_id=prior)))
        return
    proof = register_candidate(args.run_id, args.out)
    atomic(args.out / 'candidate-evidence.json', encode(proof))
    print(json.dumps(proof))


if __name__ == '__main__':
    main()
