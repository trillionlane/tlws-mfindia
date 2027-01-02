-- Frozen official values: one evaluation of mf_live_facts.current_values,
-- served by the facade until the next freeze. Additive and reversible: no row
-- of any existing table changes, and the live graph is untouched until a
-- fenced activation re-binds mf_live_facts.resolved to the frozen copy
-- (frozen_values_projection.sql.inc) and seals that as a new configuration
-- generation.
BEGIN;
CREATE SCHEMA mf_frozen_facts;
REVOKE ALL ON SCHEMA mf_frozen_facts FROM PUBLIC;

-- The serving copy. Written only by swap_frozen_values, which alone sets the
-- transaction-local mark the immutability trigger accepts.
-- configuration_generation: the generation the copy was frozen under.
-- source_hash: the input fence fingerprint at evaluation time, over the live
-- graph excluding this schema's own relations. refreshed_at: the swap time.
CREATE TABLE mf_frozen_facts.current_values_frozen (
    code integer PRIMARY KEY,
    values jsonb NOT NULL,
    configuration_generation integer NOT NULL REFERENCES mf_live_facts.configuration(generation),
    source_hash text NOT NULL CHECK(source_hash ~ '^[0-9a-f]{64}$'),
    refreshed_at timestamptz NOT NULL DEFAULT now()
);
-- Where one evaluation lands before the swap. Owner-writable, emptied by the
-- swap, read by no view.
CREATE TABLE mf_frozen_facts.current_values_staging (
    code integer PRIMARY KEY,
    values jsonb NOT NULL
);

CREATE FUNCTION mf_frozen_facts.reject_unless_swap() RETURNS trigger
LANGUAGE plpgsql AS $$ BEGIN
    IF current_setting('mf_frozen_facts.swap',true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'frozen current values change only through swap_frozen_values';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER frozen_values_immutable BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE
    ON mf_frozen_facts.current_values_frozen FOR EACH STATEMENT
    EXECUTE FUNCTION mf_frozen_facts.reject_unless_swap();

-- The one write path. Security definer, executable by the owner alone: no
-- EXECUTE is granted to any role. The caller holds the navigation data lock,
-- has verified the activation fence and, for a generation advance, has inserted
-- the new configuration row in this same transaction. Replaces the serving copy
-- whole, so readers see the previous copy until commit. An empty evaluation
-- never replaces the copy: that is a fault to surface, not a state to serve.
CREATE FUNCTION mf_frozen_facts.swap_frozen_values(generation integer, source_hash text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,mf_frozen_facts AS $$
DECLARE moved integer;
BEGIN
    IF session_user NOT IN ('postgres','mfdata_admin') THEN
        RAISE EXCEPTION 'direct frozen-values owner required';
    END IF;
    IF source_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'input fence fingerprint required';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM mf_live_facts.configuration c WHERE c.generation=swap_frozen_values.generation) THEN
        RAISE EXCEPTION 'an installed configuration generation is required';
    END IF;
    IF NOT EXISTS(SELECT 1 FROM mf_frozen_facts.current_values_staging) THEN
        RAISE EXCEPTION 'nothing is staged: an empty evaluation never replaces the serving copy';
    END IF;
    PERFORM set_config('mf_frozen_facts.swap','on',true);
    DELETE FROM mf_frozen_facts.current_values_frozen;
    INSERT INTO mf_frozen_facts.current_values_frozen(code,values,configuration_generation,source_hash)
        SELECT code,values,swap_frozen_values.generation,swap_frozen_values.source_hash
        FROM mf_frozen_facts.current_values_staging;
    GET DIAGNOSTICS moved = ROW_COUNT;
    DELETE FROM mf_frozen_facts.current_values_staging;
    PERFORM set_config('mf_frozen_facts.swap','off',true);
    RETURN moved;
END $$;

-- As 033: nothing to PUBLIC, nothing to any other role (default privileges may
-- have granted a broad role write access on creation), read-only to the verified
-- roles, and the swap executable by the owner alone.
REVOKE ALL ON ALL TABLES IN SCHEMA mf_frozen_facts FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mf_frozen_facts FROM PUBLIC;
DO $$ DECLARE principal text; BEGIN
    FOR principal IN SELECT rolname FROM pg_roles WHERE oid<>current_user::regrole LOOP
        EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA mf_frozen_facts FROM %I',principal);
        EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mf_frozen_facts FROM %I',principal);
        EXECUTE format('REVOKE ALL ON SCHEMA mf_frozen_facts FROM %I',principal);
    END LOOP;
    FOREACH principal IN ARRAY ARRAY['mfdata_verified_generator','mfdata_verified_reader','mfdata_verified_admin'] LOOP
        IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=principal) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA mf_frozen_facts TO %I',principal);
            EXECUTE format('GRANT SELECT ON mf_frozen_facts.current_values_frozen TO %I',principal);
        END IF;
    END LOOP;
END $$;
COMMIT;
