-- Diagnostic only; same authorized REPEATABLE READ READ ONLY snapshot as E9
-- and the identity queries. Private output. No implied market-day expectation.

SELECT pg_current_snapshot()::text AS reader_snapshot,
       nav_last, dataset_version
FROM mf.dataset_summary WHERE singleton;

SELECT pg_current_snapshot()::text AS reader_snapshot,
       n.nav_date,
       extract(isodow FROM n.nav_date)::integer AS iso_weekday,
       count(*) AS committed_price_keys,
       count(*) FILTER (WHERE f.in_scope) AS currently_in_scope_price_keys,
       count(*) FILTER (WHERE NOT f.in_scope) AS currently_out_of_scope_price_keys
FROM mf.nav_history n JOIN mf.funds f USING (amfi_scheme_code)
WHERE n.nav_date BETWEEN date '2026-12-05' AND date '2026-12-20'
GROUP BY n.nav_date
ORDER BY n.nav_date;

SELECT pg_current_snapshot()::text AS reader_snapshot,
       fetched_at, entity_key, content_hash, content_bytes,
       records_in, records_ok
FROM mf.source_metadata
WHERE source='AMFI' AND entity_kind='NAV_HISTORY'
  AND entity_key LIKE 'navall-prices:%'
  AND fetched_at >= timestamptz '2026-12-05T00:00:00Z'
  AND fetched_at < timestamptz '2026-12-20T01:00:00Z'
ORDER BY fetched_at
LIMIT 65;

-- This proves committed-key counts by source date, not which NAVs should exist.
-- Weekend/holiday dates can contain valid overnight/liquid-fund rows; current
-- in_scope is not historical lifecycle status. Exact missing (scheme,date)
-- keys require source-backed AMFI history observations compared with persisted
-- keys. The existing read-only recover_nav_gap.py plan covers <=14 days per
-- invocation: 05-18 Dec (14 days), then 19-20 Dec (2 days), three disjoint
-- official scheme-type reports per window. Never pass --apply for diagnosis.
