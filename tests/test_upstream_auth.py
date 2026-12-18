"""Exercise the pinned upstream login through the connector's real client factory."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from aquario_sigaa_connector import service
from aquario_sigaa_connector.errors import ConnectorError, FailureKind


def _challenge(algorithm="PBKDF2/SHA-256"):
    return {
        "parameters": {
            "algorithm": algorithm,
            "cost": 1,
            "keyLength": 32,
            "keyPrefix": "0",
            "nonce": "00",
            "salt": "01",
        },
        "signature": "test-signature",
    }


def _install_transport(monkeypatch, *, algorithm="PBKDF2/SHA-256"):
    posts = []
    challenge = _challenge(algorithm)

    def handler(request):
        assert request.url.host == "sigaa.ufpb.br"
        if request.url.path == "/sigaa/gerarDesafioCaptcha":
            assert "JSESSIONID=test-session" in request.headers["cookie"]
            return httpx.Response(200, json=challenge)
        if request.method == "POST":
            posts.append(parse_qs(request.content.decode()))
            assert "JSESSIONID=test-session" in request.headers["cookie"]
            return httpx.Response(200, text="login submitted")
        if request.url.path == "/sigaa/logon.jsf":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "JSESSIONID=test-session; Path=/"},
                text='<form><input name="javax.faces.ViewState" value="test-viewstate">'
                '<altcha-widget name="altcha" challenge="/sigaa/gerarDesafioCaptcha">'
                "</altcha-widget></form>",
            )
        return httpx.Response(200, text="Sair do SIGAA")

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **_kwargs: httpx.MockTransport(handler))
    return posts, challenge


def test_real_client_answers_altcha_in_the_same_session_and_closes(monkeypatch):
    posts, challenge = _install_transport(monkeypatch)
    with service._create_sigaa_client("test-student", "test-password") as client:
        assert "Sair do SIGAA" in client._session.login()
    assert client._session._client.is_closed
    assert len(posts) == 1
    fields = posts[0]
    assert fields["form:login"] == ["test-student"]
    assert fields["form:senha"] == ["test-password"]
    payload = json.loads(base64.b64decode(fields["altcha"][0]))
    assert payload["challenge"] == challenge
    solution = payload["solution"]
    derived = hashlib.pbkdf2_hmac(
        "sha256", b"\x00" + struct.pack(">I", solution["counter"]), b"\x01", 1, 32
    ).hex()
    assert derived.startswith("0")
    assert solution["derivedKey"] == derived


def test_unsupported_challenge_does_not_post_password_or_blame_credentials(monkeypatch):
    posts, _ = _install_transport(monkeypatch, algorithm="Unsupported")
    command = service.SyncCommand(
        username="test-student", password=SecretStr("test-password"), expected_matricula=None
    )
    with pytest.raises(ConnectorError) as error:
        service.PucaVazSyncProvider().synchronize(command)
    assert error.value.kind is FailureKind.SIGAA_UNAVAILABLE
    assert posts == []
