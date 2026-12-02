"""Plain configuration values handed to use cases.

Use cases never read the global settings (architecture standard, section 9).
`core/deps.py` builds these from the settings on every request, so a value changed
at runtime (for example in tests) is still honoured.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class OtpPolicy:
    rate_limit_seconds: int
    code_lifetime_seconds: int
    max_attempts: int
    provider: str


@dataclass(frozen=True)
class ReviewOtpPolicy:
    enabled: bool
    codes: Mapping[str, str]
    max_attempts: int
    lock_seconds: int
