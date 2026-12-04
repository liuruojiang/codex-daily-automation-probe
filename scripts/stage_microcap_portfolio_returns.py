"""Stage the return projection of a completed, independently checked native delivery."""

import argparse
from hashlib import sha256
import json
from pathlib import Path


MANIFEST = 'top100_delivery_manifest.json'
PREFIX = 'microcap_top100_mom16_biweekly_live_'


def stage(delivery, outputs, out, archive_id):
    result_raw = (delivery / 'result.json').read_bytes()
    result = json.loads(result_raw)
    check_stage = json.loads((delivery / 'stage-receipts/check.json').read_bytes())
    if (result['status'] != 'native_formal_handoff_verified_not_published'
            or result['email_sent'] is not False or result['orders_placed'] is not False
            or check_stage['schema'] != 'microcap_scoped_successful_stage_v1'
            or check_stage['exit_code'] != 0 or archive_id <= 0):
        raise ValueError('The original archive, handoff, or native check was not confirmed')
    stdout = check_stage['command_evidence']['stdout']
    if stdout['role'] != 'out':
        raise ValueError('Expected the original independently captured check stdout')
    path = (delivery / stdout['path']).resolve()
    if not path.is_relative_to(delivery.resolve()):
        raise ValueError('Native check stdout escapes the delivery evidence')
    bound, = (item for item in check_stage['objects']
              if item['role'] == stdout['role'] and item['path'] == stdout['path'])
    check_raw = path.read_bytes()
    if sha256(check_raw).hexdigest() != bound['sha256']:
        raise ValueError('Native check stdout changed after completing')
    text = check_raw.decode('utf-8')
    decoder = json.JSONDecoder()
    for i, character in enumerate(text):
        if character == '{' and (i == 0 or text[i - 1] == '\n'):
            try:
                check, end = decoder.raw_decode(text, i)
            except ValueError:
                continue
            if not text[end:].strip():
                break
    else:
        raise ValueError('Native check stdout lacks a terminal JSON receipt')
    manifest_raw = (outputs / MANIFEST).read_bytes()
    manifest = json.loads(manifest_raw)
    if ((delivery / 'formal-manifest-original.json').read_bytes() != manifest_raw
            or manifest['scope'] != 'whole_workspace_delivery' or check['scope'] != manifest['scope']
            or manifest['status'] != 'complete' or manifest['ok'] is not True or check['ok'] is not True
            or check['errors'] != [] or manifest['streams'] != check['streams']
            or not result['target'] == check['expected_date'] == manifest['expected_date']
            or not result['consumer_sha'] == check['release_sha'] == manifest['release_sha']):
        raise ValueError('The earned archive manifest and native independent check do not agree')
    files = {MANIFEST: manifest_raw,
             'native-check.json': (json.dumps(check) + '\n').encode(),
             'original-handoff.json': result_raw}
    for version in ('2_0', '2_3', '2_5'):
        for kind in ('nav', 'latest_signal'):
            name = f'{PREFIX}v{version}_{kind}.csv'
            raw = (outputs / name).read_bytes()
            if sha256(raw.replace(b'\r\n',b'\n')).hexdigest() != check['streams'][name]['sha256']:
                raise ValueError('Verified Microcap stream changed: ' + name)
            files[name] = raw
    files['whole-publication.json'] = (json.dumps({'artifact_id': archive_id,
            'archive_sha256': result['formal_archive_sha256'], 'check_stdout_sha256': bound['sha256']}) + '\n').encode()
    out.mkdir()
    for name, data in files.items():
        (out / name).write_bytes(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--delivery', type=Path, required=True)
    parser.add_argument('--outputs', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--whole-artifact-id', type=int, required=True)
    args = parser.parse_args()
    stage(args.delivery, args.outputs, args.out, args.whole_artifact_id)
