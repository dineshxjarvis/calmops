BEGIN READ ONLY;

SELECT
    current_database() AS database_name,
    current_user AS database_user,
    inet_server_port() AS server_port,
    current_setting('server_version') AS postgres_version,
    version() AS server_identity,
    '3c8d9f4e6a10' AS expected_telemetry_revision;

DO $$
DECLARE
    observed TEXT[];
    required_table TEXT;
    restricted_role TEXT;
    expected_telemetry_owner TEXT;
    test_database BOOLEAN;
    hypertable_count INTEGER;
    dimension_count INTEGER;
    retention_count INTEGER;
BEGIN
    IF current_user <> 'calmops_glibc_admin' THEN
        RAISE EXCEPTION 'Candidate administrator role required';
    END IF;
    IF current_database() NOT IN ('calmops', 'calmops_test')
       AND current_database() !~ '^calmops_test_run_[0-9a-f]{12}$' THEN
        RAISE EXCEPTION 'Unexpected database';
    END IF;
    IF inet_server_port() IS DISTINCT FROM 5432 THEN
        RAISE EXCEPTION 'Unexpected PostgreSQL endpoint';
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

    test_database := current_database() = 'calmops_test';
    IF NOT test_database THEN
        SELECT pg_get_userbyid(datdba) = 'calmops_test_rw'
        INTO test_database
        FROM pg_database
        WHERE datname = current_database();
    END IF;
    expected_telemetry_owner := CASE
        WHEN test_database THEN 'calmops_test_rw'
        ELSE 'calmops_migrator'
    END;

    -- Check both membership directions and transitive paths, including SET ROLE paths.
    IF EXISTS (
        WITH RECURSIVE role_memberships(member_oid, granted_role_oid) AS (
            SELECT membership.member, membership.roleid
            FROM pg_auth_members AS membership
            UNION
            SELECT path.member_oid, membership.roleid
            FROM role_memberships AS path
            JOIN pg_auth_members AS membership
              ON membership.member = path.granted_role_oid
        )
        SELECT 1
        FROM pg_roles AS restricted
        JOIN role_memberships AS path
          ON path.granted_role_oid = restricted.oid
          OR path.member_oid = restricted.oid
        WHERE restricted.rolname IN (
            'calmops_app_rw',
            'calmops_migrator',
            'calmops_mcp_ro',
            'calmops_test_rw'
        )
          AND path.member_oid <> path.granted_role_oid
    ) THEN
        RAISE EXCEPTION 'Restricted roles have direct or indirect membership paths';
    END IF;

    IF (SELECT COUNT(*) FROM public.alembic_version) <> 1
       OR (SELECT version_num FROM public.alembic_version)
          IS DISTINCT FROM '3c8d9f4e6a10' THEN
        RAISE EXCEPTION 'Unexpected Alembic revision';
    END IF;

    FOREACH required_table IN ARRAY ARRAY[
        'alembic_version',
        'services',
        'incidents',
        'evidence',
        'tenants',
        'service_api_keys',
        'telemetry_event_keys',
        'telemetry_events',
        'outbox_events',
        'outbox_attempts',
        'processing_receipts',
        'stream_quarantine'
    ] LOOP
        IF to_regclass(format('public.%I', required_table)) IS NULL THEN
            RAISE EXCEPTION 'Required schema object % is missing', required_table;
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'services'
          AND column_name = 'tenant_id'
          AND udt_name = 'uuid'
          AND is_nullable = 'NO'
          AND column_default = '''00000000-0000-4000-8000-000000000001''::uuid'
    ) THEN
        RAISE EXCEPTION 'services.tenant_id is missing or incorrectly constrained';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM public.tenants
        WHERE id = '00000000-0000-4000-8000-000000000001'::uuid
          AND name = 'default'
    ) THEN
        RAISE EXCEPTION 'Default tenant is missing';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'fk_services_tenant'
          AND conrelid = 'public.services'::REGCLASS
          AND contype = 'f'
          AND confrelid = 'public.tenants'::REGCLASS
          AND confdeltype = 'r'
    ) THEN
        RAISE EXCEPTION 'services tenant foreign key is missing or incorrect';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_services_id_tenant'
          AND conrelid = 'public.services'::REGCLASS
          AND contype = 'u'
    ) THEN
        RAISE EXCEPTION 'services tenant identity constraint is missing';
    END IF;

    SELECT COUNT(*)
    INTO hypertable_count
    FROM timescaledb_information.hypertables
    WHERE hypertable_schema = 'public'
      AND hypertable_name = 'telemetry_events';
    IF hypertable_count <> 1 THEN
        RAISE EXCEPTION 'telemetry_events is not exactly one TimescaleDB hypertable';
    END IF;

    SELECT COUNT(*)
    INTO dimension_count
    FROM timescaledb_information.dimensions
    WHERE hypertable_schema = 'public'
      AND hypertable_name = 'telemetry_events'
      AND column_name = 'event_time'
      AND dimension_type = 'Time';
    IF dimension_count <> 1 THEN
        RAISE EXCEPTION 'telemetry_events event-time partitioning is missing';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM timescaledb_information.dimensions
        WHERE hypertable_schema = 'public'
          AND hypertable_name = 'telemetry_events'
          AND column_name = 'event_time'
          AND time_interval IS DISTINCT FROM INTERVAL '1 day'
    ) THEN
        RAISE EXCEPTION 'telemetry_events chunk interval is not one day';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM timescaledb_information.jobs
        WHERE proc_name = 'policy_retention'
          AND hypertable_schema = 'public'
          AND hypertable_name = 'telemetry_events'
    ) THEN
        RAISE EXCEPTION 'Unexpected telemetry_events retention policy';
    END IF;

    FOREACH required_table IN ARRAY ARRAY[
        'uq_tenants_name',
        'uq_service_api_keys_public_key_id',
        'uq_telemetry_service_key',
        'uq_telemetry_event_identity',
        'uq_telemetry_event_scoped_identity',
        'uq_outbox_event_destination',
        'uq_outbox_attempt_generation',
        'uq_processing_receipt_identity',
        'uq_stream_quarantine_entry'
    ] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = required_table
        ) THEN
            RAISE EXCEPTION 'Required unique constraint % is missing', required_table;
        END IF;
    END LOOP;

    FOREACH required_table IN ARRAY ARRAY[
        'fk_services_tenant',
        'fk_service_api_keys_service_tenant',
        'fk_telemetry_event_keys_credential_owner',
        'fk_telemetry_event_keys_service_tenant',
        'fk_telemetry_events_event_key',
        'fk_telemetry_events_event_key_scope',
        'fk_outbox_events_event_key',
        'fk_outbox_attempts_event',
        'fk_processing_receipts_event_key',
        'fk_stream_quarantine_event_key'
    ] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = required_table
        ) THEN
            RAISE EXCEPTION 'Required foreign key % is missing', required_table;
        END IF;
    END LOOP;

    FOREACH required_table IN ARRAY ARRAY[
        'ck_telemetry_payload_digest',
        'ck_telemetry_idempotency_key',
        'ck_telemetry_kind',
        'ck_telemetry_payload_object',
        'ck_outbox_state',
        'ck_outbox_counters_nonnegative',
        'ck_outbox_lease_state',
        'ck_outbox_processed_timestamp',
        'ck_outbox_published_timestamp',
        'ck_outbox_attempt_generation_nonnegative',
        'ck_outbox_attempt_time_order',
        'ck_outbox_attempt_outcome',
        'ck_stream_quarantine_safe_error_code',
        'ck_stream_quarantine_redrive_audit',
        'ck_stream_quarantine_digest'
    ] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = required_table
        ) THEN
            RAISE EXCEPTION 'Required state constraint % is missing', required_table;
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger AS trigger
        JOIN pg_proc AS procedure
          ON procedure.oid = trigger.tgfoid
        WHERE trigger.tgname = 'trg_outbox_prevent_processed_regression'
          AND trigger.tgrelid = 'public.outbox_events'::REGCLASS
          AND NOT trigger.tgisinternal
          AND trigger.tgenabled IN ('O', 'A')
          AND trigger.tgtype & 2 = 2
          AND procedure.proname = 'prevent_outbox_processed_regression'
          AND pg_get_functiondef(procedure.oid) LIKE '%OLD.state = ''processed''%'
    ) THEN
        RAISE EXCEPTION 'Processed outbox protection trigger is missing, disabled or incorrect';
    END IF;

    FOREACH required_table IN ARRAY ARRAY[
        'ix_services_tenant_id',
        'ix_service_api_keys_service_id',
        'ix_telemetry_event_keys_service_time',
        'ix_telemetry_service_time',
        'ix_telemetry_service_kind_time',
        'ix_telemetry_tenant_time',
        'ix_outbox_pending_available',
        'ix_outbox_expired_lease',
        'ix_outbox_published_unprocessed',
        'ix_outbox_attempts_event',
        'ix_stream_quarantine_event'
    ] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public' AND indexname = required_table
        ) THEN
            RAISE EXCEPTION 'Required index % is missing', required_table;
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS c
        JOIN pg_class AS r ON r.oid = c.conrelid
        JOIN pg_namespace AS n ON n.oid = r.relnamespace
        WHERE n.nspname = 'public'
          AND r.relname = 'services'
          AND c.conname = 'fk_services_tenant'
          AND c.contype = 'f'
          AND c.convalidated
          AND pg_get_constraintdef(c.oid, true)
              = 'FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT'
    ) THEN
        RAISE EXCEPTION 'Incorrect constraint definition for fk_services_tenant';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS c
        JOIN pg_class AS r ON r.oid = c.conrelid
        JOIN pg_namespace AS n ON n.oid = r.relnamespace
        WHERE n.nspname = 'public'
          AND r.relname = 'outbox_events'
          AND c.conname = 'ck_outbox_processed_timestamp'
          AND c.contype = 'c'
          AND c.convalidated
          AND pg_get_constraintdef(c.oid, true)
              LIKE '%processed_at IS NOT NULL%'
    ) THEN
        RAISE EXCEPTION 'Incorrect constraint definition for ck_outbox_processed_timestamp';
    END IF;

    FOREACH required_table IN ARRAY ARRAY[
        'tenants',
        'service_api_keys',
        'telemetry_event_keys',
        'telemetry_events',
        'outbox_events',
        'outbox_attempts',
        'processing_receipts',
        'stream_quarantine'
    ] LOOP
        IF (
            SELECT pg_get_userbyid(r.relowner)
            FROM pg_class AS r
            JOIN pg_namespace AS n ON n.oid = r.relnamespace
            WHERE n.nspname = 'public'
              AND r.relname = required_table
              AND r.relkind IN ('r', 'p')
        ) IS DISTINCT FROM expected_telemetry_owner THEN
            RAISE EXCEPTION 'Telemetry relation % has an unexpected owner', required_table;
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS c
        JOIN pg_class AS r ON r.oid = c.conrelid
        WHERE r.oid = 'public.telemetry_events'::REGCLASS
          AND c.contype = 'p'
          AND c.conname = 'telemetry_events_pkey'
          AND pg_get_constraintdef(c.oid, true)
              = 'PRIMARY KEY (event_time, event_id)'
          AND c.convalidated
    ) THEN
        RAISE EXCEPTION 'telemetry_events primary key definition is incorrect';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS c
        JOIN pg_class AS r ON r.oid = c.conrelid
        WHERE r.oid = 'public.outbox_events'::REGCLASS
          AND c.contype = 'u'
          AND c.conname = 'uq_outbox_event_destination'
          AND pg_get_constraintdef(c.oid, true)
              = 'UNIQUE (event_id, destination)'
          AND c.convalidated
    ) THEN
        RAISE EXCEPTION 'Outbox event destination unique constraint is incorrect';
    END IF;

    IF (
        SELECT array_agg(indexname || '|' || indexdef ORDER BY indexname)
        FROM pg_indexes
        WHERE schemaname = 'public'
          AND indexname IN (
              'ix_services_tenant_id',
              'ix_service_api_keys_service_id',
              'ix_telemetry_event_keys_service_time',
              'ix_telemetry_service_time',
              'ix_telemetry_service_kind_time',
              'ix_telemetry_tenant_time',
              'ix_outbox_pending_available',
              'ix_outbox_expired_lease',
              'ix_outbox_published_unprocessed',
              'ix_outbox_attempts_event',
              'ix_stream_quarantine_event'
          )
    ) IS NULL
       OR (
           SELECT count(*)
           FROM pg_indexes
           WHERE schemaname = 'public'
             AND indexname IN (
                 'ix_services_tenant_id',
                 'ix_service_api_keys_service_id',
                 'ix_telemetry_event_keys_service_time',
                 'ix_telemetry_service_time',
                 'ix_telemetry_service_kind_time',
                 'ix_telemetry_tenant_time',
                 'ix_outbox_pending_available',
                 'ix_outbox_expired_lease',
                 'ix_outbox_published_unprocessed',
                 'ix_outbox_attempts_event',
                 'ix_stream_quarantine_event'
             )
       ) <> 11 THEN
        RAISE EXCEPTION 'Required telemetry index definitions are missing';
    END IF;

    IF test_database THEN
        IF NOT has_database_privilege(
            'calmops_test_rw', current_database(), 'CONNECT'
        ) OR has_database_privilege(
            'calmops_test_rw', 'calmops', 'CONNECT'
        ) OR has_database_privilege(
            'calmops_app_rw', current_database(), 'CONNECT'
        ) OR has_database_privilege(
            'calmops_migrator', current_database(), 'CONNECT'
        ) OR has_database_privilege(
            'calmops_mcp_ro', current_database(), 'CONNECT'
        ) THEN
            RAISE EXCEPTION 'Test database CONNECT isolation is incorrect';
        END IF;

        IF NOT has_schema_privilege(
            'calmops_test_rw', 'public', 'USAGE'
        ) OR NOT has_schema_privilege(
            'calmops_test_rw', 'public', 'CREATE'
        ) OR has_schema_privilege(
            'calmops_app_rw', 'public', 'USAGE'
        ) OR has_schema_privilege(
            'calmops_app_rw', 'public', 'CREATE'
        ) OR has_schema_privilege(
            'calmops_migrator', 'public', 'USAGE'
        ) OR has_schema_privilege(
            'calmops_migrator', 'public', 'CREATE'
        ) OR has_schema_privilege(
            'calmops_mcp_ro', 'public', 'USAGE'
        ) OR has_schema_privilege(
            'calmops_mcp_ro', 'public', 'CREATE'
        ) THEN
            RAISE EXCEPTION 'Test database schema isolation is incorrect';
        END IF;

        FOREACH restricted_role IN ARRAY ARRAY[
            'calmops_app_rw',
            'calmops_migrator',
            'calmops_mcp_ro'
        ] LOOP
            FOREACH required_table IN ARRAY ARRAY[
                'services',
                'incidents',
                'evidence',
                'alembic_version',
                'tenants',
                'service_api_keys',
                'telemetry_event_keys',
                'telemetry_events',
                'outbox_events',
                'outbox_attempts',
                'processing_receipts',
                'stream_quarantine'
            ] LOOP
                IF has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'SELECT'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'INSERT'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'UPDATE'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'DELETE'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'TRUNCATE'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'REFERENCES'
                ) OR has_table_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'TRIGGER'
                ) OR has_any_column_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'SELECT'
                ) OR has_any_column_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'INSERT'
                ) OR has_any_column_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'UPDATE'
                ) OR has_any_column_privilege(
                    restricted_role,
                    format('public.%I', required_table),
                    'REFERENCES'
                ) THEN
                    RAISE EXCEPTION
                        'Test database table access is granted to %',
                        restricted_role;
                END IF;
            END LOOP;
        END LOOP;
    ELSE
        IF NOT has_schema_privilege('calmops_app_rw', 'public', 'USAGE')
           OR has_schema_privilege('calmops_app_rw', 'public', 'CREATE')
           OR NOT has_schema_privilege('calmops_migrator', 'public', 'USAGE')
           OR NOT has_schema_privilege('calmops_migrator', 'public', 'CREATE')
           OR has_schema_privilege('calmops_mcp_ro', 'public', 'CREATE') THEN
            RAISE EXCEPTION 'Runtime or migration schema privileges are unsafe';
        END IF;
    END IF;

    IF has_table_privilege(
        'calmops_mcp_ro', 'public.service_api_keys', 'SELECT'
    ) OR has_column_privilege(
        'calmops_mcp_ro', 'public.service_api_keys', 'verifier_hash', 'SELECT'
    ) OR EXISTS (
        SELECT 1
        FROM information_schema.column_privileges
        WHERE grantee = 'calmops_mcp_ro'
          AND table_schema = 'public'
          AND table_name = 'telemetry_events'
          AND privilege_type = 'SELECT'
    ) OR has_table_privilege(
        'calmops_mcp_ro', 'public.telemetry_event_keys', 'SELECT'
    ) OR has_table_privilege(
        'calmops_mcp_ro', 'public.telemetry_events', 'SELECT'
    ) THEN
        RAISE EXCEPTION 'MCP role can read credential verifiers or telemetry payloads';
    END IF;

    IF NOT test_database AND (
        NOT has_table_privilege(
            'calmops_app_rw', 'public.telemetry_events', 'SELECT'
        ) OR NOT has_table_privilege(
            'calmops_app_rw', 'public.telemetry_events', 'INSERT'
        ) OR NOT has_table_privilege(
            'calmops_app_rw', 'public.outbox_events', 'UPDATE'
        ) OR NOT has_table_privilege(
            'calmops_app_rw', 'public.processing_receipts', 'INSERT'
        )
    ) THEN
        RAISE EXCEPTION 'Runtime telemetry privileges do not match the approved matrix';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM unnest(ARRAY[
            'tenants',
            'service_api_keys',
            'telemetry_event_keys',
            'telemetry_events',
            'outbox_events',
            'outbox_attempts',
            'processing_receipts',
            'stream_quarantine'
        ]::TEXT[]) AS table_name
        WHERE (
            table_name NOT IN ('outbox_events', 'stream_quarantine')
            AND has_table_privilege(
            'calmops_app_rw',
            format('public.%I', table_name),
            'UPDATE'
            )
        )
           OR has_table_privilege(
            'calmops_app_rw',
            format('public.%I', table_name),
            'DELETE'
        )
           OR has_table_privilege(
            'calmops_app_rw',
            format('public.%I', table_name),
            'TRUNCATE'
        )
           OR has_table_privilege(
            'calmops_app_rw',
            format('public.%I', table_name),
            'REFERENCES'
        )
           OR has_table_privilege(
            'calmops_app_rw',
            format('public.%I', table_name),
            'TRIGGER'
        )
    ) THEN
        RAISE EXCEPTION 'Runtime role has unauthorized telemetry write or DDL privilege';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname IN ('calmops_app_rw', 'calmops_migrator')
          AND (rolsuper OR rolcreatedb OR rolcreaterole
               OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'Runtime or migration role attributes are unsafe';
    END IF;

    IF EXISTS (
        SELECT 1 FROM aclexplode(COALESCE(
            (SELECT datacl FROM pg_database
             WHERE datname = current_database()),
            acldefault('d', (SELECT datdba FROM pg_database
                             WHERE datname = current_database()))
        )) acl
        WHERE acl.grantee = 0
          AND acl.privilege_type IN ('CONNECT', 'TEMP')
    ) THEN
        RAISE EXCEPTION 'PUBLIC retains CONNECT or TEMP privilege';
    END IF;
END
$$;

COMMIT;
