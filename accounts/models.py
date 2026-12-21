"""Typed account credentials and lease values shared by account providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class AccountRegion(StrEnum):
    JP = "jp"
    EN = "en"
    TW = "tw"
    KR = "kr"


class InvalidAccountReason(StrEnum):
    CREDENTIAL_INVALID = "credential_invalid"
    AUTHENTICATION_FAILED = "authentication_failed"
    ACCOUNT_RESTRICTED = "account_restricted"
    UNKNOWN = "unknown"


@dataclass(frozen=True, repr=False)
class JpEnCredential:
    region: AccountRegion
    user_id: str
    credential: str = field(repr=False)
    signature: str = field(repr=False)
    # Registration device fingerprint. Present on remotely provisioned
    # accounts; legacy local accounts carry none (all fields empty).
    install_id: str = field(default="", repr=False)
    x_if: str = field(default="", repr=False)
    x_kc: str = field(default="", repr=False)
    device_model: str = field(default="", repr=False)
    os_version: str = field(default="", repr=False)
    user_agent: str = field(default="", repr=False)
    # x-platform the device fields above belong to, when the account service
    # reports one. Leases from before the JP/EN Android switch carry none;
    # their device fields are the legacy iOS identity.
    platform: str = field(default="", repr=False)
    # Credential ticket metadata from the registration JWT, when known.
    issued_at: datetime | None = None
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.region not in (AccountRegion.JP, AccountRegion.EN):
            raise ValueError("JP/EN credential requires region jp or en")
        if not self.user_id or not self.credential or not self.signature:
            raise ValueError("JP/EN credential fields must be non-empty")
        fingerprint = (
            self.install_id,
            self.x_if,
            self.x_kc,
            self.device_model,
            self.os_version,
            self.user_agent,
        )
        if any(fingerprint) and not all(fingerprint):
            raise ValueError("JP/EN device fingerprint fields are all-or-nothing")
        for name in ("issued_at", "expires_at"):
            value = getattr(self, name)
            if value is None:
                continue
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("JP/EN credential timestamps must be timezone-aware")
            object.__setattr__(self, name, value.astimezone(UTC))

    @property
    def has_device_fingerprint(self) -> bool:
        return bool(self.install_id)

    def __repr__(self) -> str:
        return f"JpEnCredential(region={self.region.value!r})"


@dataclass(frozen=True, repr=False)
class TwKrCredential:
    region: AccountRegion
    sdk_open_id: str
    access_token: str = field(repr=False)
    device_id: str = field(repr=False)
    install_id: str = field(repr=False)
    user_agent: str = field(repr=False)
    device_model: str = field(repr=False)
    os_version: str = field(repr=False)
    # Optional x-platform / x-operatingsystem values from the account service.
    # Empty when the service does not return them.
    platform: str = field(default="", repr=False)
    operating_system: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.region not in (AccountRegion.TW, AccountRegion.KR):
            raise ValueError("TW/KR credential requires region tw or kr")
        if not all(
            (
                self.sdk_open_id,
                self.access_token,
                self.device_id,
                self.install_id,
                self.user_agent,
                self.device_model,
                self.os_version,
            )
        ):
            raise ValueError("TW/KR credential fields must be non-empty")

    def __repr__(self) -> str:
        return f"TwKrCredential(region={self.region.value!r})"


type AccountCredential = JpEnCredential | TwKrCredential


@dataclass(frozen=True)
class AccountLease:
    lease_id: str
    consumer: str
    expires_at: datetime
    credential: AccountCredential = field(repr=False)

    def __post_init__(self) -> None:
        if not self.lease_id or not self.consumer:
            raise ValueError("lease id and consumer must be non-empty")
        if self.expires_at.tzinfo is None:
            raise ValueError("lease expiry must be timezone-aware")
        object.__setattr__(self, "expires_at", self.expires_at.astimezone(UTC))

    @property
    def region(self) -> AccountRegion:
        return self.credential.region

    def is_expired(self, now: datetime | None = None) -> bool:
        observed_at = datetime.now(UTC) if now is None else now
        if observed_at.tzinfo is None:
            raise ValueError("expiry comparison time must be timezone-aware")
        return observed_at.astimezone(UTC) >= self.expires_at
