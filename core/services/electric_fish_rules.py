"""Shared gameplay configuration parsing for electric fishing."""

import math


def electric_fish_parameters(config):
    """Read current gameplay settings on every call, with settlement defaults."""
    settings = config.get("electric_fish", {})

    def number(key, default):
        try:
            value = float(settings.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if math.isfinite(value) else default

    return (min(1.0, max(0.0, number("base_success_rate", .6))),
            max(0.0, number("failure_penalty_max_rate", .5)))
