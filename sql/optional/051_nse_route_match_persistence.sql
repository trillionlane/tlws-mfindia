-- Additive NSE route-match persistence after tracked 045/048/049.
-- No backfill, enrollment, canonical mutation, or runtime activation.

CREATE TABLE mf_nse.route_match_runs (
    match_run_id uuid PRIMARY KEY,
    snapshot_id uuid NOT NULL REFERENCES mf_nse.snapshots(snapshot_id),
    run_hash text NOT NULL UNIQUE CHECK (run_hash ~ '^[0-9a-f]{64}$'),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    canonical_source_sha256 text NOT NULL CHECK (canonical_source_sha256 ~ '^[0-9a-f]{64}$'),
    issuer_policy_sha256 text NOT NULL CHECK (issuer_policy_sha256 ~ '^[0-9a-f]{64}$'),
    matcher_profile text NOT NULL CHECK (matcher_profile = 'nse-route-match-v1'),
    snapshot_input_sha256 text NOT NULL CHECK (snapshot_input_sha256 ~ '^[0-9a-f]{64}$'),
    canonical_input_sha256 text NOT NULL CHECK (canonical_input_sha256 ~ '^[0-9a-f]{64}$'),
    issuer_input_sha256 text NOT NULL CHECK (issuer_input_sha256 ~ '^[0-9a-f]{64}$'),
    canonical_variant_count integer NOT NULL CHECK (canonical_variant_count >= 0),
    assessment_count integer NOT NULL CHECK (assessment_count > 0),
    witness_count integer NOT NULL CHECK (witness_count >= 0),
    confirmed_link_count integer NOT NULL CHECK (confirmed_link_count >= 0),
    confirmed_variant_count integer NOT NULL CHECK (confirmed_variant_count >= 0),
    unlinked_variant_count integer NOT NULL CHECK (unlinked_variant_count >= 0),
    report jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (match_run_id, snapshot_id),
    UNIQUE (snapshot_id, run_hash),
    CHECK (confirmed_link_count <= assessment_count),
    CHECK (confirmed_variant_count + unlinked_variant_count = canonical_variant_count),
    CHECK (confirmed_variant_count <= confirmed_link_count)
);

CREATE TABLE mf_nse.route_match_issuer_references (
    match_run_id uuid NOT NULL REFERENCES mf_nse.route_match_runs(match_run_id),
    provider_amc_code text NOT NULL,
    state text NOT NULL CHECK (state IN ('APPROVED','HELD','EXCLUDED','MISSING')),
    amc_id integer,
    reason text NOT NULL,
    evidence_ref text NOT NULL,
    PRIMARY KEY (match_run_id, provider_amc_code),
    CHECK (state <> 'APPROVED' OR amc_id IS NOT NULL)
);

CREATE TABLE mf_nse.route_match_operations (
    operation_id uuid PRIMARY KEY,
    operation_kind text NOT NULL
        CHECK (operation_kind IN ('INITIAL_PAIR','SOURCE_AND_MATCH','MATCH_ONLY')),
    expected_source_snapshot_id uuid,
    expected_source_generation bigint NOT NULL CHECK (expected_source_generation >= 0),
    expected_match_run_id uuid,
    expected_match_generation bigint NOT NULL CHECK (expected_match_generation >= 0),
    target_source_snapshot_id uuid NOT NULL,
    target_source_generation bigint NOT NULL CHECK (target_source_generation > 0),
    target_match_run_id uuid NOT NULL,
    target_match_generation bigint NOT NULL CHECK (target_match_generation > 0),
    disposition text NOT NULL CHECK (disposition IN ('PUBLISHED','UNCHANGED')),
    report jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((expected_source_snapshot_id IS NULL) = (expected_source_generation = 0)),
    CHECK ((expected_match_run_id IS NULL) = (expected_match_generation = 0)),
    CHECK (
        (operation_kind = 'INITIAL_PAIR'
            AND disposition = 'PUBLISHED'
            AND expected_source_snapshot_id IS NOT NULL
            AND expected_match_run_id IS NULL
            AND target_source_snapshot_id IS NOT DISTINCT FROM expected_source_snapshot_id
            AND target_source_generation = expected_source_generation
            AND target_match_generation = 1)
        OR
        (operation_kind = 'SOURCE_AND_MATCH'
            AND disposition = 'PUBLISHED'
            AND target_source_snapshot_id IS DISTINCT FROM expected_source_snapshot_id
            AND target_source_generation = expected_source_generation + 1
            AND target_match_run_id IS DISTINCT FROM expected_match_run_id
            AND target_match_generation = expected_match_generation + 1)
        OR
        (operation_kind = 'MATCH_ONLY'
            AND expected_source_snapshot_id IS NOT NULL
            AND expected_match_run_id IS NOT NULL
            AND target_source_snapshot_id IS NOT DISTINCT FROM expected_source_snapshot_id
            AND target_source_generation = expected_source_generation
            AND (
                (disposition = 'PUBLISHED'
                    AND target_match_run_id IS DISTINCT FROM expected_match_run_id
                    AND target_match_generation = expected_match_generation + 1)
                OR
                (disposition = 'UNCHANGED'
                    AND target_match_run_id IS NOT DISTINCT FROM expected_match_run_id
                    AND target_match_generation = expected_match_generation)
            ))
    ),
    FOREIGN KEY (expected_source_snapshot_id)
        REFERENCES mf_nse.snapshots(snapshot_id),
    FOREIGN KEY (expected_match_run_id)
        REFERENCES mf_nse.route_match_runs(match_run_id),
    FOREIGN KEY (target_match_run_id, target_source_snapshot_id)
        REFERENCES mf_nse.route_match_runs(match_run_id, snapshot_id),
    UNIQUE (operation_id, target_source_snapshot_id, target_source_generation,
        target_match_run_id, target_match_generation)
);

