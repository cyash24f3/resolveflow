"""Read-only reference estimates. Never send proposal or customer data to the rate feed."""

import json
import threading
import time
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, DecimalException

import httpx

from resolveflow.domain.common import DomainError

URL = "https://api.frankfurter.dev/v1/latest?base=INR&symbols=USD,EUR,GBP"
CURRENCIES = ("USD", "EUR", "GBP")


def parse_rates(raw, today):
    data = json.loads(raw, parse_float=Decimal)
    if (
        not isinstance(data, dict)
        or data.get("base") != "INR"
        or str(data.get("amount")) not in ("1", "1.0")
    ):
        raise ValueError("Wrong reference units")
    as_of = date.fromisoformat(data["date"])
    if not 0 <= (today - as_of).days <= 7:
        raise ValueError("Invalid reference date")
    values = {}
    for code in CURRENCIES:
        value = data["rates"][code]
        if type(value) not in (Decimal, int) or not Decimal("0.000001") <= value <= 10:
            raise ValueError("Invalid reference rate")
        values[code] = Decimal(value)
    return as_of, values


class ReferenceRates:
    def __init__(self):
        self.lock = threading.Lock()
        self.cache = None
        self.retry_after = 0.0

    def load(self):
        # Bound contention during an outage. An unavailable feed never blocks approval.
        unavailable = DomainError(
            "rates_unavailable", "Reference rates unavailable. The refund remains in INR.", 503
        )
        if not self.lock.acquire(timeout=0.5):
            raise unavailable
        try:
            current = time.monotonic()
            today = datetime.now(UTC).date()
            if self.cache:
                expires, as_of, rates = self.cache
                if current < expires and 0 <= (today - as_of).days <= 7:
                    return as_of, rates
            if current < self.retry_after:
                raise unavailable
            try:
                with httpx.stream(
                    "GET", URL, timeout=httpx.Timeout(4, connect=2), follow_redirects=False
                ) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for block in response.iter_bytes():
                        if len(raw) + len(block) > 8192 or time.monotonic() - current > 6:
                            raise ValueError("Rate response exceeded budget")
                        raw.extend(block)
                as_of, rates = parse_rates(raw, today)
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                DecimalException,
                RecursionError,
            ):
                self.retry_after = time.monotonic() + 60
                raise unavailable from None
            self.cache = (time.monotonic() + 3600, as_of, rates)
            return as_of, rates
        finally:
            self.lock.release()

    def estimate(self, amount_minor):
        as_of, rates = self.load()
        return {
            "as_of": as_of.isoformat(),
            "source": "Frankfurter",
            "base": "INR",
            "amount_minor": amount_minor,
            "estimates_minor": {
                code: int((amount_minor * value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                for code, value in rates.items()
            },
        }


reference_rates = ReferenceRates()
