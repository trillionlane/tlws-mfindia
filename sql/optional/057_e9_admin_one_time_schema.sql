-- Exact candidate DDL/reader-only ACL, within caller-owned one writable RR transaction.
-- Derived from reviewed v4 SQL SHA e697306b4582be0a972699832450a0f46c5775733a355eef6f4c770994c03033.
DO $e9_preflight$
BEGIN
    IF current_database() <> 'mfdataindia' OR current_user <> 'mfdata_admin' THEN
        RAISE EXCEPTION 'E9 exact DEV database/admin identity required';
    END IF;
    IF to_regnamespace('mf_e9') IS NOT NULL OR
       to_regclass('mf_e9.reviewed_factsheet_evidence') IS NOT NULL THEN
        RAISE EXCEPTION 'E9 schema already exists; inspect only';
    END IF;
END
$e9_preflight$;

CREATE SCHEMA mf_e9;

CREATE TABLE mf_e9.reviewed_factsheet_evidence (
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

-- Remove any global default grants on the newly created objects before exact grants.
REVOKE ALL ON SCHEMA mf_e9 FROM PUBLIC, mfdata_ingest, mfdata_verified_reader;
REVOKE ALL ON TABLE mf_e9.reviewed_factsheet_evidence FROM PUBLIC, mfdata_ingest, mfdata_verified_reader;
-- Exact evidence table only. The reader can inspect candidates but cannot write.
GRANT USAGE ON SCHEMA mf_e9 TO mfdata_verified_reader;
GRANT SELECT ON TABLE mf_e9.reviewed_factsheet_evidence TO mfdata_verified_reader;
DO $e9_acl$
DECLARE
    s_owner oid;
    t_owner oid;
    reader_oid oid;
BEGIN
    SELECT nspowner INTO STRICT s_owner FROM pg_namespace WHERE nspname = 'mf_e9';
    SELECT relowner INTO STRICT t_owner FROM pg_class WHERE oid = 'mf_e9.reviewed_factsheet_evidence'::regclass;
    reader_oid := 'mfdata_verified_reader'::regrole::oid;
    IF s_owner <> 'mfdata_admin'::regrole::oid OR t_owner <> s_owner THEN
        RAISE EXCEPTION 'E9 owner drift';
    END IF;
    IF (SELECT array_agg((a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text) ORDER BY (a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text))
          FROM pg_namespace n,
               LATERAL aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
         WHERE n.nspname = 'mf_e9' AND a.grantee <> s_owner)
       IS DISTINCT FROM (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[
           (reader_oid::text || ':USAGE:false')
       ]::text[]) x) THEN
        RAISE EXCEPTION 'E9 schema ACL differs from exact reader-only nonowner scope';
    END IF;
    IF (SELECT array_agg((a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text) ORDER BY (a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text))
          FROM pg_class c,
               LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
         WHERE c.oid = 'mf_e9.reviewed_factsheet_evidence'::regclass AND a.grantee <> t_owner)
       IS DISTINCT FROM (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[
           (reader_oid::text || ':SELECT:false')
       ]::text[]) x) THEN
        RAISE EXCEPTION 'E9 table ACL differs from exact reader-only nonowner scope';
    END IF;
    -- Direct ACL alone is insufficient if the reader inherits or can SET ROLE
    -- to the table owner/writer. Reject any effective write or role path.
    IF pg_has_role('mfdata_verified_reader', 'mfdata_admin', 'MEMBER')
       OR pg_has_role('mfdata_verified_reader', 'mfdata_ingest', 'MEMBER')
       OR EXISTS (SELECT 1 FROM pg_roles r WHERE
                    (r.oid <> reader_oid AND pg_has_role(reader_oid, r.oid, 'MEMBER')))
       OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mfdata_verified_reader'
                  AND (rolsuper OR rolcreaterole))
       OR has_schema_privilege('mfdata_verified_reader','mf_e9','CREATE')
       OR NOT has_schema_privilege('mfdata_verified_reader','mf_e9','USAGE')
       OR has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','INSERT')
       OR has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','UPDATE')
       OR has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','DELETE')
       OR has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','TRUNCATE')
       OR NOT has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','SELECT') THEN
        RAISE EXCEPTION 'E9 effective role privileges differ from reader-only nonowner scope';
    END IF;
END
$e9_acl$;
