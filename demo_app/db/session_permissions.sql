\getenv maintenance_password CATALOG_MAINTENANCE_PASSWORD

BEGIN;

DO $roles$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'catalog_session_owner') THEN
        CREATE ROLE catalog_session_owner NOLOGIN NOSUPERUSER;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'catalog_maintenance') THEN
        CREATE ROLE catalog_maintenance LOGIN NOSUPERUSER CONNECTION LIMIT 2;
    END IF;
END
$roles$;

SELECT pg_catalog.format('ALTER ROLE catalog_maintenance PASSWORD %L', :'maintenance_password')
\gexec
GRANT CONNECT ON DATABASE catalog TO catalog_maintenance;
GRANT catalog_api TO catalog_session_owner WITH INHERIT TRUE;
GRANT catalog_api TO catalog_session_owner WITH SET FALSE;

CREATE SCHEMA IF NOT EXISTS catalog_ops;
REVOKE ALL ON SCHEMA catalog_ops FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA catalog_ops TO catalog_session_owner;
GRANT USAGE ON SCHEMA catalog_ops TO catalog_reader, catalog_maintenance;

CREATE OR REPLACE FUNCTION catalog_ops.db_sessions()
RETURNS TABLE (pid integer, state text, idle_seconds double precision)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
    SELECT activity.pid, activity.state,
        CASE WHEN activity.state = 'idle' THEN
            GREATEST(0, EXTRACT(EPOCH FROM statement_timestamp() - activity.state_change))::double precision
        END
    FROM pg_catalog.pg_stat_activity AS activity
    WHERE activity.usename = 'catalog_api'
      AND activity.datname = current_database()
      AND activity.backend_type = 'client backend'
    ORDER BY activity.pid
    LIMIT 101
$fn$;

CREATE OR REPLACE FUNCTION catalog_ops.terminate_db_sessions(requested integer[])
RETURNS TABLE (pid integer, status text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    requested_pid integer;
    terminated boolean;
BEGIN
    IF array_ndims(requested) IS DISTINCT FROM 1
        OR cardinality(requested) NOT BETWEEN 1 AND 5
        OR EXISTS (SELECT FROM unnest(requested) AS candidate(value) WHERE value IS NULL OR value <= 0)
        OR cardinality(requested) <> (SELECT count(DISTINCT value) FROM unnest(requested) AS candidate(value))
    THEN
        RAISE EXCEPTION 'Expected one to five distinct positive PIDs' USING ERRCODE = '22023';
    END IF;

    FOREACH requested_pid IN ARRAY requested LOOP
        PERFORM pg_catalog.pg_stat_clear_snapshot();
        SELECT pg_catalog.pg_terminate_backend(activity.pid, 1000) INTO terminated
        FROM pg_catalog.pg_stat_activity AS activity
        WHERE activity.pid = requested_pid
          AND activity.usename = 'catalog_api'
          AND activity.datname = current_database()
          AND activity.backend_type = 'client backend'
          AND activity.state = 'idle'
          AND activity.state_change <= clock_timestamp() - interval '10 seconds';

        pid := requested_pid;
        status := CASE
            WHEN NOT FOUND THEN 'ineligible'
            WHEN terminated THEN 'terminated'
            ELSE 'not_terminated'
        END;
        RETURN NEXT;
    END LOOP;
END
$fn$;

ALTER FUNCTION catalog_ops.db_sessions() OWNER TO catalog_session_owner;
ALTER FUNCTION catalog_ops.terminate_db_sessions(integer[]) OWNER TO catalog_session_owner;
REVOKE CREATE ON SCHEMA catalog_ops FROM catalog_session_owner;
REVOKE ALL ON FUNCTION catalog_ops.db_sessions() FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog_ops.terminate_db_sessions(integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog_ops.db_sessions() TO catalog_reader;
GRANT EXECUTE ON FUNCTION catalog_ops.terminate_db_sessions(integer[]) TO catalog_maintenance;

COMMIT;