CREATE TABLE mf_nse.route_match_variants (
    match_run_id uuid NOT NULL REFERENCES mf_nse.route_match_runs(match_run_id),
    variant_key text NOT NULL,
    amc_id integer NOT NULL,
    amfi_scheme_code integer NOT NULL,
    durable_family_id text NOT NULL,
    option_type text NOT NULL,
    periodicity text,
    isin_growth_or_div_payout text,
    isin_div_reinvest text,
    match_scope text NOT NULL CHECK (match_scope = 'IN_SCOPE'),
    PRIMARY KEY (match_run_id, variant_key),
    CHECK (isin_growth_or_div_payout IS NULL OR isin_growth_or_div_payout ~ '^[A-Z0-9]{12}$'),
    CHECK (isin_div_reinvest IS NULL OR isin_div_reinvest ~ '^[A-Z0-9]{12}$')
);

CREATE TABLE mf_nse.route_match_assessments (
    match_run_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    row_ordinal integer NOT NULL CHECK (row_ordinal > 0),
    provider_amc_code text NOT NULL,
    state text NOT NULL CHECK (state IN ('CONFIRMED','HELD','UNMATCHED')),
    reason text NOT NULL,
    candidate_signals jsonb NOT NULL,
    transaction_eligibility text NOT NULL CHECK (transaction_eligibility = 'NOT_ESTABLISHED'),
    runtime_activation text NOT NULL CHECK (runtime_activation = 'NOT_EVALUATED'),
    PRIMARY KEY (match_run_id, row_ordinal),
    UNIQUE (match_run_id, snapshot_id, row_ordinal),
    FOREIGN KEY (match_run_id, snapshot_id)
        REFERENCES mf_nse.route_match_runs(match_run_id, snapshot_id),
    FOREIGN KEY (snapshot_id, row_ordinal)
        REFERENCES mf_nse.sch_rows(snapshot_id, row_ordinal),
    FOREIGN KEY (match_run_id, provider_amc_code)
        REFERENCES mf_nse.route_match_issuer_references(match_run_id, provider_amc_code)
);

CREATE TABLE mf_nse.route_match_witnesses (
    match_run_id uuid NOT NULL,
    row_ordinal integer NOT NULL,
    variant_key text NOT NULL,
    matched_isin_slot text NOT NULL
        CHECK (matched_isin_slot IN ('GROWTH_OR_DIV_PAYOUT','DIV_REINVEST')),
    matched_isin text NOT NULL CHECK (matched_isin ~ '^[A-Z0-9]{12}$'),
    issuer_gate text NOT NULL
        CHECK (issuer_gate IN ('PASS','ISSUER_NOT_APPROVED','CROSS_ISSUER')),
    PRIMARY KEY (match_run_id, row_ordinal, variant_key, matched_isin_slot),
    FOREIGN KEY (match_run_id, row_ordinal)
        REFERENCES mf_nse.route_match_assessments(match_run_id, row_ordinal),
    FOREIGN KEY (match_run_id, variant_key)
        REFERENCES mf_nse.route_match_variants(match_run_id, variant_key)
);

