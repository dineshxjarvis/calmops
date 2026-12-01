\set ON_ERROR_STOP on

\if :{?app_password}
\else
\quit 3
\endif
\if :{?migrator_password}
\else
\quit 3
\endif

DO $$
DECLARE
    role_name TEXT;
BEGIN
    IF current_user <> 'calmops_glibc_admin'
       OR current_database() <> 'postgres' THEN
        RAISE EXCEPTION 'Candidate administrator and postgres database required';
    END IF;
    IF (SELECT system_identifier::TEXT FROM pg_control_system())
       <> '7712579221430718502' THEN
        RAISE EXCEPTION 'Unexpected candidate system identifier';
    END IF;

    FOREACH role_name IN ARRAY ARRAY[
        'calmops_app_rw',
        'calmops_migrator'
    ] LOOP
        IF EXISTS (
            SELECT 1
            FROM pg_roles
            WHERE rolname = role_name
              AND (
                  rolsuper OR rolcreatedb OR rolcreaterole
                  OR rolreplication OR rolbypassrls
              )
        ) THEN
            RAISE EXCEPTION 'Refusing unsafe attributes on role %', role_name;
        END IF;
        IF EXISTS (
            SELECT 1
            FROM pg_auth_members AS membership
            JOIN pg_roles AS subject ON subject.oid = membership.member
            WHERE subject.rolname = role_name
        ) THEN
            RAISE EXCEPTION 'Refusing unexpected membership on role %', role_name;
        END IF;
    END LOOP;
END
$$;

BEGIN;

SELECT NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = 'calmops_app_rw'
) AS create_app_role \gset
\if :create_app_role
CREATE ROLE calmops_app_rw
    LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'app_password';
\endif
ALTER ROLE calmops_app_rw
    LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS;

SELECT NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = 'calmops_migrator'
) AS create_migrator_role \gset
\if :create_migrator_role
CREATE ROLE calmops_migrator
    LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'migrator_password';
\endif
ALTER ROLE calmops_migrator
    LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS;

DO $$
DECLARE
    database_name TEXT;
BEGIN
    FOR database_name IN
        SELECT datname FROM pg_database
    LOOP
        EXECUTE format(
            'REVOKE CONNECT, TEMP ON DATABASE %I FROM PUBLIC',
            database_name
        );
    END LOOP;
END
$$;

REVOKE ALL ON DATABASE postgres
    FROM calmops_app_rw, calmops_migrator, calmops_mcp_ro, calmops_test_rw;
REVOKE ALL ON DATABASE calmops_test
    FROM calmops_app_rw, calmops_migrator, calmops_mcp_ro;
REVOKE ALL ON DATABASE calmops
    FROM calmops_test_rw;
GRANT CONNECT ON DATABASE calmops
    TO calmops_app_rw, calmops_migrator, calmops_mcp_ro;
GRANT CONNECT ON DATABASE calmops_test TO calmops_test_rw;

COMMIT;

\connect calmops

BEGIN;

REVOKE ALL ON SCHEMA public
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;
GRANT USAGE ON SCHEMA public TO calmops_app_rw, calmops_mcp_ro;
ALTER SCHEMA public OWNER TO calmops_migrator;

ALTER TABLE public.services OWNER TO calmops_migrator;
ALTER TABLE public.incidents OWNER TO calmops_migrator;
ALTER TABLE public.evidence OWNER TO calmops_migrator;
ALTER TABLE public.alembic_version OWNER TO calmops_migrator;

REVOKE ALL ON ALL TABLES IN SCHEMA public
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;

GRANT SELECT, INSERT, UPDATE ON TABLE public.services TO calmops_app_rw;
GRANT SELECT, INSERT ON TABLE public.incidents TO calmops_app_rw;
GRANT SELECT, INSERT ON TABLE public.evidence TO calmops_app_rw;
GRANT SELECT ON TABLE public.alembic_version TO calmops_app_rw;
GRANT SELECT ON TABLE
    public.services,
    public.incidents,
    public.evidence,
    public.alembic_version
TO calmops_mcp_ro;

DO $$
BEGIN
    IF to_regclass('public.tenants') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.tenants TO calmops_app_rw, calmops_mcp_ro';
    END IF;
    IF to_regclass('public.service_api_keys') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT ON TABLE public.service_api_keys TO calmops_app_rw';
    END IF;
    IF to_regclass('public.telemetry_event_keys') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.telemetry_event_keys TO calmops_app_rw';
    END IF;
    IF to_regclass('public.telemetry_events') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.telemetry_events TO calmops_app_rw';
    END IF;
    IF to_regclass('public.outbox_events') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.outbox_events TO calmops_app_rw';
    END IF;
    IF to_regclass('public.outbox_attempts') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.outbox_attempts TO calmops_app_rw';
    END IF;
    IF to_regclass('public.processing_receipts') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.processing_receipts TO calmops_app_rw';
    END IF;
    IF to_regclass('public.stream_quarantine') IS NOT NULL THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.stream_quarantine TO calmops_app_rw';
    END IF;
END
$$;

ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator
    REVOKE ALL ON TABLES
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator
    REVOKE ALL ON SEQUENCES
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator
    REVOKE ALL ON FUNCTIONS
    FROM PUBLIC, calmops_app_rw, calmops_mcp_ro, calmops_test_rw;

COMMIT;
