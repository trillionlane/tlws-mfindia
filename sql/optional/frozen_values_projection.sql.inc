-- The serving view over the frozen copy: the amc_book_core_projection_v1 block
-- with the overlay relation re-bound to mf_frozen_facts.current_values_frozen
-- and nothing else changed, byte for byte. Executed by a fenced activation
-- only, in the same transaction as the configuration generation that seals it;
-- never by the migration.
DO $$ DECLARE baseline_projection text; overlay_projection text; BEGIN
    SELECT string_agg(CASE
        WHEN attname='amfi_scheme_code' THEN 'b.amfi_scheme_code'
        WHEN attname IN('benchmark_name','benchmark','fund_manager_name','base_expense_ratio','risk_level','aum')
            THEN format('COALESCE((v.values->>%L)::%s,b.%I) AS %I',attname,format_type(atttypid,atttypmod),attname,attname)
        ELSE format('b.%I',attname) END,',' ORDER BY attnum),
        string_agg(CASE
        WHEN attname='amfi_scheme_code' THEN 'v.code AS amfi_scheme_code'
        WHEN attname IN('benchmark_name','benchmark','fund_manager_name','base_expense_ratio','risk_level','aum')
            THEN format('(v.values->>%L)::%s AS %I',attname,format_type(atttypid,atttypmod),attname)
        ELSE format('NULL::%s AS %I',format_type(atttypid,atttypmod),attname) END,',' ORDER BY attnum)
    INTO baseline_projection,overlay_projection
    FROM pg_attribute WHERE attrelid='mf_live_facts.baseline'::regclass
        AND attnum>0 AND NOT attisdropped;
    -- Equivalent to FULL JOIN on the code, but point predicates can reach both
    -- graph branches. Preserve overlay-only rows and every baseline column.
    EXECUTE 'CREATE OR REPLACE VIEW mf_live_facts.resolved AS SELECT '||baseline_projection||
        ' FROM mf_live_facts.baseline b LEFT JOIN mf_frozen_facts.current_values_frozen v ON v.code=b.amfi_scheme_code'||
        ' UNION ALL SELECT '||overlay_projection||
        ' FROM mf_frozen_facts.current_values_frozen v WHERE NOT EXISTS ('||
        'SELECT 1 FROM mf_live_facts.baseline b WHERE b.amfi_scheme_code=v.code)';
END $$;
