-- Diagnostic only. Execute these two SELECTs in the same REPEATABLE READ
-- READ ONLY transaction as E9 and NAV_IDENTITY_READ.sql. Save each table
-- separately as private CSV with headers; no public logs or artifacts.
-- STOP if either cap is reached or any duplicate key appears.

SELECT pg_current_snapshot()::text AS reader_snapshot,
       f.amfi_scheme_code,
       COALESCE(v.group_key, '') AS group_key,
       a.amfi_amc_name,
       f.plan_type,
       f.option_type,
       f.isin_growth_or_div_payout,
       f.isin_div_reinvest,
       f.scheme_name,
       f.in_scope,
       f.is_defunct,
       count(*) OVER () AS total_rows
FROM mf.funds f
JOIN mf.amcs a USING (amc_id)
LEFT JOIN mf.fund_variants v USING (amfi_scheme_code)
ORDER BY f.amfi_scheme_code
LIMIT 20001;

SELECT pg_current_snapshot()::text AS reader_snapshot,
       group_key, tlws_mf_id,
       count(*) OVER () AS total_rows
FROM mf.fund_family
ORDER BY group_key COLLATE "C"
LIMIT 5001;

-- The full projection is needed because family_continuity.resolve checks
-- membership and family-key consistency across the whole catalogue. The
-- preceding 25-code query alone cannot reproduce that resolver faithfully.
