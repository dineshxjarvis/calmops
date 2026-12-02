\set ON_ERROR_STOP on

BEGIN READ ONLY;

SELECT
    current_database() AS database_name,
    current_user AS database_user,
    inet_server_port() AS server_port,
    current_setting('server_version') AS postgres_version,
    version() AS server_identity;

DO $$
DECLARE
    observed_names TEXT[];
    database_owner TEXT;
    expected_owner TEXT;
    relation_name TEXT;
    reject_rule_count BIGINT;
    local_reject_count BIGINT;
    ipv4_reject_count BIGINT;
    ipv6_reject_count BIGINT;
    last_reject_rule INTEGER;
    first_general_scram_rule INTEGER;
BEGIN
    IF current_database() NOT IN ('calmops', 'calmops_test')
       AND current_database() !~ '^calmops_test_run_[0-9a-f]{12}$' THEN
        RAISE EXCEPTION 'Unexpected database';
    END IF;
    IF current_user <> 'calmops_glibc_admin' THEN
        RAISE EXCEPTION 'Candidate administrator role required';
    END IF;
    IF (SELECT system_identifier::TEXT FROM pg_control_system())
       IS DISTINCT FROM '7712579221430718502' THEN
        RAISE EXCEPTION 'Unexpected candidate cluster identifier';
    END IF;
    IF current_setting('server_version_num')::INTEGER
       NOT BETWEEN 170000 AND 179999 THEN
        RAISE EXCEPTION 'PostgreSQL 17 required';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_extension
        WHERE extname = 'timescaledb' AND extversion = '2.32.1'
    ) THEN
        RAISE EXCEPTION 'TimescaleDB 2.32.1 is required';
    END IF;

    SELECT pg_get_userbyid(datdba)
    INTO database_owner
    FROM pg_database
    WHERE datname = current_database();

    IF (SELECT COUNT(*) FROM public.alembic_version) <> 1
       OR (SELECT version_num FROM public.alembic_version)
          IS DISTINCT FROM '59ebb7a59cce' THEN
        RAISE EXCEPTION 'Unexpected Alembic revision';
    END IF;

    SELECT array_agg(tablename ORDER BY tablename)
    INTO observed_names
    FROM pg_tables
    WHERE schemaname = 'public';
    IF observed_names IS DISTINCT FROM ARRAY[
        'alembic_version',
        'evidence',
        'incidents',
        'services'
    ]::TEXT[] THEN
        RAISE EXCEPTION 'Unexpected public application tables';
    END IF;

    SELECT array_agg(
        c.conname || '|' || pg_get_constraintdef(c.oid, false)
        ORDER BY c.conname
    )
    INTO observed_names
    FROM pg_constraint AS c
    WHERE c.connamespace = 'public'::REGNAMESPACE;
    IF observed_names IS DISTINCT FROM ARRAY[
        'alembic_version_pkc|PRIMARY KEY (version_num)',
        'evidence_incident_id_fkey|FOREIGN KEY (incident_id) REFERENCES incidents(id) ON DELETE CASCADE',
        'evidence_pkey|PRIMARY KEY (id)',
        'incidents_pkey|PRIMARY KEY (id)',
        'incidents_service_id_fkey|FOREIGN KEY (service_id) REFERENCES services(id) ON DELETE RESTRICT',
        'services_pkey|PRIMARY KEY (id)'
    ]::TEXT[] THEN
        RAISE EXCEPTION 'Unexpected application constraint definitions';
    END IF;

    SELECT array_agg(
        tablename || '|' || indexname || '|' || indexdef
        ORDER BY tablename, indexname
    )
    INTO observed_names
    FROM pg_indexes
    WHERE schemaname = 'public';
    IF observed_names IS DISTINCT FROM ARRAY[
        'alembic_version|alembic_version_pkc|CREATE UNIQUE INDEX alembic_version_pkc ON public.alembic_version USING btree (version_num)',
        'evidence|evidence_pkey|CREATE UNIQUE INDEX evidence_pkey ON public.evidence USING btree (id)',
        'evidence|ix_evidence_incident_id|CREATE INDEX ix_evidence_incident_id ON public.evidence USING btree (incident_id)',
        'incidents|incidents_pkey|CREATE UNIQUE INDEX incidents_pkey ON public.incidents USING btree (id)',
        'incidents|ix_incidents_fingerprint|CREATE INDEX ix_incidents_fingerprint ON public.incidents USING btree (fingerprint)',
        'incidents|ix_incidents_service_id|CREATE INDEX ix_incidents_service_id ON public.incidents USING btree (service_id)',
        'incidents|ix_incidents_service_status|CREATE INDEX ix_incidents_service_status ON public.incidents USING btree (service_id, status)',
        'incidents|ix_incidents_status|CREATE INDEX ix_incidents_status ON public.incidents USING btree (status)',
        'services|ix_services_container_name|CREATE UNIQUE INDEX ix_services_container_name ON public.services USING btree (container_name)',
        'services|ix_services_name|CREATE UNIQUE INDEX ix_services_name ON public.services USING btree (name)',
        'services|services_pkey|CREATE UNIQUE INDEX services_pkey ON public.services USING btree (id)'
    ]::TEXT[] THEN
        RAISE EXCEPTION 'Unexpected application index definitions';
    END IF;

    expected_owner := CASE
        WHEN current_database() = 'calmops' THEN 'calmops_migrator'
        WHEN current_database() = 'calmops_test'
             OR database_owner = 'calmops_test_rw' THEN 'calmops_test_rw'
        ELSE 'calmops_migrator'
    END;
    IF (
        SELECT COUNT(*)
        FROM pg_tables
        WHERE schemaname = 'public'
          AND tablename IN (
              'alembic_version',
              'evidence',
              'incidents',
              'services'
          )
          AND tableowner = expected_owner
    ) <> 4 THEN
        RAISE EXCEPTION 'Unexpected application table ownership';
    END IF;

    FOREACH relation_name IN ARRAY ARRAY[
        'alembic_version',
        'evidence',
        'incidents',
        'services'
    ] LOOP
        IF current_database() = 'calmops' THEN
            IF NOT has_table_privilege(
                'calmops_mcp_ro',
                format('public.%I', relation_name),
                'SELECT'
            ) THEN
                RAISE EXCEPTION 'Read-only MCP role is missing SELECT';
            END IF;
            IF has_table_privilege(
                'calmops_mcp_ro',
                format('public.%I', relation_name),
                'INSERT'
            ) OR has_table_privilege(
                'calmops_mcp_ro',
                format('public.%I', relation_name),
                'UPDATE'
            ) OR has_table_privilege(
                'calmops_mcp_ro',
                format('public.%I', relation_name),
                'DELETE'
            ) THEN
                RAISE EXCEPTION 'MCP role has unexpected write privilege';
            END IF;
        ELSIF current_database() = 'calmops_test'
              OR database_owner = 'calmops_test_rw' THEN
            IF has_database_privilege(
                'calmops_mcp_ro',
                current_database(),
                'CONNECT'
            ) THEN
                RAISE EXCEPTION 'MCP role must not connect to test database';
            END IF;
        ELSE
            IF NOT has_database_privilege(
                'calmops_mcp_ro',
                current_database(),
                'CONNECT'
            ) THEN
                RAISE EXCEPTION 'MCP role must connect to disposable database';
            END IF;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1 FROM pg_hba_file_rules WHERE error IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Candidate HBA configuration has parse errors';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM timescaledb_information.hypertables
    ) THEN
        RAISE EXCEPTION 'Application database must not contain hypertables';
    END IF;
END
$$;

SELECT version_num
FROM public.alembic_version;

SELECT extname, extversion
FROM pg_extension
WHERE extname = 'timescaledb';

SELECT COUNT(*) AS hypertable_count
FROM timescaledb_information.hypertables;

COMMIT;
