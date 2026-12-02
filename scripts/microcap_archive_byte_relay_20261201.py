"""Reconstruct one already accepted archive from fixed original bytes."""
import argparse
from gzip import open as gzip_open
from hashlib import file_digest
import json
import os
from pathlib import Path
from struct import unpack


IDENTITY = {
    "copy_ranges": 189221,
    "copied_bytes": 706300847,
    "literal_bytes": 98911314,
    "base_bytes": 785561697,
    "base_sha256": "e9ae47ee0c317f83c27aed7523ffb5060209f04f0c431e7de7f849f829b1b47f",
    "delta_bytes": 54635811,
    "delta_sha256": "59edcd3c58923bc87b5ce83c4ce73b061b2768281c31ed46ecdbee412c89653a",
    "target_bytes": 805212161,
    "target_sha256": "d42fb603acd427e0ccedf5439a5f86a5be263ef25451ef839d54725676a1a49d"
}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_exact(stream, size):
    block = stream.read(size)
    if len(block) != size:
        raise ValueError("Truncated exact transport range")
    return block


def copy_bytes(source, destination, size):
    remaining = size
    while remaining:
        block = read_exact(source, min(1024 * 1024, remaining))
        destination.write(block)
        remaining -= len(block)


def restore(base, delta, output):
    base, delta, output = (path.resolve() for path in (base, delta, output))
    partial = output.with_name(output.name + ".partial")
    if len({base, delta, output, partial}) != 4 or output.exists() or partial.exists():
        raise ValueError("Preserve existing exact transfer inputs and outputs")
    for label, path in (("base", base), ("delta", delta)):
        if path.stat().st_size != IDENTITY[label + "_bytes"] or digest(path) != IDENTITY[label + "_sha256"]:
            raise ValueError("Exact transfer identity differs for " + label)
    remaining = IDENTITY["target_bytes"]
    copies = literal = copied = 0
    with base.open("rb") as old, gzip_open(delta, "rb") as instructions, partial.open("xb") as new:
        if read_exact(instructions, 6) != b"MCAR1\0":
            raise ValueError("Exact transfer format differs")
        while remaining:
            operation = read_exact(instructions, 1)
            if operation == b"\x01":
                offset, size = unpack("<QQ", read_exact(instructions, 16))
                if not size or size > remaining or offset + size > IDENTITY["base_bytes"]:
                    raise ValueError("Copy range escapes the verified archive")
                old.seek(offset)
                copy_bytes(old, new, size)
                copies += 1
                copied += size
            elif operation == b"\x02":
                size, = unpack("<Q", read_exact(instructions, 8))
                if not size or size > remaining:
                    raise ValueError("Literal range escapes the accepted archive")
                copy_bytes(instructions, new, size)
                literal += size
            else:
                raise ValueError("Unknown exact transport operation")
            remaining -= size
        if instructions.read(1) or (copies, copied, literal) != tuple(IDENTITY[k] for k in ("copy_ranges", "copied_bytes", "literal_bytes")):
            raise ValueError("Exact transfer inventory differs")
        new.flush()
        os.fsync(new.fileno())
    if partial.stat().st_size != IDENTITY["target_bytes"] or digest(partial) != IDENTITY["target_sha256"]:
        raise ValueError("Reconstructed bytes differ from the accepted archive")
    os.replace(partial, output)
    return dict(IDENTITY, status="exact_native_archive_bytes_reconstructed", transfer_only=True, current_signal_ready=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "delta", "output", "receipt"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = parser.parse_args()
    if options.receipt.exists() or options.receipt.resolve() in {p.resolve() for p in (options.base, options.delta, options.output)}:
        raise ValueError("Preserve original transfer evidence")
    result = restore(options.base, options.delta, options.output)
    with options.receipt.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
