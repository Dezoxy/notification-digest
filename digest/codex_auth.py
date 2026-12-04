"""The ChatGPT login behind `codex exec`, kept as one Key Vault secret.

Codex has no long-lived subscription token. Its login is a file, `auth.json`,
which the CLI rewrites whenever it refreshes its tokens: a copy that is never
written back stops working, and two copies of one login invalidate each other.

Each Azure job that calls the model restores the secret into CODEX_HOME after
it holds the state lease and stores a changed file back, as a new secret
version, before it releases the lease (digest/cloud_run.py's `run_job`). The
lease is what makes one login safe for every job: only one of them runs at a
time. Seeding and recovery: docs/azure-migration.md, "Codex login".

The login is a credential for the whole ChatGPT account. Nothing here logs it,
a vault response body or an exception message; failures name a step and an
exception type only.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_API_VERSION = "7.4"
_VAULT_SCOPE = "https://vault.azure.net/.default"
_REQUEST_SECONDS = 30
# A Key Vault secret holds 25 KB.
_MAX_BYTES = 24_000


class CodexLoginError(Exception):
    """The login could not be restored. The message never quotes the vault or the login."""


def _is_login(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


class CodexLogin:
    """One job execution's copy of the login: restore it, then store it back."""

    def __init__(
        self,
        secret_url: str,
        codex_home: Path,
        identity_client_id: str | None = None,
        *,
        credential: Any = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        self._secret_url = secret_url
        self._auth_path = codex_home / "auth.json"
        self._identity_client_id = identity_client_id
        self._credential = credential
        self._opener = opener
        self._restored: str | None = None
        self._version: str | None = None

    def _call(self, method: str, body: dict[str, str] | None = None) -> dict[str, Any]:
        """One Key Vault request as the job's managed identity."""
        if self._credential is None:
            from azure.identity import ManagedIdentityCredential

            self._credential = ManagedIdentityCredential(client_id=self._identity_client_id)
        token = self._credential.get_token(_VAULT_SCOPE).token
        request = urllib.request.Request(
            f"{self._secret_url}?api-version={_API_VERSION}",
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
            method=method,
        )
        with self._opener(request, timeout=_REQUEST_SECONDS) as response:
            parsed = json.loads(response.read())
        if not isinstance(parsed, dict):
            raise ValueError("unexpected vault response")
        return parsed

    def restore(self) -> None:
        """Write `auth.json` into a private CODEX_HOME. Raises CodexLoginError."""
        try:
            secret = self._call("GET")
        except Exception as exc:
            raise CodexLoginError(f"vault read failed: {type(exc).__name__}") from None
        value, version = secret.get("value"), secret.get("id")
        if not _is_login(value) or not isinstance(version, str):
            raise CodexLoginError("the vault secret is not a login file")
        try:
            self._auth_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(self._auth_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                target.write(value)
        except OSError as exc:
            raise CodexLoginError(f"login file write failed: {type(exc).__name__}") from None
        self._restored, self._version = value, version

    def store(self) -> str:
        """Store `auth.json` back when the CLI refreshed it. Never raises.

        Returns "unchanged", "stored", "conflict" or "failed". A conflict means
        someone stored a login after this job restored its copy (a reseed):
        theirs is kept. A failed store loses the refreshed tokens, so the
        caller logs it as a job failure.
        """
        if self._restored is None:
            return "failed"
        try:
            value = self._auth_path.read_text(encoding="utf-8")
            if value == self._restored:
                return "unchanged"
            if not _is_login(value) or len(value.encode("utf-8")) > _MAX_BYTES:
                return "failed"
            if self._call("GET").get("id") != self._version:
                return "conflict"
            self._call("PUT", {"value": value, "contentType": "application/json"})
            return "stored"
        except Exception:
            # The cause is dropped on purpose: it may quote a token.
            return "failed"
