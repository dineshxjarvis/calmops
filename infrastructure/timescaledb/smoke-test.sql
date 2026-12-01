-- Run only against an explicitly disposable candidate database after the locale gate passes.
-- CREATE EXTENSION is outside the rollback and remains installed afterward.
\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS timescaledb;

SELECT version();

SELECT extname, extversion
FROM pg_extension
WHERE extname = 'timescaledb';

SHOW shared_preload_libraries;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM unnest(string_to_array(
            current_setting('shared_preload_libraries'),
            ','
        )) AS libraries(name)
        WHERE btrim(name) = 'timescaledb'
    ) THEN
        RAISE EXCEPTION
            'timescaledb is absent from shared_preload_libraries';
    END IF;
END
$$;

BEGIN;

SET LOCAL TIME ZONE 'UTC';

CREATE SCHEMA calmops_validation;

CREATE TABLE calmops_validation.metrics (
    event_time TIMESTAMPTZ NOT NULL,
    service_name TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    metric_value DOUBLE PRECISION NOT NULL,

    PRIMARY KEY (
        event_time,
        service_name,
        metric_name
    )
);

SELECT create_hypertable(
    'calmops_validation.metrics',
    'event_time'
);

INSERT INTO calmops_validation.metrics
VALUES
    ('2026-01-01 10:00:00+00', 'payment', 'latency', 100),
    ('2026-01-01 10:00:10+00', 'payment', 'latency', 200),
    ('2026-01-01 10:00:20+00', 'payment', 'latency', 300),
    ('2026-01-01 10:01:00+00', 'payment', 'latency', 400);

SELECT
    time_bucket('1 minute', event_time) AS bucket,
    COUNT(*) AS samples,
    AVG(metric_value) AS average_value
FROM calmops_validation.metrics
GROUP BY bucket
ORDER BY bucket;

DO $$
DECLARE
    bucket_count BIGINT;
    first_bucket_samples BIGINT;
    first_bucket_average DOUBLE PRECISION;
    second_bucket_samples BIGINT;
    second_bucket_average DOUBLE PRECISION;
BEGIN
    SELECT
        COUNT(*),
        MAX(samples) FILTER (
            WHERE bucket = '2026-01-01 10:00:00+00'::TIMESTAMPTZ
        ),
        MAX(average_value) FILTER (
            WHERE bucket = '2026-01-01 10:00:00+00'::TIMESTAMPTZ
        ),
        MAX(samples) FILTER (
            WHERE bucket = '2026-01-01 10:01:00+00'::TIMESTAMPTZ
        ),
        MAX(average_value) FILTER (
            WHERE bucket = '2026-01-01 10:01:00+00'::TIMESTAMPTZ
        )
    INTO
        bucket_count,
        first_bucket_samples,
        first_bucket_average,
        second_bucket_samples,
        second_bucket_average
    FROM (
        SELECT
            time_bucket('1 minute', event_time) AS bucket,
            COUNT(*) AS samples,
            AVG(metric_value) AS average_value
        FROM calmops_validation.metrics
        GROUP BY bucket
    ) AS buckets;

    IF bucket_count IS DISTINCT FROM 2::BIGINT
       OR first_bucket_samples IS DISTINCT FROM 3::BIGINT
       OR first_bucket_average IS DISTINCT FROM 200.0::DOUBLE PRECISION
       OR second_bucket_samples IS DISTINCT FROM 1::BIGINT
       OR second_bucket_average IS DISTINCT FROM 400.0::DOUBLE PRECISION THEN
        RAISE EXCEPTION 'Unexpected time_bucket aggregation result';
    END IF;

    BEGIN
        CREATE UNIQUE INDEX invalid_unique_index
        ON calmops_validation.metrics (metric_value);

        RAISE EXCEPTION
            'Invalid hypertable unique index was accepted';

    EXCEPTION
        WHEN SQLSTATE 'TS103' THEN
            RAISE NOTICE
                'Hypertable partition-key constraint verified';
    END;
END
$$;

SELECT hypertable_schema, hypertable_name
FROM timescaledb_information.hypertables
WHERE hypertable_schema = 'calmops_validation';

ROLLBACK;
