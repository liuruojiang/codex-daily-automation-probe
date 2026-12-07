"""Read exact approved issuer PDFs from their original public distributor."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import re

import requests


def fetch_original_documents(certificate, directory):
    directory.mkdir(exist_ok=True)
    originals = certificate["issuer_document_sha256"]

    def fetch(identity):
        if not re.fullmatch(r"AN[0-9]+", identity):
            raise ValueError("Unexpected issuer announcement identity")
        path = directory / f"{identity}.pdf"
        if path.is_file():
            if sha256(path.read_bytes()).hexdigest() != originals[identity]:
                raise ValueError("Cached issuer original differs: " + identity)
            return
        url = f"https://pdf.dfcfw.com/pdf/H2_{identity}_1.pdf"
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        raw = response.content
        if response.url != url or sha256(raw).hexdigest() != originals[identity]:
            raise ValueError("Published issuer original changed: " + identity)
        path.write_bytes(raw)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, sorted(originals)))
