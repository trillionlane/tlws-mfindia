-- Opt-in, with the NAV refresh v2 rollout. A row is one reviewed, exact AMFI
-- identity transition that family_continuity.resolve() would otherwise hold:
-- the option label and both ISIN slots, before and after. Issuer and plan are
-- never covered. A NULL ISIN slot is the empty slot, matching Variant.isins, so
-- the unique key treats NULL as a value; a primary key, which cannot, is not used.
BEGIN;

DO $$
BEGIN
    IF NOT pg_try_advisory_xact_lock(1413423425, 1) THEN
        RAISE EXCEPTION 'another governed NAV operation is running';
    END IF;
END
$$;

CREATE TABLE mf_identity.catalogue_dispositions (
    amfi_scheme_code integer NOT NULL,
    old_option text NOT NULL,
    old_isin_payout text,
    old_isin_reinvest text,
    new_option text NOT NULL,
    new_isin_payout text,
    new_isin_reinvest text,
    reason text NOT NULL,
    evidence text NOT NULL,
    approved_by text NOT NULL,
    source_hash text NOT NULL CHECK (source_hash ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (amfi_scheme_code, old_option, new_option,
                               old_isin_payout, old_isin_reinvest,
                               new_isin_payout, new_isin_reinvest),
    CHECK ((old_option, old_isin_payout, old_isin_reinvest)
           IS DISTINCT FROM (new_option, new_isin_payout, new_isin_reinvest))
);

-- Only the owner records a disposition. The refresh runtime reads them.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mfdata_ingest') THEN
        GRANT USAGE ON SCHEMA mf_identity TO mfdata_ingest;
        GRANT SELECT ON mf_identity.catalogue_dispositions TO mfdata_ingest;
    END IF;
END
$$;

COMMIT;
