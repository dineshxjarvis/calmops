\set ON_ERROR_STOP on

BEGIN READ ONLY;

DO $$
DECLARE
    app_oid OID;
    migrator_oid OID;
    mcp_oid OID;
    test_oid OID;
    database_name TEXT;
    table_name TEXT;
    reject_rule_count BIGINT;
    local_reject_count BIGINT;
    ipv4_reject_count BIGINT;
    ipv6_reject_count BIGINT;
    last_reject_rule INTEGER;
    first_general_scram_rule INTEGER;
BEGIN
    IF current_database() <> 'calmops'
       OR current_user <> 'calmops_glibc_admin' THEN
        RAISE EXCEPTION 'Candidate administrator in calmops required';
    END IF;
    IF (SELECT system_identifier::TEXT FROM pg_control_system())
       <> '7712579221430718502' THEN
        RAISE EXCEPTION 'Unexpected candidate system identifier';
    END IF;

    SELECT oid INTO app_oid FROM pg_roles WHERE rolname = 'calmops_app_rw';
    SELECT oid INTO migrator_oid FROM pg_roles WHERE rolname = 'calmops_migrator';
    SELECT oid INTO mcp_oid FROM pg_roles WHERE rolname = 'calmops_mcp_ro';
    SELECT oid INTO test_oid FROM pg_roles WHERE rolname = 'calmops_test_rw';

    IF app_oid IS NULL OR migrator_oid IS NULL
       OR mcp_oid IS NULL OR test_oid IS NULL THEN
        RAISE EXCEPTION 'A required candidate role is missing';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname IN ('calmops_app_rw', 'calmops_migrator')
          AND (
              NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
              OR rolreplication OR rolbypassrls OR rolinherit
          )
    ) THEN
        RAISE EXCEPTION 'Runtime or migrator role attributes are unsafe';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_auth_members AS membership
        WHERE membership.member IN (app_oid, migrator_oid, mcp_oid, test_oid)
    ) THEN
        RAISE EXCEPTION 'A restricted application role has role memberships';
    END IF;

    FOR database_name IN
        SELECT datname FROM pg_database
    LOOP
        IF has_database_privilege('calmops_app_rw', database_name, 'CONNECT')
           IS DISTINCT FROM (database_name = 'calmops')
           OR has_database_privilege('calmops_migrator', database_name, 'CONNECT')
           IS DISTINCT FROM (database_name = 'calmops')
           OR has_database_privilege('calmops_mcp_ro', database_name, 'CONNECT')
           IS DISTINCT FROM (database_name = 'calmops')
           OR has_database_privilege('calmops_test_rw', database_name, 'CONNECT')
           IS DISTINCT FROM (database_name = 'calmops_test') THEN
            RAISE EXCEPTION 'Unexpected CONNECT boundary for database %', database_name;
        END IF;
        IF has_database_privilege('calmops_app_rw', database_name, 'TEMP')
           OR has_database_privilege('calmops_migrator', database_name, 'TEMP')
           OR has_database_privilege('calmops_mcp_ro', database_name, 'TEMP')
           OR (
               database_name <> 'calmops_test'
               AND has_database_privilege(
                   'calmops_test_rw',
                   database_name,
                   'TEMP'
               )
           ) THEN
            RAISE EXCEPTION 'Unexpected TEMP privilege on database %', database_name;
        END IF;
        IF EXISTS (
            SELECT 1
            FROM aclexplode(COALESCE(
                (SELECT datacl FROM pg_database WHERE datname = database_name),
                acldefault('d', (SELECT datdba FROM pg_database WHERE datname = database_name))
            )) AS acl
            WHERE acl.grantee = 0
              AND acl.privilege_type IN ('CONNECT', 'TEMP')
        ) THEN
            RAISE EXCEPTION 'PUBLIC retains CONNECT or TEMP on %', database_name;
        END IF;
    END LOOP;

    IF NOT has_schema_privilege('calmops_app_rw', 'public', 'USAGE')
       OR has_schema_privilege('calmops_app_rw', 'public', 'CREATE')
       OR NOT has_schema_privilege('calmops_migrator', 'public', 'USAGE')
       OR NOT has_schema_privilege('calmops_migrator', 'public', 'CREATE')
       OR has_schema_privilege('calmops_mcp_ro', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'Unexpected schema privileges';
    END IF;

    IF (SELECT pg_get_userbyid(nspowner)
        FROM pg_namespace WHERE nspname = 'public')
       IS DISTINCT FROM 'calmops_migrator' THEN
        RAISE EXCEPTION 'Public schema is not owned by calmops_migrator';
    END IF;

    IF (SELECT pg_get_userbyid(datdba)
        FROM pg_database WHERE datname = 'calmops')
       IS DISTINCT FROM 'calmops' THEN
        RAISE EXCEPTION 'Development database ownership changed unexpectedly';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM aclexplode((SELECT nspacl FROM pg_namespace WHERE nspname = 'public')) AS acl
        WHERE acl.grantee = 0
    ) THEN
        RAISE EXCEPTION 'PUBLIC retains privileges on the public schema';
    END IF;

    FOREACH table_name IN ARRAY ARRAY[
        'services',
        'incidents',
        'evidence',
        'alembic_version'
    ] LOOP
        IF (SELECT pg_get_userbyid(relowner)
            FROM pg_class AS relation
            JOIN pg_namespace AS schema ON schema.oid = relation.relnamespace
            WHERE schema.nspname = 'public'
              AND relation.relname = table_name
              AND relation.relkind IN ('r', 'p'))
           IS DISTINCT FROM 'calmops_migrator' THEN
            RAISE EXCEPTION 'Application table % is not migrator-owned', table_name;
        END IF;

        IF has_table_privilege('calmops_app_rw', 'public.' || table_name, 'DELETE')
           OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'TRUNCATE')
           OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'REFERENCES')
           OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'TRIGGER')
           OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'INSERT')
           OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'UPDATE')
           OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'DELETE')
           OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'TRUNCATE')
           OR EXISTS (
               SELECT 1
               FROM pg_class AS relation
               JOIN pg_namespace AS schema ON schema.oid = relation.relnamespace
               CROSS JOIN LATERAL aclexplode(COALESCE(
                   relation.relacl,
                   acldefault('r', relation.relowner)
               )) AS acl
               WHERE schema.nspname = 'public'
                 AND relation.relname = table_name
                 AND acl.grantee = 0
           ) THEN
            RAISE EXCEPTION 'Unexpected effective privilege on %', table_name;
        END IF;
    END LOOP;

    IF NOT has_table_privilege('calmops_app_rw', 'public.services', 'SELECT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.services', 'INSERT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.services', 'UPDATE')
       OR NOT has_table_privilege('calmops_app_rw', 'public.incidents', 'SELECT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.incidents', 'INSERT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.evidence', 'SELECT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.evidence', 'INSERT')
       OR NOT has_table_privilege('calmops_app_rw', 'public.alembic_version', 'SELECT')
       OR has_table_privilege('calmops_app_rw', 'public.alembic_version', 'INSERT')
       OR has_table_privilege('calmops_app_rw', 'public.alembic_version', 'UPDATE')
       OR has_table_privilege('calmops_app_rw', 'public.alembic_version', 'DELETE')
       OR has_table_privilege('calmops_app_rw', 'public.alembic_version', 'TRUNCATE') THEN
        RAISE EXCEPTION 'Runtime table privileges do not match the approved matrix';
    END IF;

    IF has_table_privilege(
        'calmops_app_rw',
        'public.incidents',
        'UPDATE'
    ) OR has_table_privilege(
        'calmops_app_rw',
        'public.evidence',
        'UPDATE'
    ) THEN
        RAISE EXCEPTION
            'Unexpected incident or evidence UPDATE privilege';
    END IF;

    IF NOT has_table_privilege('calmops_mcp_ro', 'public.services', 'SELECT')
       OR NOT has_table_privilege('calmops_mcp_ro', 'public.incidents', 'SELECT')
       OR NOT has_table_privilege('calmops_mcp_ro', 'public.evidence', 'SELECT')
       OR NOT has_table_privilege('calmops_mcp_ro', 'public.alembic_version', 'SELECT') THEN
        RAISE EXCEPTION 'MCP read-only SELECT grants are incomplete';
    END IF;

    IF to_regclass('public.tenants') IS NOT NULL THEN
        FOREACH table_name IN ARRAY ARRAY[
            'tenants',
            'service_api_keys',
            'telemetry_event_keys',
            'telemetry_events',
            'outbox_events',
            'outbox_attempts',
            'processing_receipts',
            'stream_quarantine'
        ] LOOP
            IF to_regclass(format('public.%I', table_name)) IS NULL THEN
                RAISE EXCEPTION 'Telemetry persistence table % is missing', table_name;
            END IF;

            IF (SELECT pg_get_userbyid(relowner)
                FROM pg_class AS relation
                JOIN pg_namespace AS schema ON schema.oid = relation.relnamespace
                WHERE schema.nspname = 'public'
                  AND relation.relname = table_name
                  AND relation.relkind IN ('r', 'p'))
               IS DISTINCT FROM 'calmops_migrator' THEN
                RAISE EXCEPTION 'Telemetry table % is not migrator-owned', table_name;
            END IF;

            IF has_table_privilege('calmops_app_rw', 'public.' || table_name, 'DELETE')
               OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'TRUNCATE')
               OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'REFERENCES')
               OR has_table_privilege('calmops_app_rw', 'public.' || table_name, 'TRIGGER')
               OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'INSERT')
               OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'UPDATE')
               OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'DELETE')
               OR has_table_privilege('calmops_mcp_ro', 'public.' || table_name, 'TRUNCATE')
               OR EXISTS (
                   SELECT 1
                   FROM pg_class AS relation
                   JOIN pg_namespace AS schema ON schema.oid = relation.relnamespace
                   CROSS JOIN LATERAL aclexplode(COALESCE(
                       relation.relacl,
                       acldefault('r', relation.relowner)
                   )) AS acl
                   WHERE schema.nspname = 'public'
                     AND relation.relname = table_name
                     AND acl.grantee = 0
               ) THEN
                RAISE EXCEPTION 'Unexpected effective privilege on telemetry table %', table_name;
            END IF;
        END LOOP;

        IF NOT has_table_privilege('calmops_app_rw', 'public.tenants', 'SELECT')
           OR NOT has_table_privilege('calmops_mcp_ro', 'public.tenants', 'SELECT')
           OR NOT has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'SELECT')
           OR has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'INSERT')
           OR has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'UPDATE')
           OR has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'DELETE')
           OR has_table_privilege('calmops_mcp_ro', 'public.service_api_keys', 'SELECT')
           OR has_column_privilege(
               'calmops_mcp_ro',
               'public.service_api_keys',
               'verifier_hash',
               'SELECT'
           ) THEN
            RAISE EXCEPTION 'Tenant or credential verifier privileges are unsafe';
        END IF;

        IF NOT has_table_privilege(
               'calmops_app_rw',
               'public.telemetry_event_keys',
               'SELECT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.telemetry_event_keys',
               'INSERT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.telemetry_events',
               'SELECT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.telemetry_events',
               'INSERT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.outbox_events',
               'UPDATE'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.outbox_attempts',
               'INSERT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.processing_receipts',
               'INSERT'
           )
           OR NOT has_table_privilege(
               'calmops_app_rw',
               'public.stream_quarantine',
               'UPDATE'
           )
           OR has_table_privilege(
               'calmops_mcp_ro',
               'public.telemetry_event_keys',
               'SELECT'
           )
           OR has_table_privilege(
               'calmops_mcp_ro',
               'public.telemetry_events',
               'SELECT'
           ) THEN
            RAISE EXCEPTION 'Telemetry runtime or MCP privileges are unsafe';
        END IF;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_default_acl AS defaults
        CROSS JOIN LATERAL aclexplode(defaults.defaclacl) AS acl
        WHERE defaults.defaclrole = migrator_oid
          AND acl.grantee IN (0, app_oid, mcp_oid, test_oid)
    ) THEN
        RAISE EXCEPTION 'Migration-role defaults grant privileges to restricted roles';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_hba_file_rules
        WHERE error IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Candidate HBA configuration has parse errors';
    END IF;

    SELECT
        COUNT(*),
        COUNT(*) FILTER (WHERE type = 'local'),
        COUNT(*) FILTER (WHERE type = 'host' AND address = '0.0.0.0'),
        COUNT(*) FILTER (WHERE type = 'host' AND address = '::'),
        MAX(rule_number)
    INTO
        reject_rule_count,
        local_reject_count,
        ipv4_reject_count,
        ipv6_reject_count,
        last_reject_rule
    FROM pg_hba_file_rules
    WHERE database = ARRAY['calmops']::TEXT[]
      AND user_name = ARRAY['calmops_test_rw']::TEXT[]
      AND auth_method = 'reject';

    SELECT MIN(rule_number)
    INTO first_general_scram_rule
    FROM pg_hba_file_rules
    WHERE database = ARRAY['all']::TEXT[]
      AND user_name = ARRAY['all']::TEXT[]
      AND auth_method = 'scram-sha-256';

    IF reject_rule_count <> 3
       OR local_reject_count <> 1
       OR ipv4_reject_count <> 1
       OR ipv6_reject_count <> 1
       OR last_reject_rule IS NULL
       OR first_general_scram_rule IS NULL
       OR last_reject_rule >= first_general_scram_rule THEN
        RAISE EXCEPTION 'Candidate test-role HBA isolation is incorrect';
    END IF;
END
$$;

SELECT
    rolname,
    rolsuper,
    rolinherit,
    rolcreatedb,
    rolcreaterole,
    rolcanlogin,
    rolreplication,
    rolbypassrls
FROM pg_roles
WHERE rolname IN (
    'calmops_app_rw',
    'calmops_migrator',
    'calmops_mcp_ro',
    'calmops_test_rw'
)
ORDER BY rolname;

SELECT
    nspname,
    pg_get_userbyid(nspowner) AS schema_owner
FROM pg_namespace
WHERE nspname = 'public';

SELECT
    relname,
    pg_get_userbyid(relowner) AS table_owner
FROM pg_class
JOIN pg_namespace ON pg_namespace.oid = relnamespace
WHERE nspname = 'public'
  AND relkind IN ('r', 'p')
  AND relname IN ('services', 'incidents', 'evidence', 'alembic_version')
ORDER BY relname;

COMMIT;
