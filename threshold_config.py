"""Read positive percentage magnitudes from GitHub Actions environment."""
import os
from decimal import Decimal, InvalidOperation


def read_percent(name, default=None):
    raw = os.environ.get(name, default)
    if raw is None:
        raise ValueError(f"{name} must be configured")
    try:
        value = Decimal(raw)
        if value.is_finite() and value > 0:
            return value
    except InvalidOperation:
        pass
    raise ValueError(f"{name} must be a finite positive percentage")
