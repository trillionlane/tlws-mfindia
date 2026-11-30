-- Fixed paired NSE projection boundary. This migration is executed only by the
-- direct mfdata_nse_owner installer inside the caller's active transaction.
-- It does not enroll a reader, grant canonical access, commit, or repair drift.

CREATE VIEW mf_nse.paired_v2_header
WITH (security_barrier=true, security_invoker=false) AS
SELECT sh.snapshot_id AS source_snapshot_id, sh.generation AS source_generation,
       mh.snapshot_id AS match_snapshot_id, mh.match_run_id,
       mh.source_generation AS paired_source_generation, mh.match_generation,
       ctl.mode, mr.run_hash, mr.matcher_profile, mr.source_sha256,
       mr.canonical_source_sha256, mr.issuer_policy_sha256,
       mr.snapshot_input_sha256, mr.canonical_input_sha256, mr.issuer_input_sha256,
       s.source_date AS filename_generation_date, 'FILENAME'::text AS date_basis,
       s.manifest ->> 'filename' AS filename,
       s.manifest ->> 'retrieved_at_utc' AS retrieved_at_utc,
       s.manifest ->> 'product_review_sha256' AS source_product_review_sha256,
       sa.content_hash AS artifact_sha256, s.schema_version, s.source_rows,
       mr.canonical_variant_count, mr.assessment_count, mr.witness_count,
       mr.confirmed_link_count, mr.confirmed_variant_count,
       mr.unlinked_variant_count,
       mr.report -> 'counts' -> 'assessment_states' AS assessment_state_counts,
       COALESCE(ctl.mode = 'PAIRED_REQUIRED'
         AND sh.snapshot_id = mh.snapshot_id
         AND sh.generation = mh.source_generation
         AND sh.generation > 0 AND mh.match_generation > 0
         AND mr.source_sha256 = sa.content_hash
         AND mr.assessment_count = s.source_rows
         AND mr.confirmed_variant_count + mr.unlinked_variant_count
             = mr.canonical_variant_count, false) AS pair_consistent
FROM (VALUES (true)) AS seed(singleton)
LEFT JOIN mf_nse.source_head sh USING (singleton)
LEFT JOIN mf_nse.route_match_head mh USING (singleton)
LEFT JOIN mf_nse.route_match_publication_control ctl USING (singleton)
LEFT JOIN mf_nse.route_match_runs mr
  ON (mr.match_run_id, mr.snapshot_id) = (mh.match_run_id, mh.snapshot_id)
LEFT JOIN mf_nse.snapshots s ON s.snapshot_id = sh.snapshot_id
LEFT JOIN mf_nse.source_artifacts sa ON sa.artifact_id = s.artifact_id;

CREATE VIEW mf_nse.paired_v2_variants
WITH (security_barrier=true, security_invoker=false) AS
SELECT h.snapshot_id,h.match_run_id,h.source_generation,h.match_generation,
       v.variant_key,v.amc_id,v.amfi_scheme_code,v.durable_family_id,
       v.option_type,v.periodicity,v.isin_growth_or_div_payout,
       v.isin_div_reinvest,v.match_scope,
       vr.state AS variant_state,vr.reason AS variant_reason,
       vr.confirmed_occurrence_count,vr.witness_occurrence_count
FROM mf_nse.route_match_head h
JOIN mf_nse.route_match_variants v ON v.match_run_id = h.match_run_id
LEFT JOIN mf_nse.route_match_variant_results vr
  ON (vr.match_run_id,vr.variant_key) = (v.match_run_id,v.variant_key);

CREATE VIEW mf_nse.paired_v2_occurrences
WITH (security_barrier=true, security_invoker=false) AS
SELECT o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation,
       o.row_ordinal,o.source_line,o.original_cells,o.field_holds,
       o.provider_amc_code,o.assessment_state,o.assessment_reason,
       o.confirmed_variant_key,o.confirmed_isin_slot,o.confirmed_amc_id,
       o.confirmed_amfi_scheme_code,o.transaction_eligibility,
       o.runtime_activation,o.source_sha256,
       o.original_cells ->> 27 AS literal_nse_reinvestment_flag,
       i.state AS issuer_state,i.amc_id AS issuer_amc_id,
       pg_catalog.encode(pg_catalog.sha256(
         pg_catalog.convert_to(i.evidence_ref,'UTF8')),'hex')
           AS issuer_evidence_reference_sha256,
       m.disposition AS source_product_review_disposition,
       pg_catalog.encode(pg_catalog.sha256(
         pg_catalog.convert_to(m.reason,'UTF8')),'hex')
           AS source_product_review_reason_sha256
FROM mf_nse.route_match_current_occurrences o
LEFT JOIN mf_nse.route_match_issuer_references i
  ON (i.match_run_id,i.provider_amc_code)=(o.match_run_id,o.provider_amc_code)
LEFT JOIN mf_nse.variant_mappings m
  ON (m.snapshot_id,m.row_ordinal)=(o.snapshot_id,o.row_ordinal);

CREATE VIEW mf_nse.paired_v2_witnesses
WITH (security_barrier=true, security_invoker=false) AS
SELECT w.snapshot_id,w.match_run_id,w.source_generation,w.match_generation,
       w.row_ordinal,w.source_line,w.variant_key,w.matched_isin_slot,
       w.matched_isin,w.issuer_gate,w.confirmed,
       v.amc_id AS pinned_amc_id,v.amfi_scheme_code AS pinned_amfi_scheme_code,
       v.durable_family_id AS pinned_durable_family_id,
       v.option_type AS pinned_option_type,v.periodicity AS pinned_periodicity,
       v.isin_growth_or_div_payout AS pinned_isin_growth_or_div_payout,
       v.isin_div_reinvest AS pinned_isin_div_reinvest,
       v.match_scope AS pinned_match_scope
FROM mf_nse.route_match_current_witnesses w
LEFT JOIN mf_nse.route_match_variants v
  ON (v.match_run_id,v.variant_key)=(w.match_run_id,w.variant_key);

REVOKE ALL ON mf_nse.paired_v2_header, mf_nse.paired_v2_variants,
    mf_nse.paired_v2_occurrences, mf_nse.paired_v2_witnesses
    FROM PUBLIC, mfdata_verified_reader;
GRANT USAGE ON SCHEMA mf_nse TO mfdata_verified_reader;
GRANT SELECT ON mf_nse.paired_v2_header, mf_nse.paired_v2_variants,
    mf_nse.paired_v2_occurrences, mf_nse.paired_v2_witnesses
    TO mfdata_verified_reader;
