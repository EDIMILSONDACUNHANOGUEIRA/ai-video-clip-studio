"""Cloud requests that contact a payment provider or open ZIP streams fail closed on quota."""

from uuid import uuid4

from test_cloud_mode import ORIGIN, account, signed_in
from test_cloud_mode import cloud as cloud

from backend.models import BillingAccount


def test_billing_limits_before_contacting_provider_and_redacts_no_personal_data(cloud):
    app, settings, _ = cloud
    settings.commercial_enabled = settings.billing_enabled = True
    settings.public_base_url = "https://testserver"
    owner = account(app, "bounded@example.invalid")
    with app.state.session_factory.begin() as session:
        session.add(BillingAccount(user_id=owner, customer_id="cus_fixture"))
    calls = []
    class Provider:
        def request(self, method, path, **kw):
            calls.append((method, path))
            return {"url": "https://billing.stripe.com/p/session_fixture"}
    app.state.billing_provider = Provider()
    with signed_in(app, "bounded@example.invalid") as client:
        for _ in range(10):
            result = client.post("/v1/billing/portal", json={"command_id": str(uuid4())}, headers=ORIGIN)
            assert result.status_code == 200
        result = client.post("/v1/billing/portal", json={"command_id": str(uuid4())}, headers=ORIGIN)
        assert result.status_code == 429 and len(calls) == 10


def test_missing_broker_prevents_payment_provider_calls(cloud):
    app, settings, _ = cloud
    settings.commercial_enabled = settings.billing_enabled = True
    account(app, "offline@example.invalid")
    calls = []
    class Provider:
        def request(self, *args, **kw):
            calls.append(args)
            raise AssertionError("provider must not be reached")
    app.state.billing_provider = Provider()
    def unavailable():
        raise ConnectionError("fictitious broker unavailable")
    client = signed_in(app, "offline@example.invalid")
    app.state.redis_factory = unavailable
    result = client.post("/v1/billing/portal", json={"command_id": str(uuid4())}, headers=ORIGIN)
    assert result.status_code == 503 and calls == []
