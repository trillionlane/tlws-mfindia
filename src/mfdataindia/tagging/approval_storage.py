"""Read-only fixed-origin approval adapter. No live authority is enrolled."""

from datetime import datetime, timezone
from urllib.parse import quote
from . import systemwide_runtime as r

ENROLLED_AUTHORITY_PROFILE = None
ADMIN = "admin@trillionlane.in"


def selectors(generation, size, sha256):
    r.require(
        type(generation) is str
        and generation.isascii()
        and generation.isdigit()
        and int(generation) > 0
        and type(size) is int
        and 0 < size <= 32768
        and type(sha256) is str
        and r.HEX.fullmatch(sha256),
        "APPROVAL_SELECTORS",
    )
    return {"generation": generation, "size": size, "sha256": sha256}


class ApprovalReader:
    """Selectors choose bytes, not authority: the source-enrolled origin is mandatory."""

    def __init__(self, http, access, profile, selected, now=None):
        r.require(
            type(profile) is dict and profile is ENROLLED_AUTHORITY_PROFILE, "AUTHORITY_UNARMED"
        )
        self.selected = selectors(**selected)
        self.http, self.access, self.profile = http, access, profile
        now = now or datetime.now(timezone.utc)
        r.require(
            profile["writer"] == ADMIN
            and access.email in profile["readers"]
            and ADMIN not in profile["readers"],
            "AUTHORITY_IDENTITY",
        )
        expected_denied = {
            profile["workflow_identity"],
            profile["pack_identity"],
            profile["worker_identity"],
        }
        r.require(
            all(type(x) is str and x and x != ADMIN for x in expected_denied)
            and set(profile["denied_writers"]) == expected_denied
            and set(profile["readers"])
            == {profile["workflow_identity"], profile["worker_identity"]},
            "AUTHORITY_PRINCIPAL_SCOPE",
        )
        policy = profile["effective_policy"]
        r.require(
            set(policy["negative_write_permissions"])
            == {"storage.objects.create", "storage.objects.update", "storage.objects.delete"},
            "AUTHORITY_WRITE_PROOF",
        )
        r.require(
            type(policy) is dict
            and r.HEX.fullmatch(policy["receipt_sha256"])
            and r.utc(policy["valid_until"]) > now
            and set(policy["negative_write_principals"]) == set(profile["denied_writers"])
            and len(set(profile["denied_writers"])) >= 2
            and ADMIN not in profile["denied_writers"],
            "AUTHORITY_POLICY_UNPROVED",
        )
        self.used = False

    def attest(self):
        return self.profile["attestation"]

    def read_immutable(self, locator, max_bytes):
        p = self.profile
        r.require(
            not self.used
            and locator == {"bucket": p["bucket"], "name": p["name"]}
            and max_bytes == 32768,
            "AUTHORITY_ORIGIN",
        )
        self.used = True  # uncertainty spends this read attempt; no fallback/retry
        url = (
            "https://storage.googleapis.com/storage/v1/b/"
            + p["bucket"]
            + "/o/"
            + quote(p["name"], safe="")
        )
        headers = {"Authorization": "Bearer " + self.access.token}

        def get(params, cap):
            with self.http.get(
                url,
                params=params,
                headers=headers,
                timeout=(5, 15),
                allow_redirects=False,
                stream=True,
            ) as response:
                r.require(response.status_code == 200, "AUTHORITY_HTTP")
                raw = response.raw.read(cap + 1, decode_content=True)
            r.require(len(raw) <= cap, "AUTHORITY_BOUND")
            return raw

        generation = self.selected["generation"]
        metadata = r.decode(get({"generation": generation}, 16384))
        r.require(
            type(metadata) is dict
            and metadata.get("bucket") == p["bucket"]
            and metadata.get("name") == p["name"]
            and metadata.get("generation") == generation
            and metadata.get("size") == str(self.selected["size"])
            and metadata.get("temporaryHold") is True,
            "AUTHORITY_METADATA",
        )
        raw = get({"generation": generation, "alt": "media"}, self.selected["size"])
        r.require(
            len(raw) == self.selected["size"] and r.sha(raw) == self.selected["sha256"],
            "AUTHORITY_SHA",
        )
        # Castagnoli wire checksum; kept local to avoid circular worker imports.
        crc = 0xFFFFFFFF
        for byte in raw:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
        import base64

        checksum = base64.b64encode((crc ^ 0xFFFFFFFF).to_bytes(4, "big")).decode()
        r.require(metadata.get("crc32c") == checksum, "AUTHORITY_CRC")
        proof = dict(
            self.selected,
            bucket=p["bucket"],
            name=p["name"],
            temporaryHold=True,
            crc32c=checksum,
            policy_receipt_sha256=p["effective_policy"]["receipt_sha256"],
            policy_valid_until=p["effective_policy"]["valid_until"],
        )
        return raw, proof
