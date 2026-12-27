"""Read positive percentage magnitudes from GitHub Actions environment."""
import os
from decimal import Decimal, InvalidOperation


def read_percent(name, default=None):
    """Require an environment value unless a legacy caller supplies a default."""
    raw = os.environ.get(name, default)
    if raw is None:
        message = f"{name} is required in the workflow environment"
        print(message)
        raise ValueError(message)
    try:
        value = Decimal(raw)
        if value.is_finite() and value > 0:
            return value
    except InvalidOperation:
        pass
    message = f"{name} must be a finite positive percentage"
    print(message)
    raise ValueError(message)
