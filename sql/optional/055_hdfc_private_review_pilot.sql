-- Opt-in, direct owner installation. 023/054 and mf_review ACLs stay unchanged.
BEGIN;
SET LOCAL statement_timeout = '5s';
SET LOCAL transaction_timeout = '15s';
SET LOCAL lock_timeout = '5s';
-- Stable deparsing, independent of the installer's ambient search path.
SET LOCAL search_path = pg_catalog,pg_temp;

DO $$ BEGIN
    IF current_user <> session_user OR EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname=current_user AND
            (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
    ) OR EXISTS (
        SELECT 1 FROM pg_class WHERE oid IN (
            'mf_hdfc.hdfc_factsheet'::regclass,
            'mf_hdfc.hdfc_factsheet_reconciliation'::regclass
        ) AND relowner <> current_user::regrole
    ) THEN RAISE EXCEPTION 'direct non-elevated HDFC owner required'; END IF;
END $$;

LOCK TABLE mf_hdfc.hdfc_factsheet, mf_hdfc.hdfc_factsheet_reconciliation
    IN ACCESS EXCLUSIVE MODE;

-- Validate existing rows BEFORE removing precisely the helper-dependent checks.
-- An unexpected prior constraint or bad seal aborts the entire migration.
DO $$ DECLARE
    item record;
    expected_definition text;
    draft_constraint name;
    reconciliation_constraint name;
    seal_count integer := 0;
BEGIN
    -- Dependency OIDs find every direct helper use, including NOT VALID checks.
    -- A substring/count cannot establish which invariant is being removed.
    FOR item IN
        SELECT c.conrelid,c.conname,c.convalidated,c.conislocal,c.coninhcount,c.connoinherit,
               pg_get_constraintdef(c.oid,false) AS definition
        FROM pg_constraint c
        WHERE c.contype='c' AND c.conrelid IN (
            'mf_hdfc.hdfc_factsheet'::regclass,
            'mf_hdfc.hdfc_factsheet_reconciliation'::regclass
        ) AND EXISTS (
            SELECT 1 FROM pg_depend d WHERE d.classid='pg_constraint'::regclass
            AND d.objid=c.oid AND d.refclassid='pg_proc'::regclass
            AND d.refobjid='mf_review.canonical_json(jsonb)'::regprocedure
        )
    LOOP
        IF item.conrelid='mf_hdfc.hdfc_factsheet'::regclass THEN
            expected_definition := 'CHECK ((draft_id = encode(sha256(convert_to(mf_review.canonical_json(draft), ''UTF8''::name)), ''hex''::text)))';
            IF draft_constraint IS NOT NULL THEN
                RAISE EXCEPTION 'HDFC predecessor seal constraints differ'; END IF;
            draft_constraint := item.conname;
        ELSE
            expected_definition := 'CHECK ((reconciliation_id = encode(sha256(convert_to(mf_review.canonical_json(report), ''UTF8''::name)), ''hex''::text)))';
            IF reconciliation_constraint IS NOT NULL THEN
                RAISE EXCEPTION 'HDFC predecessor seal constraints differ'; END IF;
            reconciliation_constraint := item.conname;
        END IF;
        IF NOT item.convalidated OR NOT item.conislocal OR item.coninhcount<>0
            OR item.connoinherit OR item.definition IS DISTINCT FROM expected_definition
        THEN RAISE EXCEPTION 'HDFC predecessor seal constraints differ'; END IF;
        seal_count := seal_count + 1;
    END LOOP;
    IF seal_count<>2 OR draft_constraint IS NULL OR reconciliation_constraint IS NULL
    THEN RAISE EXCEPTION 'HDFC predecessor seal constraints differ'; END IF;

    IF EXISTS (SELECT 1 FROM mf_hdfc.hdfc_factsheet WHERE draft_id IS DISTINCT FROM
        encode(sha256(convert_to(mf_review.canonical_json(draft),'UTF8')),'hex'))
    OR EXISTS (SELECT 1 FROM mf_hdfc.hdfc_factsheet_reconciliation
        WHERE reconciliation_id IS DISTINCT FROM
        encode(sha256(convert_to(mf_review.canonical_json(report),'UTF8')),'hex'))
    THEN RAISE EXCEPTION 'existing HDFC seal differs'; END IF;
    -- Both complete definitions and the retained rows are verified before DDL.
    -- Fixed targets; the only dynamic values are escaped catalogue names.
    EXECUTE format('ALTER TABLE mf_hdfc.hdfc_factsheet DROP CONSTRAINT %I',draft_constraint);
    EXECUTE format('ALTER TABLE mf_hdfc.hdfc_factsheet_reconciliation DROP CONSTRAINT %I',reconciliation_constraint);
END $$;

