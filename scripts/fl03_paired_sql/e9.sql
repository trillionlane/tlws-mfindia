-- SELECT ONLY. Execute only through the already authorized current MFData reader.
-- Run in one repeatable-read, read-only snapshot. Keep complete output private.
-- Candidate UUIDs are intentionally absent; issuer and reviewed PDF label seed the search.
WITH requested(source_row, issuer, source_scheme_label) AS (
  VALUES
    (1,'Aditya Birla Sun Life Mutual Fund','Aditya Birla Sun Life Flexi Cap Fund'),
    (2,'Aditya Birla Sun Life Mutual Fund','Aditya Birla Sun Life Focused Fund'),
    (3,'Axis Mutual Fund','Axis Large Cap Fund'),
    (4,'Bank of India Mutual Fund','Bank of India Flexi Cap Fund'),
    (5,'Choice Mutual Fund','Choice Nifty 50 Index Fund'),
    (6,'Helios Mutual Fund','Helios Flexi Cap Fund'),
    (7,'ITI Mutual Fund','ITI MULTI CAP FUND'),
    (8,'Jio BlackRock Mutual Fund','JioBlackRock Flexi Cap Fund'),
    (9,'Kotak Mahindra Mutual Fund','Kotak Mid Cap Fund'),
    (10,'Old Bridge Mutual Fund','OLD BRIDGE FLEXI CAP FUND'),
    (11,'PGIM India Mutual Fund','PGIM INDIA LARGE CAP FUND'),
    (12,'PPFAS Mutual Fund','Parag Parikh Flexi Cap Fund'),
    (13,'SBI Mutual Fund','SBI FLEXICAP FUND'),
    (14,'SBI Mutual Fund','SBI Focused Fund'),
    (15,'Samco Mutual Fund','Samco Active Momentum Fund'),
    (16,'Shriram Mutual Fund','Shriram Multi Sector Rotation Fund'),
    (17,'Trust Mutual Fund','TRUSTMF FLEXI CAP FUND'),
    (18,'Union Mutual Fund','Union Active Momentum Fund')
), eligible AS (
  SELECT r.source_row,r.issuer,r.source_scheme_label,
         a.amfi_amc_name,f.amfi_scheme_code,f.scheme_name,f.plan_type,
         f.plan_source,f.option_type,f.is_active,f.is_defunct,f.in_scope,
         b.family_id AS durable_family_id, fam.tlws_mf_id AS canonical_family_id,
         fam.base_scheme_name AS canonical_family_name,
         count(*) OVER (PARTITION BY r.source_row) AS issuer_growth_rows
    FROM requested r
    JOIN mf.amcs a ON a.amfi_amc_name = r.issuer
    JOIN mf.funds f ON f.amc_id = a.amc_id
    LEFT JOIN mf_identity.variant_families b ON b.amfi_scheme_code=f.amfi_scheme_code
    LEFT JOIN mf.fund_family fam ON fam.tlws_mf_id=b.family_id
   WHERE f.in_scope AND f.is_active AND NOT f.is_defunct
     AND f.option_type='GROWTH'
     AND (f.plan_type='REGULAR' OR
          (f.plan_type='UNLABELLED' AND NOT f.is_etf AND f.plan_source='NAME'))
)
SELECT * FROM eligible
ORDER BY source_row, scheme_name COLLATE "C", amfi_scheme_code
LIMIT 5001;
-- STOP if 5001 rows, a missing requested source_row, ambiguous label/family,
-- missing durable/canonical ID, or multiple eligible Growth codes in chosen family.
-- An inferred UNLABELLED/NAME row requires explicit provenance review.
-- Compare exact issuer and PDF label witness; never accept by candidate UUID alone.
