"""Add narrowly scoped service-key provisioning functions.

Revision ID: 9f3c6b7a1d20
Revises: 3c8d9f4e6a10
"""

from typing import Sequence, Union

from alembic import op


revision: str = "9f3c6b7a1d20"
down_revision: Union[str, Sequence[str], None] = "3c8d9f4e6a10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_PROVISION_FUNCTION = """
CREATE FUNCTION public.calmops_provision_service_key(
    p_credential_id uuid,
    p_public_key_id text,
    p_service_id uuid,
    p_verifier_hash text,
    p_expires_at timestamp with time zone
)
RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $function$
DECLARE
    v_tenant_id uuid;
    v_created_at timestamp with time zone := pg_catalog.clock_timestamp();
BEGIN
    IF p_credential_id IS NULL
       OR p_service_id IS NULL
       OR p_public_key_id IS NULL
       OR p_public_key_id !~ '^[0-9a-f]{32}$'
       OR p_verifier_hash IS NULL
       OR p_verifier_hash !~ '^sha256:[0-9a-f]{64}$'
       OR (p_expires_at IS NOT NULL AND p_expires_at <= v_created_at)
    THEN
        RETURN NULL;
    END IF;

    SELECT service.tenant_id
      INTO v_tenant_id
      FROM public.services AS service
     WHERE service.id = p_service_id
       AND service.is_active
     FOR SHARE;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    INSERT INTO public.service_api_keys (
        id,
        public_key_id,
        service_id,
        tenant_id,
        verifier_hash,
        created_at,
        expires_at
    )
    VALUES (
        p_credential_id,
        p_public_key_id,
        p_service_id,
        v_tenant_id,
        p_verifier_hash,
        v_created_at,
        p_expires_at
    );

    RETURN p_credential_id;
EXCEPTION
    WHEN unique_violation THEN
        RETURN NULL;
END;
$function$;
"""

_REVOKE_FUNCTION = """
CREATE FUNCTION public.calmops_revoke_service_key(
    p_service_id uuid,
    p_public_key_id text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $function$
BEGIN
    IF p_service_id IS NULL
       OR p_public_key_id IS NULL
       OR p_public_key_id !~ '^[0-9a-f]{32}$'
    THEN
        RETURN FALSE;
    END IF;

    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(
            'calmops:service-api-key:' || p_public_key_id,
            0
        )
    );

    UPDATE public.service_api_keys
       SET revoked_at = pg_catalog.clock_timestamp()
     WHERE service_id = p_service_id
       AND public_key_id = p_public_key_id
       AND revoked_at IS NULL;

    RETURN FOUND;
END;
$function$;
"""


def upgrade() -> None:
    op.execute(_PROVISION_FUNCTION)
    op.execute(_REVOKE_FUNCTION)
    op.execute(
        """
        REVOKE ALL ON FUNCTION public.calmops_provision_service_key(
            uuid, text, uuid, text, timestamp with time zone
        ) FROM PUBLIC
        """
    )
    op.execute(
        """
        REVOKE ALL ON FUNCTION public.calmops_revoke_service_key(uuid, text)
            FROM PUBLIC
        """
    )
    op.execute(
        """
        DO $grant_provisioner$
        BEGIN
            IF current_database() = 'calmops'
               AND EXISTS (
                   SELECT 1
                     FROM pg_catalog.pg_roles
                    WHERE rolname = 'calmops_key_provisioner'
               )
            THEN
                GRANT CONNECT ON DATABASE calmops
                    TO calmops_key_provisioner;
                GRANT USAGE ON SCHEMA public
                    TO calmops_key_provisioner;
                GRANT EXECUTE ON FUNCTION
                    public.calmops_provision_service_key(
                        uuid, text, uuid, text, timestamp with time zone
                    ) TO calmops_key_provisioner;
                GRANT EXECUTE ON FUNCTION
                    public.calmops_revoke_service_key(uuid, text)
                    TO calmops_key_provisioner;
            END IF;
        END;
        $grant_provisioner$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $revoke_provisioner$
        BEGIN
            IF current_database() = 'calmops'
               AND EXISTS (
                SELECT 1
                  FROM pg_catalog.pg_roles
                 WHERE rolname = 'calmops_key_provisioner'
            ) THEN
                REVOKE CONNECT ON DATABASE calmops
                    FROM calmops_key_provisioner;
                REVOKE USAGE ON SCHEMA public
                    FROM calmops_key_provisioner;
                REVOKE EXECUTE ON FUNCTION
                    public.calmops_provision_service_key(
                        uuid, text, uuid, text, timestamp with time zone
                    ) FROM calmops_key_provisioner;
                REVOKE EXECUTE ON FUNCTION
                    public.calmops_revoke_service_key(uuid, text)
                    FROM calmops_key_provisioner;
            END IF;
        END;
        $revoke_provisioner$
        """
    )
    op.execute(
        "DROP FUNCTION public.calmops_revoke_service_key(uuid, text)"
    )
    op.execute(
        """
        DROP FUNCTION public.calmops_provision_service_key(
            uuid, text, uuid, text, timestamp with time zone
        )
        """
    )
