"""Server-side providers for TMS credentials."""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from typing import Protocol


class CredentialError(ValueError):
    """Raised when a TMS credential cannot be resolved safely."""


class TMSCredentialProvider(Protocol):
    def register(self, tenant_id: str, supplied_key: str | None) -> str: ...

    def resolve(self, tenant_id: str, credential_ref: str) -> str: ...


class InMemoryCredentialProvider:
    """Process-local provider for explicitly enabled development/evaluation use."""

    def __init__(self, ttl_seconds: float = 28800) -> None:
        if ttl_seconds <= 0:
            raise ValueError("credential reference lifetime must be positive")
        self._ttl_seconds = ttl_seconds
        self._credentials: dict[str, tuple[str, str, float]] = {}
        self._lock = threading.Lock()

    def register(self, tenant_id: str, supplied_key: str | None) -> str:
        if not supplied_key or not supplied_key.strip():
            raise CredentialError("TMS credential is required")
        credential_ref = secrets.token_urlsafe(32)
        expires_at = time.monotonic() + self._ttl_seconds
        with self._lock:
            self._credentials[credential_ref] = (tenant_id, supplied_key, expires_at)
        return credential_ref

    def resolve(self, tenant_id: str, credential_ref: str) -> str:
        with self._lock:
            entry = self._credentials.get(credential_ref)
            if entry is not None and entry[2] <= time.monotonic():
                del self._credentials[credential_ref]
                entry = None
        if entry is None or entry[0] != tenant_id:
            raise CredentialError("TMS credential is unavailable")
        return entry[1]


class EnvironmentCredentialProvider:
    """Resolve tenant credentials injected into the server environment."""

    def __init__(self, credentials: dict[str, str] | None = None) -> None:
        if credentials is None:
            raw_mapping = os.getenv("TMS_TENANT_CREDENTIALS_JSON")
            if raw_mapping:
                try:
                    value = json.loads(raw_mapping)
                except (TypeError, ValueError) as exc:
                    raise CredentialError("server TMS credential configuration is invalid") from exc
                if not isinstance(value, dict):
                    raise CredentialError("server TMS credential configuration is invalid")
                credentials = value
            else:
                default_key = os.getenv("TMS_API_KEY")
                credentials = {"default": default_key} if default_key else {}

        if not isinstance(credentials, dict) or not all(
            isinstance(tenant, str)
            and tenant
            and isinstance(key, str)
            and key.strip()
            for tenant, key in credentials.items()
        ):
            raise CredentialError("server TMS credential configuration is invalid")
        self._credentials = dict(credentials)

    @property
    def is_configured(self) -> bool:
        return bool(self._credentials)

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._credentials))

    def register(self, tenant_id: str, supplied_key: str | None) -> str:
        del supplied_key
        if tenant_id not in self._credentials:
            raise CredentialError("TMS credential is not configured for this tenant")
        return tenant_id

    def resolve(self, tenant_id: str, credential_ref: str) -> str:
        if credential_ref != tenant_id:
            raise CredentialError("TMS credential is unavailable")
        key = self._credentials.get(tenant_id)
        if key is None:
            raise CredentialError("TMS credential is unavailable")
        return key
