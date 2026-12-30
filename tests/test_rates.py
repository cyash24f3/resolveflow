from datetime import UTC, datetime

import httpx
import pytest

from resolveflow.domain.common import DomainError
from resolveflow.domain.rates import URL, ReferenceRates, parse_rates


def feed(**overrides):
    import json

    return json.dumps(
        {
            "date": datetime.now(UTC).date().isoformat(),
            "amount": 1.0,
            "base": "INR",
            "rates": {"USD": 0.0105, "EUR": 0.01, "GBP": 0.008},
            **overrides,
        }
    ).encode()


def test_only_fetch_fixed_public_rates_and_round_once(monkeypatch):
    requests = []

    def handle(request):
        requests.append(str(request.url))
        assert not request.content
        return httpx.Response(200, content=feed())

    with httpx.Client(transport=httpx.MockTransport(handle)) as upstream:
        monkeypatch.setattr(httpx, "stream", upstream.stream)
        rates = ReferenceRates()
        assert rates.estimate(1000)["estimates_minor"] == {"USD": 11, "EUR": 10, "GBP": 8}
        assert rates.estimate(500)["amount_minor"] == 500
        assert requests == [URL]


@pytest.mark.parametrize(
    "change",
    [
        {"date": "2020-01-01"},
        {"date": "2090-01-01"},
        {"base": "USD"},
        {"amount": 2},
        {"rates": {"USD": -1}},
        {"rates": {"USD": True}},
    ],
)
def test_reject_wrong_or_outdated_rates(change):
    with pytest.raises((ValueError, KeyError)):
        parse_rates(feed(**change), datetime.now(UTC).date())


@pytest.mark.parametrize("status", [429, 502, 302, 200])
def test_unavailable_rates_back_off(monkeypatch, status):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            status, content=b"!" * 9000, headers={"Location": "https://example.test"}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as upstream:
        monkeypatch.setattr(httpx, "stream", upstream.stream)
        rates = ReferenceRates()
        for _ in range(2):
            with pytest.raises(DomainError) as e:
                rates.estimate(500)
            assert e.value.status == 503
        assert len(requests) == 1


def test_guest_policy_rollover_and_existing_seed(db, monkeypatch):
    from resolveflow.domain.policy import applicable_policy
    from resolveflow.storage import seed as seeding
    from resolveflow.storage.models import Order, Policy

    factory, _, _ = db
    with factory.begin() as s:
        old_hash = s.get(Policy, "POL-2026").source_hash
        s.delete(s.get(Policy, "POL-GUEST"))
        s.flush()
        seeding.seed(s)
        seeding.seed(s)
        assert old_hash == s.get(Policy, "POL-2026").source_hash
        for n, year in enumerate((2026, 2027, 2031)):
            token = f"XYZ{n}"
            monkeypatch.setattr(seeding, "now", lambda year=year: datetime(year, 1, 16, tzinfo=UTC))
            seeding.seed_guest_workspace(s, "guest-" + token, token)
            order = s.get(Order, f"ORD-D{token}3")
            assert applicable_policy(s, order).id == ("POL-2026" if year == 2026 else "POL-GUEST")
