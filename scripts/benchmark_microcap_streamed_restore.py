"""Run one cold restore plus its independent post-restore archive gate."""
import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter
from zipfile import ZipFile

from check_microcap_scoped_archive import check
from microcap_scoped_whole_recovery import restore_bundle


RUNTIME = 'c169efff1fc266d0b86e26e01a3257cbde382bb4'
BUNDLE_SHA = 'e9ae47ee0c317f83c27aed7523ffb5060209f04f0c431e7de7f849f829b1b47f'
ARCHIVE_DATE = '2026-11-26'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('root', 'zip', 'out'):
        parser.add_argument('--' + argument, required=True, type=Path)
    parser.add_argument('--variant', required=True, choices=('baseline', 'file-hashes'))
    args = parser.parse_args()
    root, bundle, out = args.root.resolve(), args.zip.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    if subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip() != RUNTIME:
        raise ValueError('Benchmark receiver differs from the historical exact release')
    if subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain', '--untracked-files=normal']):
        raise ValueError('Benchmark receiver must start from a fresh checkout')
    start = perf_counter()
    mode = {'verify_installed_files': True} if args.variant == 'file-hashes' else {}
    restored = restore_bundle(root, bundle, RUNTIME, ARCHIVE_DATE, out,
                              expected=(BUNDLE_SHA, ARCHIVE_DATE), **mode)
    end_restore = perf_counter()
    if restored['restored_manifest_release_sha'] != RUNTIME:
        raise ValueError('Restored archive identity differs')
    restored.update(status='scoped_whole_restore_verified')
    (out/'scope-restore.json').write_text(json.dumps(restored, indent=2), encoding='utf8')
    accepted = check(root, out/'scope-restore.json', out/'scoped-archive-acceptance.json')
    end_check = perf_counter()
    native = restored['native_restore']
    with ZipFile(bundle) as archive:
        official_streams = json.loads(archive.read('outputs/top100_delivery_manifest.json'))['streams']
    if (not accepted['ok'] or len(accepted['streams']) != 16
            or accepted['streams'] != official_streams
            or accepted['sending'] != 'skipped' or accepted['orders_placed']):
        raise ValueError('Independent three-version archive gate did not pass')
    installed = native.get('installed_file_readback')
    if not native.get('streamed_archive_files') or bool(installed) != bool(mode):
        raise ValueError('Benchmark must use the same streamed transport and the declared installed check')
    if installed and (installed['method'] != 'sha256'
                      or installed['archive_files'] != native['streamed_archive_files']
                      or installed['verified_count'] < installed['archive_files']
                      or installed['source_files'] <= 0
                      or installed['requires_independent_archive_check'] is not True):
        raise ValueError('Installed file hash receipt is incomplete')
    cpuinfo = Path('/proc/cpuinfo')
    result = dict(
        variant=args.variant, package_sha256=BUNDLE_SHA, archive_date=ARCHIVE_DATE,
        runtime_sha=RUNTIME, restore_seconds=end_restore-start,
        check_seconds=end_check-end_restore, total_seconds=end_check-start,
        python=sys.version, platform=platform.platform(),
        cpu=next((line.split(':', 1)[1].strip() for line in cpuinfo.read_text().splitlines()
                  if line.startswith('model name')), None) if cpuinfo.exists() else platform.processor(),
        stream_count=len(accepted['streams']), streams=accepted['streams'],
        installed_file_readback=installed, sending='skipped')
    (out/'timing.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print(json.dumps({key:value for key,value in result.items() if key!='streams'}), flush=True)


if __name__ == '__main__':
    main()