CREATE TABLE mf_nse.route_match_links (
    match_run_id uuid NOT NULL,
    row_ordinal integer NOT NULL,
    variant_key text NOT NULL,
    matched_isin_slot text NOT NULL
        CHECK (matched_isin_slot IN ('GROWTH_OR_DIV_PAYOUT','DIV_REINVEST')),
    link_basis text NOT NULL CHECK (link_basis = 'APPROVED_ISSUER_EXACT_VARIANT_SLOT'),
    transaction_eligibility text NOT NULL CHECK (transaction_eligibility = 'NOT_ESTABLISHED'),
    runtime_activation text NOT NULL CHECK (runtime_activation = 'NOT_EVALUATED'),
    PRIMARY KEY (match_run_id, row_ordinal),
    FOREIGN KEY (match_run_id, row_ordinal)
        REFERENCES mf_nse.route_match_assessments(match_run_id, row_ordinal),
    FOREIGN KEY (match_run_id, row_ordinal, variant_key, matched_isin_slot)
        REFERENCES mf_nse.route_match_witnesses
            (match_run_id, row_ordinal, variant_key, matched_isin_slot)
);

CREATE TABLE mf_nse.route_match_variant_results (
    match_run_id uuid NOT NULL,
    variant_key text NOT NULL,
    state text NOT NULL CHECK (state IN ('LINKED','UNLINKED')),
    reason text NOT NULL,
    confirmed_occurrence_count integer NOT NULL CHECK (confirmed_occurrence_count >= 0),
    witness_occurrence_count integer NOT NULL CHECK (witness_occurrence_count >= 0),
    PRIMARY KEY (match_run_id, variant_key),
    FOREIGN KEY (match_run_id, variant_key)
        REFERENCES mf_nse.route_match_variants(match_run_id, variant_key),
    CHECK ((state = 'LINKED' AND confirmed_occurrence_count > 0)
        OR (state = 'UNLINKED' AND confirmed_occurrence_count = 0))
);

CREATE TABLE mf_nse.route_match_head (
    singleton boolean PRIMARY KEY CHECK (singleton),
    snapshot_id uuid,
    match_run_id uuid,
    source_generation bigint NOT NULL CHECK (source_generation >= 0),
    match_generation bigint NOT NULL CHECK (match_generation >= 0),
    CHECK ((snapshot_id IS NULL) = (match_run_id IS NULL)),
    FOREIGN KEY (match_run_id, snapshot_id)
        REFERENCES mf_nse.route_match_runs(match_run_id, snapshot_id)
);
INSERT INTO mf_nse.route_match_head
    (singleton, snapshot_id, match_run_id, source_generation, match_generation)
VALUES (true, NULL, NULL, 0, 0);

CREATE TABLE mf_nse.route_match_publication_control (
    singleton boolean PRIMARY KEY CHECK (singleton),
    mode text NOT NULL CHECK (mode IN ('LEGACY_SOURCE_ONLY','PAIRED_REQUIRED')),
    enabled_operation_id uuid,
    enabled_snapshot_id uuid,
    enabled_source_generation bigint,
    enabled_match_run_id uuid,
    enabled_match_generation bigint,
    enabled_at timestamptz,
    CHECK (
        (mode = 'LEGACY_SOURCE_ONLY' AND enabled_operation_id IS NULL
            AND enabled_snapshot_id IS NULL AND enabled_source_generation IS NULL
            AND enabled_match_run_id IS NULL AND enabled_match_generation IS NULL
            AND enabled_at IS NULL)
        OR
        (mode = 'PAIRED_REQUIRED' AND enabled_operation_id IS NOT NULL
            AND enabled_snapshot_id IS NOT NULL AND enabled_source_generation IS NOT NULL
            AND enabled_match_run_id IS NOT NULL AND enabled_match_generation IS NOT NULL
            AND enabled_at IS NOT NULL)
    ),
    FOREIGN KEY (enabled_operation_id, enabled_snapshot_id, enabled_source_generation,
        enabled_match_run_id, enabled_match_generation)
        REFERENCES mf_nse.route_match_operations
            (operation_id, target_source_snapshot_id, target_source_generation,
             target_match_run_id, target_match_generation)
);
INSERT INTO mf_nse.route_match_publication_control
    (singleton, mode, enabled_operation_id, enabled_snapshot_id, enabled_source_generation,
     enabled_match_run_id, enabled_match_generation, enabled_at)
VALUES (true, 'LEGACY_SOURCE_ONLY', NULL, NULL, NULL, NULL, NULL, NULL);

-- One-way enablement and immutable enabling provenance. Normal publication never
-- updates this row after paired mode is enabled.
CREATE FUNCTION mf_nse.enforce_route_match_control_transition()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    enable_kind text;
    enable_disposition text;
    source_snapshot uuid;
    source_generation_value bigint;
    match_snapshot uuid;
    match_run uuid;
    match_source_generation bigint;
    match_generation_value bigint;
