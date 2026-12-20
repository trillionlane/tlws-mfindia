-- Read only. Run in the SAME REPEATABLE READ transaction as the existing E9
-- READER_QUERY.sql, under an already-authorized current MFData reader.
-- Keep the rows private. Do not treat this as an AMFI source-byte archive.

SELECT pg_current_snapshot()::text AS nav_reader_snapshot,
       source_hash, source_date, observed_at, reasons
FROM mf_identity.catalogue_holds
WHERE source_hash = '634e12b008cda37a97588b8e7866a1c1c077f1036ced0b2d169cd4c2455b3ee8'
ORDER BY source_date DESC, observed_at DESC
LIMIT 2;

WITH requested(code) AS (VALUES
  (134026), (136110), (144836), (144839), (145044), (145051),
  (146960), (146962), (148505), (148508), (150569), (150573),
  (151533), (152315), (152316), (152674), (152676), (153670),
  (153671), (154855), (154856), (154866), (154867), (154868),
  (154869)
)
SELECT pg_current_snapshot()::text AS nav_reader_snapshot,
       r.code AS requested_amfi_code,
       f.amfi_scheme_code AS committed_amfi_code,
       a.amfi_amc_name AS committed_issuer,
       f.scheme_name AS committed_scheme_name,
       f.plan_type AS committed_plan,
       f.option_type AS committed_option,
       f.isin_growth_or_div_payout AS committed_isin_primary,
       f.isin_div_reinvest AS committed_isin_reinvest,
       f.in_scope, f.is_defunct,
       v.group_key AS committed_family_key,
       fam.tlws_mf_id AS committed_family_id,
       count(*) OVER () AS requested_rows
FROM requested r
LEFT JOIN mf.funds f ON f.amfi_scheme_code = r.code
LEFT JOIN mf.amcs a ON a.amc_id = f.amc_id
LEFT JOIN mf.fund_variants v ON v.amfi_scheme_code = f.amfi_scheme_code
LEFT JOIN mf.fund_family fam ON fam.group_key = v.group_key
ORDER BY r.code
LIMIT 26;

-- Require exactly 25 distinct requested rows, at most one matching hold record,
-- and the expected reason/code roster. A null committed code remains an explicit
-- unresolved row. The same snapshot token must appear in both NAV sections.
