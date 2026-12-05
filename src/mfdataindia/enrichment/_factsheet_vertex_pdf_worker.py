"""Bounded local selected-page PDF serialization; stdout only, no provider/DB."""

import base64
import hashlib
import io
import json
import logging
import resource
import sys

from mfdataindia.enrichment.monthly_pdf import policy


def main():
    limits = policy()
    resource.setrlimit(resource.RLIMIT_CPU, (limits["worker_cpu_seconds"],) * 2)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (limits["linux_worker_address_space_bytes"],) * 2)
    logging.disable(logging.CRITICAL)
    from pypdf import PdfReader, PdfWriter

    raw = sys.stdin.buffer.read(limits["maximum_source_bytes"] + 1)
    if not raw.startswith(b"%PDF-") or len(raw) > limits["maximum_source_bytes"]:
        raise ValueError("bounded original required")
    pages = tuple(int(p) for p in sys.argv[1].split(","))
    if not 1 <= len(pages) <= 4 or pages != tuple(sorted(set(pages))):
        raise ValueError("four explicit unique physical pages maximum")
    reader = PdfReader(io.BytesIO(raw), strict=True)
    if reader.is_encrypted or not 1 <= len(reader.pages) <= limits["maximum_pages"]:
        raise ValueError("document bounds differ")
    writer, total = PdfWriter(), 0
    for number in pages:
        if not 1 <= number <= len(reader.pages):
            raise ValueError("physical page outside document")
        page = reader.pages[number - 1]
        stream = page.get_contents()
        size = len(stream.get_data()) if stream is not None else 0
        total += size
        if (
            size > limits["maximum_page_stream_bytes"]
            or total > limits["maximum_total_stream_bytes"]
        ):
            raise ValueError("decoded stream bounds differ")
        writer.add_page(page)
    output = io.BytesIO()
    writer.write(output)
    derived = output.getvalue()
    if len(derived) > limits["maximum_source_bytes"]:
        raise ValueError("derived byte bound")
    sys.stdout.write(
        json.dumps(
            {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "physical_pages": pages,
                "derived_sha256": hashlib.sha256(derived).hexdigest(),
                "derived_bytes": len(derived),
                "derived_pdf_base64": base64.b64encode(derived).decode(),
            }
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
