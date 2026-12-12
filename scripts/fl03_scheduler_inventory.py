"""Pure, closed regional Scheduler-page evidence validation. No transport or authority."""

import hashlib
import json
from urllib.parse import quote

PARENT = "projects/trillionlane-dev/locations/asia-south1"
URL = "https://cloudscheduler.googleapis.com/v1/" + PARENT + "/jobs?pageSize=100"
FORMAT = "fl03-regional-scheduler-pages-v1"
PAGE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 4
TOTAL_BYTES = MAX_PAGES * PAGE_BYTES
SECONDS = 45


class InventoryError(ValueError):
    pass


def require(ok):
    if not ok:
        raise InventoryError("FL03_SCHEDULER_INCOMPLETE")


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def next_url(token):
    require(
        type(token) is str
        and 0 < len(token) <= 4096
        and all(32 < ord(c) < 127 for c in token)
    )
    return URL + "&pageToken=" + quote(token, safe="")


def page(raw):
    """Strict original envelope; absent jobs denotes an empty provider list."""
    require(type(raw) is bytes and 0 < len(raw) <= PAGE_BYTES)
    try:
        doc = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=lambda _: require(False),
        )
    except (ValueError, UnicodeError):
        raise InventoryError("FL03_SCHEDULER_INCOMPLETE") from None
    require(
        type(doc) is dict
        and "error" not in doc
        and not doc.get("unreachable")
        and type(doc.get("jobs", [])) is list
        and len(doc.get("jobs", [])) <= 100
    )
    names = []
    for row in doc.get("jobs", []):
        require(type(row) is dict and type(row.get("name")) is str)
        name = row["name"]
        require(
            name.startswith(PARENT + "/jobs/")
            and name.rsplit("/", 1)[1] not in ("", ".", "..")
            and "/" not in name[len(PARENT + "/jobs/") :]
        )
        names.append(name)
    require(len(names) == len(set(names)))
    token = doc.get("nextPageToken", "")
    require(type(token) is str)
    if token:
        next_url(token)
    return doc.get("jobs", []), token


def validate(inventory):
    """Rebuild only from original bytes, hashes and exact provider token chain."""
    require(
        type(inventory) is dict
        and set(inventory) == {"format", "parent", "pages"}
        and inventory["format"] == FORMAT
        and inventory["parent"] == PARENT
        and type(inventory["pages"]) is list
        and 1 <= len(inventory["pages"]) <= MAX_PAGES
    )
    rows, names, urls = [], set(), set()
    expected, total = URL, 0
    for number, evidence in enumerate(inventory["pages"]):
        require(
            type(evidence) is dict
            and set(evidence)
            == {"url", "method", "status", "raw_json", "bytes", "sha256"}
        )
        require(
            evidence["url"] == expected
            and expected not in urls
            and evidence["method"] == "GET"
            and evidence["status"] == 200
            and type(evidence["raw_json"]) is str
        )
        urls.add(expected)
        raw = evidence["raw_json"].encode("utf-8")
        require(
            type(evidence["bytes"]) is int
            and evidence["bytes"] == len(raw)
            and evidence["sha256"] == hashlib.sha256(raw).hexdigest()
        )
        total += len(raw)
        require(total <= TOTAL_BYTES)
        page_rows, token = page(raw)
        require(not names.intersection(row["name"] for row in page_rows))
        names.update(row["name"] for row in page_rows)
        rows.extend(page_rows)
        last = number == len(inventory["pages"]) - 1
        require(bool(token) != last)  # Only the terminal page may omit its token.
        expected = next_url(token) if token else None
    return rows
