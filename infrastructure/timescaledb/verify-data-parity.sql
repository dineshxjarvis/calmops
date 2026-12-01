\set ON_ERROR_STOP on

BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';

SELECT 'evidence', id::TEXT,
       jsonb_build_object(
           'id', id,
           'incident_id', incident_id,
           'evidence_type', evidence_type,
           'source', source,
           'content', content,
           'metadata_json', metadata_json,
           'collected_at', collected_at
       )::TEXT
FROM public.evidence
UNION ALL
SELECT 'incidents', id::TEXT,
       jsonb_build_object(
           'id', id,
           'service_id', service_id,
           'title', title,
           'description', description,
           'severity', severity,
           'status', status,
           'fingerprint', fingerprint,
           'detected_at', detected_at,
           'resolved_at', resolved_at,
           'created_at', created_at
       )::TEXT
FROM public.incidents
UNION ALL
SELECT 'services', id::TEXT,
       jsonb_build_object(
           'id', id,
           'name', name,
           'description', description,
           'environment', environment,
           'container_name', container_name,
           'is_active', is_active,
           'created_at', created_at,
           'updated_at', updated_at
       )::TEXT
FROM public.services
ORDER BY 1, 2;

COMMIT;
