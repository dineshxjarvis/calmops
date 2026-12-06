from app.services.telemetry_auth import generate_key, verifier

def test_key_generation():
    public_id, digest, token = generate_key()
    version, identifier, secret = token.split('.')
    assert version == 'co1'
    assert identifier == public_id
    assert len(secret) == 64
    assert digest == verifier(secret)
    assert secret not in digest
    assert generate_key()[0] != public_id
