-- Explicit opt-in for HDFC draft facts and reconciliation. No serving view or grant changes.
BEGIN;
CREATE SCHEMA mf_hdfc;
REVOKE ALL ON SCHEMA mf_hdfc FROM PUBLIC;

CREATE TABLE mf_hdfc.hdfc_factsheet (
    draft_id text PRIMARY KEY CHECK (draft_id ~ '^[0-9a-f]{64}$'),
    amfi_scheme_code integer NOT NULL CHECK (amfi_scheme_code IN (101762, 101763)),
    reporting_date date NOT NULL,
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    draft jsonb NOT NULL,
    recorded_by name NOT NULL DEFAULT session_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (octet_length(draft::text) <= 524288),
    CHECK ((draft->>'format' = 'hdfc-factsheet-draft-v1'
        AND draft->'identity'->'code' = to_jsonb(amfi_scheme_code)
        AND draft->>'reporting_date' = to_char(reporting_date, 'YYYY-MM-DD')
        AND draft->>'source_sha256' = source_sha256) IS TRUE),
    CHECK (draft_id = encode(sha256(convert_to(mf_review.canonical_json(draft), 'UTF8')), 'hex'))
);

CREATE INDEX hdfc_factsheet_by_scheme_edition ON mf_hdfc.hdfc_factsheet
    (amfi_scheme_code, reporting_date DESC, recorded_at DESC);

CREATE TABLE mf_hdfc.hdfc_factsheet_reconciliation (
    reconciliation_id text PRIMARY KEY CHECK (reconciliation_id ~ '^[0-9a-f]{64}$'),
    draft_id text NOT NULL REFERENCES mf_hdfc.hdfc_factsheet (draft_id),
    report jsonb NOT NULL,
    recorded_by name NOT NULL DEFAULT session_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (octet_length(report::text) <= 1048576),
    CHECK ((report->>'format' = 'hdfc-factsheet-reconciliation-v1'
        AND report->>'draft_id' = draft_id) IS TRUE),
    CHECK (reconciliation_id = encode(sha256(convert_to(mf_review.canonical_json(report), 'UTF8')), 'hex'))
);

CREATE INDEX hdfc_factsheet_reconciliation_by_draft ON mf_hdfc.hdfc_factsheet_reconciliation
    (draft_id, recorded_at DESC);

CREATE TRIGGER hdfc_factsheet_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON mf_hdfc.hdfc_factsheet FOR EACH STATEMENT EXECUTE FUNCTION mf_review.reject_rewrite();
CREATE TRIGGER hdfc_factsheet_reconciliation_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON mf_hdfc.hdfc_factsheet_reconciliation FOR EACH STATEMENT EXECUTE FUNCTION mf_review.reject_rewrite();

REVOKE ALL ON ALL TABLES IN SCHEMA mf_hdfc FROM PUBLIC;
COMMIT;