BEGIN
    IF OLD.mode = 'PAIRED_REQUIRED' THEN
        RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation',
            MESSAGE = 'ROUTE_MATCH_CONTROL_ALREADY_ENABLED';
    END IF;
    IF OLD.mode <> 'LEGACY_SOURCE_ONLY' OR NEW.mode <> 'PAIRED_REQUIRED' THEN
        RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation',
            MESSAGE = 'ROUTE_MATCH_CONTROL_TRANSITION_INVALID';
    END IF;
    IF NEW.enabled_operation_id IS NULL OR NEW.enabled_snapshot_id IS NULL
       OR NEW.enabled_source_generation IS NULL OR NEW.enabled_match_run_id IS NULL
       OR NEW.enabled_match_generation IS NULL OR NEW.enabled_at IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = 'not_null_violation',
            MESSAGE = 'ROUTE_MATCH_ENABLEMENT_INCOMPLETE';
    END IF;
    SELECT operation_kind, disposition
      INTO enable_kind, enable_disposition
      FROM mf_nse.route_match_operations
     WHERE operation_id = NEW.enabled_operation_id
       AND target_source_snapshot_id = NEW.enabled_snapshot_id
       AND target_source_generation = NEW.enabled_source_generation
       AND target_match_run_id = NEW.enabled_match_run_id
       AND target_match_generation = NEW.enabled_match_generation;
    IF enable_kind IS NULL
       OR enable_kind NOT IN ('INITIAL_PAIR','SOURCE_AND_MATCH')
       OR enable_disposition <> 'PUBLISHED' THEN
        RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation',
            MESSAGE = 'ROUTE_MATCH_ENABLEMENT_OPERATION_INVALID';
    END IF;
    SELECT snapshot_id, generation
      INTO STRICT source_snapshot, source_generation_value
      FROM mf_nse.source_head WHERE singleton;
    SELECT snapshot_id, match_run_id, source_generation, match_generation
      INTO STRICT match_snapshot, match_run, match_source_generation, match_generation_value
      FROM mf_nse.route_match_head WHERE singleton;
    IF (NEW.enabled_snapshot_id, NEW.enabled_source_generation,
        NEW.enabled_match_run_id, NEW.enabled_match_generation)
       IS DISTINCT FROM
       (source_snapshot, source_generation_value, match_run, match_generation_value)
       OR match_snapshot IS DISTINCT FROM source_snapshot
       OR match_source_generation IS DISTINCT FROM source_generation_value THEN
        RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation',
            MESSAGE = 'ROUTE_MATCH_ENABLEMENT_PAIR_DIFFERS';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER route_match_control_one_way
BEFORE UPDATE ON mf_nse.route_match_publication_control
FOR EACH ROW EXECUTE FUNCTION mf_nse.enforce_route_match_control_transition();

-- Narrow consistency guard, SECURITY INVOKER. In legacy mode it is a no-op.
-- In paired mode it validates final transaction state at constraint-check/commit
-- time, so neither an old source-only caller nor a direct head update can leave
-- source_head and route_match_head on different snapshots/generations.
CREATE FUNCTION mf_nse.assert_route_match_paired_heads()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    control_mode text;
    source_snapshot uuid;
    source_generation_value bigint;
    match_snapshot uuid;
    match_source_generation bigint;
BEGIN
    SELECT mode INTO STRICT control_mode
      FROM mf_nse.route_match_publication_control WHERE singleton;
    IF control_mode = 'LEGACY_SOURCE_ONLY' THEN
        RETURN NULL;
    END IF;
    SELECT snapshot_id, generation
      INTO STRICT source_snapshot, source_generation_value
      FROM mf_nse.source_head WHERE singleton;
    SELECT snapshot_id, source_generation
      INTO STRICT match_snapshot, match_source_generation
      FROM mf_nse.route_match_head WHERE singleton;
    IF source_snapshot IS DISTINCT FROM match_snapshot
       OR source_generation_value IS DISTINCT FROM match_source_generation THEN
        RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation',
            MESSAGE = 'ROUTE_MATCH_PAIRED_HEADS_DIFFER';
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER route_match_guard_source_head
AFTER INSERT OR UPDATE ON mf_nse.source_head
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION mf_nse.assert_route_match_paired_heads();

CREATE CONSTRAINT TRIGGER route_match_guard_match_head
AFTER INSERT OR UPDATE ON mf_nse.route_match_head
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION mf_nse.assert_route_match_paired_heads();

CREATE CONSTRAINT TRIGGER route_match_guard_control
AFTER INSERT OR UPDATE ON mf_nse.route_match_publication_control
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION mf_nse.assert_route_match_paired_heads();

