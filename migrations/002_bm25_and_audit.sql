-- 002_bm25_and_audit.sql
-- See ADR 0011 (BM25 ranking) and ADR 0012 (durable audit log).

-- =====================================================================
-- BM25: document length
-- =====================================================================
-- length(tsvector) counts distinct lexemes. BM25 needs the number of token
-- occurrences, which is the number of stored positions.
CREATE OR REPLACE FUNCTION tsv_token_count(v tsvector) RETURNS int
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS
$$ SELECT coalesce(sum(cardinality(positions)), 0)::int FROM unnest(v) $$;

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS lexical_length INT
    GENERATED ALWAYS AS (tsv_token_count(to_tsvector('simple', content))) STORED;

-- =====================================================================
-- audit_log: append-only, enforced by the database
-- =====================================================================
CREATE OR REPLACE FUNCTION audit_log_is_append_only() RETURNS trigger
LANGUAGE plpgsql AS
$$ BEGIN
    RAISE EXCEPTION 'audit_log is append-only (% rejected)', TG_OP;
END $$;

DROP TRIGGER IF EXISTS trg_audit_log_append_only ON audit_log;
CREATE TRIGGER trg_audit_log_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_is_append_only();
