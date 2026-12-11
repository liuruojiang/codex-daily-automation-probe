"""Retain the isolated candidate for the authorized desktop, sealed in transit."""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DATE = "2026-12-10"
EFFECTIVE = "2026-12-11"
MAGIC = b"microcap-dec10-private-candidate-v1\n"
BLOCK = 8 * 1024 * 1024
TAG_SIZE = 16
PADDING = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=MAGIC)


def read_candidates(consumer):
    output = consumer / "outputs"
    result = json.loads((output / "top100_archive_evaluation.json").read_bytes())
    if (result.get("expected_date") != DATE or result.get("ok") is not True
            or result.get("status") != "complete" or result.get("formal_release_verified") is not False):
        return None
    with (output / "microcap_top100_mom16_biweekly_live_v2_0_base_proxy_members.csv").open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        rows = [row for row in csv.DictReader(handle) if row["rebalance_date"][:10] == DATE]
    fields = ["rank", "symbol", "name"]
    rows.sort(key=lambda row: int(row["rank"]))
    with (consumer / ".microcap_index_cache/current_st.csv").open(encoding="utf-8-sig", newline="") as handle:
        source = csv.DictReader(handle)
        fieldnames = source.fieldnames or []
        code_key = next((name for name in ("code", "symbol") if name in fieldnames), None)
        if code_key is None:
            raise ValueError("Current risk list has no security code field")
        risky = {row[code_key].strip().zfill(6) for row in source}
    if (len(rows) != 100 or [int(row["rank"]) for row in rows] != list(range(1, 101))
            or len({row["symbol"] for row in rows}) != 100
            or any(not re.fullmatch(r"\d{6}", row["symbol"]) or row["symbol"] in risky
                   or not row["name"].strip() or re.match(r"^(?:S?\*?ST|PT)", row["name"].strip(), re.I)
                   for row in rows)):
        raise ValueError("Candidate membership failed date, rank, uniqueness or current risk readback")
    output = io.StringIO()
    writer = csv.DictWriter(output, fields + ["selection_date", "effective_date"], extrasaction="ignore")
    writer.writeheader()
    writer.writerows(dict(row, selection_date=DATE, effective_date=EFFECTIVE) for row in rows)
    return output.getvalue()


def package(workspace, plaintext):
    prepare = workspace / "scoped-prepare"
    prepared = prepare / "prepared.json"
    if not prepared.is_file():
        return False
    binding = json.loads(prepared.read_bytes())
    if (binding["target"] != DATE or binding["status"] != "prepared_sources_only"
            or binding["issuer_count"] != 300 or binding["formal_release_verified"]):
        raise ValueError("Isolated preparation receipt differs")
    consumer = workspace / "scoped-consumer"
    evaluation = consumer / "outputs/top100_archive_evaluation.json"
    with zipfile.ZipFile(plaintext, "x", compression=zipfile.ZIP_STORED) as archive:
        for name in dict.fromkeys(("prepared.json", *binding["files"])):
            path = (prepare / name).resolve()
            if not path.is_relative_to(prepare.resolve()):
                raise ValueError("Prepared source object escaped the isolated workspace")
            expected = binding["files"].get(name)
            if expected is not None:
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError(f"Prepared source object changed: {name}")
            archive.write(path, name)
        if evaluation.is_file():
            archive.write(evaluation, "archive-evaluation.json")
            try:
                rows = read_candidates(consumer)
            except (ValueError, KeyError, OSError) as error:
                archive.writestr("membership-readback.json", json.dumps({"ok": False, "error": str(error)}))
            else:
                if rows is not None:
                    archive.writestr("candidate-top100-20261211.csv", rows)
    return True


def encrypt(source, destination, public_key):
    key, nonce = os.urandom(32), os.urandom(12)
    wrapped = public_key.encrypt(key, PADDING)
    header = MAGIC + len(wrapped).to_bytes(2, "big") + wrapped + nonce
    worker = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    worker.authenticate_additional_data(header)
    with source.open("rb") as infile, destination.open("xb") as outfile:
        outfile.write(header)
        for chunk in iter(lambda: infile.read(BLOCK), b""):
            outfile.write(worker.update(chunk))
        outfile.write(worker.finalize())
        outfile.write(worker.tag)


def decrypt(source, destination, private_key):
    if destination.exists():
        raise FileExistsError(destination)
    with source.open("rb") as infile:
        magic = infile.read(len(MAGIC))
        size = infile.read(2)
        wrapped = infile.read(int.from_bytes(size, "big"))
        nonce = infile.read(12)
        header = magic + size + wrapped + nonce
        total = source.stat().st_size
        remaining = total - len(header) - TAG_SIZE
        if (magic != MAGIC or len(wrapped) != private_key.key_size // 8
                or len(nonce) != 12 or remaining < 0):
            raise ValueError("Candidate archive header differs")
        key = private_key.decrypt(wrapped, PADDING)
        infile.seek(-TAG_SIZE, os.SEEK_END)
        tag = infile.read(TAG_SIZE)
        worker = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        worker.authenticate_additional_data(header)
        infile.seek(len(header))
        temporary = destination.with_suffix(".partial")
        with temporary.open("xb") as outfile:
            try:
                while remaining:
                    chunk = infile.read(min(BLOCK, remaining))
                    if not chunk:
                        raise ValueError("Candidate archive ciphertext is truncated")
                    remaining -= len(chunk)
                    outfile.write(worker.update(chunk))
                outfile.write(worker.finalize())
            except BaseException:
                outfile.close()
                temporary.unlink()
                raise
        if destination.exists():
            raise FileExistsError(destination)
        temporary.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["seal", "open"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("key", type=Path)
    args = parser.parse_args()
    if args.step == "open":
        decrypt(args.source, args.destination, serialization.load_pem_private_key(args.key.read_bytes(), password=None))
        return
    with tempfile.TemporaryDirectory(prefix="dec10-private-", dir=args.destination.parent) as scratch:
        plaintext = Path(scratch) / "candidate.zip"
        if package(args.source.resolve(), plaintext):
            encrypt(plaintext, args.destination, serialization.load_pem_public_key(args.key.read_bytes()))


if __name__ == "__main__":
    main()
