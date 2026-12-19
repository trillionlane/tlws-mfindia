-- E9 reviewed PDF field evidence only. No canonical family or fund-facts write.
BEGIN;

CREATE SCHEMA IF NOT EXISTS mf_e9;

CREATE TABLE IF NOT EXISTS mf_e9.reviewed_factsheet_evidence (
    batch_sha256          text NOT NULL CHECK (batch_sha256 ~ '^[0-9a-f]{64}$'),
    candidate_tlws_mf_id  uuid NOT NULL,
    field                 text NOT NULL CHECK (field IN ('closing_aum_crore_inr', 'primary_benchmark')),
    issuer                text NOT NULL CHECK (length(btrim(issuer)) > 0),
    source_scheme_label   text NOT NULL CHECK (length(btrim(source_scheme_label)) > 0),
    publisher_edition     text NOT NULL CHECK (publisher_edition ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    source_pdf_sha256     text NOT NULL CHECK (source_pdf_sha256 ~ '^[0-9a-f]{64}$'),
    source_pdf_page       integer NOT NULL CHECK (source_pdf_page > 0),
    source_literal        text NOT NULL CHECK (length(btrim(source_literal)) > 0),
    numeric_value         numeric(20,6),
    text_value            text,
    metric_as_of          date,
    date_state            text NOT NULL CHECK (date_state IN ('KNOWN', 'UNKNOWN_NOT_STATED')),
    identity_state        text NOT NULL DEFAULT 'CANDIDATE_UNVERIFIED'
                               CHECK (identity_state = 'CANDIDATE_UNVERIFIED'),
    staged_at             timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (batch_sha256, candidate_tlws_mf_id, field),
    CHECK ((date_state = 'KNOWN') = (metric_as_of IS NOT NULL)),
    CHECK (
        (field = 'closing_aum_crore_inr' AND numeric_value IS NOT NULL AND
         numeric_value > 0 AND text_value IS NULL)
        OR
        (field = 'primary_benchmark' AND numeric_value IS NULL AND
         text_value IS NOT NULL AND length(btrim(text_value)) > 0)
    )
);

COMMENT ON TABLE mf_e9.reviewed_factsheet_evidence IS
    'Immutable reviewed PDF field candidates; candidate identity is not a canonical store match.';

COMMIT;