CREATE TABLE mf_hdfc.source_documents (
    source_id text PRIMARY KEY CHECK(source_id ~ '^[0-9a-f]{64}$'),
    document jsonb NOT NULL CHECK(jsonb_typeof(document)='object'),
    recorded_by name NOT NULL DEFAULT session_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(octet_length(document::text) BETWEEN 1 AND 16384),
    CHECK((document->>'format'='hdfc-original-reference-v1') IS TRUE)
);
CREATE TABLE mf_hdfc.extraction_batches (
    batch_id text PRIMARY KEY CHECK(batch_id ~ '^[0-9a-f]{64}$'),
    source_id text NOT NULL REFERENCES mf_hdfc.source_documents,
    document jsonb NOT NULL CHECK(jsonb_typeof(document)='object'),
    recorded_by name NOT NULL DEFAULT session_user,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(octet_length(document::text) BETWEEN 1 AND 1048576),
    CHECK((document->>'format'='hdfc-private-extraction-batch-v1'
        AND document->>'source_id'=source_id
        AND document->>'review_state'='UNREVIEWED'
        AND document->>'publication'='NOT_ATTEMPTED') IS TRUE)
);

CREATE FUNCTION mf_hdfc.seal_private_review() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE body jsonb; claimed text; bound integer; BEGIN
    IF TG_TABLE_SCHEMA <> 'mf_hdfc' OR TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'HDFC seal context differs'; END IF;
    CASE TG_TABLE_NAME
        WHEN 'hdfc_factsheet' THEN body:=NEW.draft; claimed:=NEW.draft_id; bound:=524288;
        WHEN 'hdfc_factsheet_reconciliation' THEN body:=NEW.report;
            claimed:=NEW.reconciliation_id; bound:=1048576;
        WHEN 'source_documents' THEN body:=NEW.document; claimed:=NEW.source_id; bound:=16384;
        WHEN 'extraction_batches' THEN body:=NEW.document; claimed:=NEW.batch_id; bound:=1048576;
        ELSE RAISE EXCEPTION 'HDFC seal table differs';
    END CASE;
    IF octet_length(body::text) > bound OR claimed IS DISTINCT FROM
        encode(sha256(convert_to(mf_review.canonical_json(body),'UTF8')),'hex')
    THEN RAISE EXCEPTION 'HDFC review seal differs'; END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER hdfc_factsheet_sealed BEFORE INSERT ON mf_hdfc.hdfc_factsheet
    FOR EACH ROW EXECUTE FUNCTION mf_hdfc.seal_private_review();
CREATE TRIGGER hdfc_reconciliation_sealed BEFORE INSERT ON mf_hdfc.hdfc_factsheet_reconciliation
    FOR EACH ROW EXECUTE FUNCTION mf_hdfc.seal_private_review();
CREATE TRIGGER hdfc_original_sealed BEFORE INSERT ON mf_hdfc.source_documents
    FOR EACH ROW EXECUTE FUNCTION mf_hdfc.seal_private_review();
CREATE TRIGGER hdfc_batch_sealed BEFORE INSERT ON mf_hdfc.extraction_batches
    FOR EACH ROW EXECUTE FUNCTION mf_hdfc.seal_private_review();
CREATE TRIGGER hdfc_original_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON mf_hdfc.source_documents FOR EACH STATEMENT EXECUTE FUNCTION mf_review.reject_rewrite();
CREATE TRIGGER hdfc_batch_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON mf_hdfc.extraction_batches FOR EACH STATEMENT EXECUTE FUNCTION mf_review.reject_rewrite();

-- Remove inherited default ACLs on the NEW objects only, including EXECUTE.
-- Do not change any existing mf_review grants or historical HDFC table ACLs.
DO $$ DECLARE principal text; BEGIN
    REVOKE ALL ON mf_hdfc.source_documents,mf_hdfc.extraction_batches FROM PUBLIC;
    REVOKE ALL ON FUNCTION mf_hdfc.seal_private_review() FROM PUBLIC;
    FOR principal IN SELECT rolname FROM pg_roles WHERE oid<>current_user::regrole LOOP
        EXECUTE format('REVOKE ALL ON mf_hdfc.source_documents,mf_hdfc.extraction_batches FROM %I',principal);
        EXECUTE format('REVOKE ALL ON FUNCTION mf_hdfc.seal_private_review() FROM %I',principal);
    END LOOP;
    IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='mfdata_verified_generator') THEN
        RAISE EXCEPTION 'existing HDFC generator required'; END IF;
    GRANT USAGE ON SCHEMA mf_hdfc TO mfdata_verified_generator;
    GRANT SELECT ON mf_hdfc.source_documents,mf_hdfc.extraction_batches TO mfdata_verified_generator;
    GRANT INSERT(source_id,document) ON mf_hdfc.source_documents TO mfdata_verified_generator;
    GRANT INSERT(batch_id,source_id,document) ON mf_hdfc.extraction_batches TO mfdata_verified_generator;
END $$;
COMMIT;
