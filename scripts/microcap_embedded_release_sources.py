"""Use Git-approved source bytes when a native archive also embeds them."""

from collections import Counter
import hashlib
from pathlib import Path
import stat
import subprocess


_TEXT_SOURCE_SUFFIXES = {'.csv', '.json', '.md', '.py', '.toml', '.txt', '.yaml', '.yml'}


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _checked_source_file(receiver, name):
    path = Path(receiver) / name
    if path.resolve() != path or not path.is_file():
        raise ValueError('Embedded release source is missing or has a destination alias: ' + name)
    return path


def verify_embedded_sources(native, archive, receiver):
    names = Counter(archive.namelist())
    embedded = sorted(set(native.SOURCE_FILES).intersection(names))
    if not embedded:
        return {}
    proofs = {}
    for name in embedded:
        safe_path = native.state._repo_path(name)
        member = archive.getinfo(name)
        if (safe_path.as_posix() != name or member.is_dir() or names[name] != 1
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise ValueError('Unsafe embedded release source: ' + name)
        try:
            approved = subprocess.check_output(['git', '-C', str(receiver), 'show', 'HEAD:' + name],
                                               stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError as exc:
            raise ValueError('Embedded release source is not tracked by the exact checkout: ' + name) from exc
        if member.file_size != len(approved) or archive.read(member) != approved:
            raise ValueError('Embedded source differs from the exact release authority: ' + name)
        installed = _checked_source_file(receiver, name).read_bytes()
        raw_notice = name.startswith('data/st_notice_evidence/')
        canonical = approved if raw_notice else approved.replace(b'\r\n', b'\n')
        if installed != approved and (raw_notice or safe_path.suffix.lower() not in _TEXT_SOURCE_SUFFIXES
                                      or installed.replace(b'\r\n', b'\n') != canonical):
            raise ValueError('Checked-out source differs from the exact release authority: ' + name)
        bound = _sha(canonical)
        proofs[name] = {'git_sha256': _sha(approved), 'checkout_sha256': _sha(installed),
                        'manifest_input_sha256': bound}
    return proofs


def verify_embedded_delivery_inputs(delivery, proofs):
    for name, proof in proofs.items():
        if delivery.get('inputs', {}).get(name) != proof['manifest_input_sha256']:
            raise ValueError('Original delivery does not bind its embedded release source: ' + name)


def record_embedded_sources(receipt, proofs):
    if not proofs:
        return
    receipt.update(sources=proofs, original_archive_preserved=True,
                   delivered_data_manifest_unchanged=True)
    if len(proofs) == 1:
        name, proof = next(iter(proofs.items()))
        receipt.update(source_path=name, source_sha256=proof['checkout_sha256'])


def verify_sources_remained_unchanged(receiver, proofs):
    for name, proof in proofs.items():
        if _sha(_checked_source_file(receiver, name).read_bytes()) != proof['checkout_sha256']:
            raise ValueError('Reviewed release source changed during native restore: ' + name)
