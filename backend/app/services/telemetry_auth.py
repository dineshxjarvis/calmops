"""Service-scoped bearer credentials; no credential writes at runtime."""
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.service import Service
from app.models.service_api_key import ServiceAPIKey
from app.schemas.telemetry import TelemetryPrincipal


class AuthenticationError(Exception):
    pass


class CredentialProvisioningError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ProvisionedCredential:
    credential_id: UUID
    public_id: str
    bearer_token: str


_TOKEN = re.compile(r'co1\.([0-9a-f]{32})\.([0-9a-f]{64})', re.ASCII)


def generate_key() -> tuple[str, str, str]:
    """Return public ID, verifier, one-time bearer token for an authorized provisioner."""
    public_id, secret = secrets.token_hex(16), secrets.token_hex(32)
    return public_id, verifier(secret), f'co1.{public_id}.{secret}'


def verifier(secret: str) -> str:
    return 'sha256:' + hashlib.sha256(secret.encode('ascii')).hexdigest()


def provision_service_key(
    db: Session,
    service_id: UUID,
    now: datetime | None = None,
    expires_at: datetime | None = None,
) -> ProvisionedCredential:
    """Create a key in the caller's transaction; the caller must use an authorized provisioner session."""
    created_at = now or datetime.now(timezone.utc)
    if created_at.tzinfo is None:
        raise CredentialProvisioningError()
    created_at = created_at.astimezone(timezone.utc)
    if expires_at is not None:
        if expires_at.tzinfo is None:
            raise CredentialProvisioningError()
        expires_at = expires_at.astimezone(timezone.utc)
        if expires_at <= created_at:
            raise CredentialProvisioningError()

    public_id, verifier_hash, bearer_token = generate_key()
    credential_id = uuid4()
    created_id = db.scalar(
        text(
            "SELECT public.calmops_provision_service_key("
            ":credential_id, :public_id, :service_id, :verifier_hash, "
            ":expires_at)"
        ),
        {
            "credential_id": credential_id,
            "public_id": public_id,
            "service_id": service_id,
            "verifier_hash": verifier_hash,
            "expires_at": expires_at,
        },
    )
    if created_id != credential_id:
        raise CredentialProvisioningError()
    return ProvisionedCredential(
        credential_id=credential_id,
        public_id=public_id,
        bearer_token=bearer_token,
    )


def revoke_service_key(
    db: Session,
    service_id: UUID,
    public_id: str,
) -> bool:
    if re.fullmatch(r"[0-9a-f]{32}", public_id, re.ASCII) is None:
        raise CredentialProvisioningError()
    return bool(
        db.scalar(
            text(
            	"SELECT public.calmops_revoke_service_key("
            	":service_id, :public_id)"
            ),
            {"service_id": service_id, "public_id": public_id},
        )
    )


def authenticate(db: Session, authorization: str, now: datetime) -> TelemetryPrincipal:
    if now.tzinfo is None:
        raise AuthenticationError()
    now = now.astimezone(timezone.utc)
    scheme, _, token = authorization.partition(' ')
    match = _TOKEN.fullmatch(token) if scheme.lower() == 'bearer' else None
    if not match:
        raise AuthenticationError()
    public_id, secret = match.groups()
    db.execute(
        text(
            "SELECT pg_catalog.pg_advisory_xact_lock("
            "pg_catalog.hashtextextended(:lock_key, 0))"
        ),
        {"lock_key": f"calmops:service-api-key:{public_id}"},
    )
    service_id = db.scalar(select(ServiceAPIKey.service_id).where(ServiceAPIKey.public_key_id == public_id))
    if service_id is None:
        hmac.compare_digest(verifier(secret), verifier('0' * 64))
        raise AuthenticationError()
    service = db.scalar(select(Service).where(Service.id == service_id).with_for_update(read=True))
    # Re-read credential state after the lock and service identity are stable.
    key = db.scalar(select(ServiceAPIKey).where(ServiceAPIKey.public_key_id == public_id))
    if (key is None or service is None or not hmac.compare_digest(verifier(secret), key.verifier_hash)
        or not service.is_active or key.service_id != service.id or key.tenant_id != service.tenant_id
        or key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now)):
        raise AuthenticationError()
    return TelemetryPrincipal(service_id=service.id, tenant_id=service.tenant_id,
        credential_id=key.id, service_name=service.name, environment=service.environment)
