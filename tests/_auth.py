"""The bearer token the ``webapp_client`` fixture configures, for clients a test builds itself.

The gate fails closed, so a TestClient with a non-loopback address needs it.
A fixed test value, never a live credential.
"""

FIXTURE_AUTH_TOKEN = "fixture-auth-token"
AUTH_HEADER = {"Authorization": f"Bearer {FIXTURE_AUTH_TOKEN}"}
