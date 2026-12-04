"""The Codex login round trip (digest/codex_auth.py) against a fake vault."""

import io
import json
import stat
import urllib.error

import pytest

from digest.codex_auth import CodexLogin, CodexLoginError

URL = "https://digest-vault.vault.azure.net/secrets/digest-codex-auth"
LOGIN = json.dumps({"tokens": {"refresh_token": "SECRET_REFRESH_1"}})
REFRESHED = json.dumps({"tokens": {"refresh_token": "SECRET_REFRESH_2"}})


class FakeVault:
    """One secret with versions; `fail` makes a method raise that HTTP status."""

    def __init__(self, value=LOGIN, fail=None):
        self.versions = [value]
        self.requests: list[str] = []
        self.fail = fail or {}

    def get_token(self, scope):
        assert scope == "https://vault.azure.net/.default"
        return type("Token", (), {"token": "mi-token"})()

    def open(self, request, timeout):
        method = request.get_method()
        self.requests.append(method)
        assert request.full_url == f"{URL}?api-version=7.4"
        assert request.get_header("Authorization") == "Bearer mi-token"
        assert timeout == 30
        if method in self.fail:
            raise urllib.error.HTTPError(
                request.full_url, self.fail[method], "SECRET_BODY", None, None
            )
        if method == "PUT":
            self.versions.append(json.loads(request.data)["value"])
        body = {"value": self.versions[-1], "id": f"{URL}/v{len(self.versions)}"}
        return io.BytesIO(json.dumps(body).encode())


def _login(tmp_path, vault):
    return CodexLogin(URL, tmp_path / "codex", credential=vault, opener=vault.open)


def test_restore_writes_a_private_auth_file(tmp_path):
    vault = FakeVault()

    _login(tmp_path, vault).restore()

    auth = tmp_path / "codex" / "auth.json"
    assert auth.read_text() == LOGIN
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600
    assert stat.S_IMODE(auth.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    "vault",
    [FakeVault(fail={"GET": 403}), FakeVault("not json"), FakeVault("[]"), FakeVault(7)],
    ids=["forbidden", "not-json", "not-an-object", "not-a-string"],
)
def test_restore_fails_closed_without_quoting_the_vault_or_the_login(tmp_path, vault):
    with pytest.raises(CodexLoginError) as excinfo:
        _login(tmp_path, vault).restore()

    assert "SECRET" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    assert not (tmp_path / "codex").exists()


def test_untouched_login_is_not_written_back_and_a_refreshed_one_is(tmp_path):
    vault = FakeVault()
    login = _login(tmp_path, vault)
    login.restore()

    assert login.store() == "unchanged"
    assert vault.requests == ["GET"]

    (tmp_path / "codex" / "auth.json").write_text(REFRESHED)
    assert login.store() == "stored"
    assert vault.versions == [LOGIN, REFRESHED]


def test_store_sends_the_login_as_a_json_secret(tmp_path):
    sent = {}
    vault = FakeVault()
    original_open = vault.open

    def spy(request, timeout):
        if request.get_method() == "PUT":
            sent.update(json.loads(request.data))
        return original_open(request, timeout)

    login = CodexLogin(URL, tmp_path / "codex", credential=vault, opener=spy)
    login.restore()
    (tmp_path / "codex" / "auth.json").write_text(REFRESHED)

    assert login.store() == "stored"
    assert sent == {"value": REFRESHED, "contentType": "application/json"}


def test_login_stored_by_someone_else_during_the_run_is_kept(tmp_path):
    vault = FakeVault()
    login = _login(tmp_path, vault)
    login.restore()
    vault.versions.append('{"reseeded": true}')
    (tmp_path / "codex" / "auth.json").write_text(REFRESHED)

    assert login.store() == "conflict"
    assert vault.versions == [LOGIN, '{"reseeded": true}']


@pytest.mark.parametrize(
    "mutate",
    [
        lambda auth, vault: (auth.write_text(REFRESHED), vault.fail.update(PUT=403)),
        lambda auth, vault: auth.write_text("truncated {"),
        lambda auth, vault: auth.write_text(json.dumps({"pad": "x" * 25_000})),
        lambda auth, vault: auth.unlink(),
    ],
    ids=["vault-refuses", "truncated", "oversized", "missing"],
)
def test_lost_refresh_is_reported_as_failed_and_never_raises(tmp_path, mutate):
    vault = FakeVault()
    login = _login(tmp_path, vault)
    login.restore()
    mutate(tmp_path / "codex" / "auth.json", vault)

    assert login.store() == "failed"
    assert vault.versions == [LOGIN]


def test_store_without_a_restore_is_failed(tmp_path):
    assert _login(tmp_path, FakeVault()).store() == "failed"
