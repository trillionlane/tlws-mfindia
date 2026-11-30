-- Additive SIP27 master persistence after tracked 045/048/049/051.
-- 052 is reserved by the separately proposed paired-read API lane.
-- No API/read enrollment, SCH/match mutation, backfill, or activation.

CREATE TABLE mf_nse.sip_configuration (
    singleton boolean PRIMARY KEY CHECK (singleton),
    version text NOT NULL,
    definition_hash text NOT NULL CHECK (definition_hash ~ '^[0-9a-f]{64}$'),
    catalogue_hash text NOT NULL CHECK (catalogue_hash ~ '^[0-9a-f]{64}$')
);

CREATE TABLE mf_nse.sip_artifacts (
    artifact_id uuid PRIMARY KEY,
    artifact_hash text NOT NULL UNIQUE CHECK (artifact_hash ~ '^[0-9a-f]{64}$'),
    content_hash text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    original_bytes bytea NOT NULL,
    byte_length bigint NOT NULL CHECK (
        byte_length > 0 AND byte_length = octet_length(original_bytes)
    ),
    assessed_encoding text,
    assessed_line_ending text,
    retrieved_at timestamptz NOT NULL,
    retrieved_at_literal text NOT NULL CHECK (retrieved_at_literal <> ''),
    provenance jsonb NOT NULL CHECK (jsonb_typeof(provenance) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX sip_artifacts_content_hash_idx
    ON mf_nse.sip_artifacts(content_hash);

CREATE TABLE mf_nse.sip_snapshots (
    snapshot_id uuid PRIMARY KEY,
    source_artifact_id uuid NOT NULL REFERENCES mf_nse.sip_artifacts(artifact_id),
    snapshot_hash text NOT NULL UNIQUE CHECK (snapshot_hash ~ '^[0-9a-f]{64}$'),
    source_date date NOT NULL,
    parser_profile text NOT NULL
        CHECK (parser_profile = 'NSE-SIP27-PRODUCTION-20261129-v1'),
    header text[] NOT NULL CHECK (
        cardinality(header) = 27 AND array_position(header, NULL) IS NULL
    ),
    source_rows integer NOT NULL CHECK (source_rows > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE mf_nse.sip_occurrences (
    snapshot_id uuid NOT NULL REFERENCES mf_nse.sip_snapshots(snapshot_id),
    row_ordinal integer NOT NULL CHECK (row_ordinal > 0),
    source_line integer NOT NULL CHECK (source_line = row_ordinal + 1),
    original_cells text[] NOT NULL CHECK (
        cardinality(original_cells) = 27
        AND array_position(original_cells, NULL) IS NULL
    ),
    PRIMARY KEY (snapshot_id, row_ordinal),
    UNIQUE (snapshot_id, source_line)
);

CREATE TABLE mf_nse.sip_head (
    singleton boolean PRIMARY KEY CHECK (singleton),
    snapshot_id uuid REFERENCES mf_nse.sip_snapshots(snapshot_id),
    generation bigint NOT NULL CHECK (generation >= 0),
    CHECK ((snapshot_id IS NULL) = (generation = 0))
);
INSERT INTO mf_nse.sip_head(singleton, snapshot_id, generation)
VALUES (true, NULL, 0);

CREATE TABLE mf_nse.sip_operations (
    operation_id uuid PRIMARY KEY,
    observation_artifact_id uuid NOT NULL REFERENCES mf_nse.sip_artifacts(artifact_id),
    candidate_snapshot_id uuid REFERENCES mf_nse.sip_snapshots(snapshot_id),
    source_date date NOT NULL,
    retrieved_at timestamptz NOT NULL,
    assessment_outcome text NOT NULL
        CHECK (assessment_outcome IN ('ACCEPTED','HELD_UNSUPPORTED')),
    expected_snapshot_id uuid REFERENCES mf_nse.sip_snapshots(snapshot_id),
    expected_generation bigint NOT NULL CHECK (expected_generation >= 0),
    target_snapshot_id uuid REFERENCES mf_nse.sip_snapshots(snapshot_id),
    target_generation bigint NOT NULL CHECK (target_generation >= 0),
    disposition text NOT NULL
        CHECK (disposition IN ('PUBLISHED','UNCHANGED','HELD')),
    reason text,
    report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((expected_snapshot_id IS NULL) = (expected_generation = 0)),
    CHECK ((target_snapshot_id IS NULL) = (target_generation = 0)),
    CHECK (
        (assessment_outcome = 'HELD_UNSUPPORTED'
            AND candidate_snapshot_id IS NULL AND disposition = 'HELD')
        OR
        (assessment_outcome = 'ACCEPTED' AND candidate_snapshot_id IS NOT NULL)
    ),
    CHECK (
        (disposition = 'PUBLISHED'
            AND reason IS NULL
            AND target_snapshot_id IS NOT DISTINCT FROM candidate_snapshot_id
            AND target_snapshot_id IS DISTINCT FROM expected_snapshot_id
            AND target_generation = expected_generation + 1)
        OR
        (disposition = 'UNCHANGED'
            AND reason IS NULL
            AND target_snapshot_id IS NOT DISTINCT FROM candidate_snapshot_id
            AND target_snapshot_id IS NOT DISTINCT FROM expected_snapshot_id
            AND target_generation = expected_generation)
        OR
        (disposition = 'HELD'
            AND reason IS NOT NULL
            AND reason ~ '^SIP27_[A-Z0-9_]+$'
            AND target_snapshot_id IS NOT DISTINCT FROM expected_snapshot_id
            AND target_generation = expected_generation)
    )
);

REVOKE ALL ON
    mf_nse.sip_configuration,
    mf_nse.sip_artifacts,
    mf_nse.sip_snapshots,
    mf_nse.sip_occurrences,
    mf_nse.sip_head,
    mf_nse.sip_operations
FROM PUBLIC;

GRANT SELECT ON mf_nse.sip_configuration TO mfdata_nse_ingest;
GRANT SELECT, INSERT ON
    mf_nse.sip_artifacts,
    mf_nse.sip_snapshots,
    mf_nse.sip_occurrences,
    mf_nse.sip_operations
TO mfdata_nse_ingest;
GRANT SELECT, UPDATE ON mf_nse.sip_head TO mfdata_nse_ingest;