CREATE VIEW mf_nse.route_match_current_occurrences WITH (security_barrier=true) AS
SELECT
    h.snapshot_id,
    h.match_run_id,
    h.source_generation,
    h.match_generation,
    a.row_ordinal,
    a.row_ordinal + 1 AS source_line,
    r.original_cells,
    r.field_holds,
    a.provider_amc_code,
    a.state AS assessment_state,
    a.reason AS assessment_reason,
    a.candidate_signals,
    l.variant_key AS confirmed_variant_key,
    l.matched_isin_slot AS confirmed_isin_slot,
    v.amc_id AS confirmed_amc_id,
    v.amfi_scheme_code AS confirmed_amfi_scheme_code,
    a.transaction_eligibility,
    a.runtime_activation,
    sa.content_hash AS source_sha256
FROM mf_nse.route_match_head h
JOIN mf_nse.route_match_runs mr
  ON (mr.match_run_id, mr.snapshot_id) = (h.match_run_id, h.snapshot_id)
JOIN mf_nse.route_match_assessments a
  ON (a.match_run_id, a.snapshot_id) = (mr.match_run_id, mr.snapshot_id)
JOIN mf_nse.sch_rows r
  ON (r.snapshot_id, r.row_ordinal) = (a.snapshot_id, a.row_ordinal)
JOIN mf_nse.snapshots s
  ON s.snapshot_id = h.snapshot_id
JOIN mf_nse.source_artifacts sa
  ON sa.artifact_id = s.artifact_id
LEFT JOIN mf_nse.route_match_links l
  ON (l.match_run_id, l.row_ordinal) = (a.match_run_id, a.row_ordinal)
LEFT JOIN mf_nse.route_match_variants v
  ON (v.match_run_id, v.variant_key) = (l.match_run_id, l.variant_key);

CREATE VIEW mf_nse.route_match_current_witnesses WITH (security_barrier=true) AS
SELECT
    h.snapshot_id,
    h.match_run_id,
    h.source_generation,
    h.match_generation,
    w.row_ordinal,
    w.row_ordinal + 1 AS source_line,
    w.variant_key,
    w.matched_isin_slot,
    w.matched_isin,
    w.issuer_gate,
    (l.variant_key IS NOT NULL) AS confirmed
FROM mf_nse.route_match_head h
JOIN mf_nse.route_match_witnesses w USING (match_run_id)
LEFT JOIN mf_nse.route_match_links l
  ON (l.match_run_id, l.row_ordinal, l.variant_key, l.matched_isin_slot)
   = (w.match_run_id, w.row_ordinal, w.variant_key, w.matched_isin_slot);

REVOKE ALL ON mf_nse.route_match_runs, mf_nse.route_match_issuer_references,
    mf_nse.route_match_operations, mf_nse.route_match_publication_control,
    mf_nse.route_match_variants, mf_nse.route_match_assessments,
    mf_nse.route_match_witnesses, mf_nse.route_match_links,
    mf_nse.route_match_variant_results, mf_nse.route_match_head,
    mf_nse.route_match_current_occurrences, mf_nse.route_match_current_witnesses
    FROM PUBLIC, mfdata_verified_reader;
REVOKE ALL ON FUNCTION mf_nse.assert_route_match_paired_heads()
    FROM PUBLIC, mfdata_verified_reader;
REVOKE ALL ON FUNCTION mf_nse.enforce_route_match_control_transition()
    FROM PUBLIC, mfdata_verified_reader;

GRANT USAGE ON SCHEMA mf_nse TO mfdata_nse_ingest;
GRANT SELECT, INSERT ON mf_nse.route_match_runs,
    mf_nse.route_match_issuer_references, mf_nse.route_match_operations,
    mf_nse.route_match_variants,
    mf_nse.route_match_assessments, mf_nse.route_match_witnesses,
    mf_nse.route_match_links, mf_nse.route_match_variant_results
    TO mfdata_nse_ingest;
GRANT SELECT, UPDATE ON mf_nse.route_match_head TO mfdata_nse_ingest;
GRANT SELECT, UPDATE ON mf_nse.route_match_publication_control TO mfdata_nse_ingest;
GRANT EXECUTE ON FUNCTION mf_nse.assert_route_match_paired_heads()
    TO mfdata_nse_ingest;
GRANT EXECUTE ON FUNCTION mf_nse.enforce_route_match_control_transition()
    TO mfdata_nse_ingest;
GRANT SELECT ON mf_nse.route_match_current_occurrences,
    mf_nse.route_match_current_witnesses TO mfdata_nse_ingest;
