import importlib

import pytest

import settings


@pytest.mark.parametrize(
    ("turn_urls", "turn_secret"),
    [
        ("turn:turn.example.com:3478", None),
        (None, "test-secret"),
    ],
    ids=["missing-secret", "missing-urls"],
)
def test_turn_urls_and_secret_must_be_configured_together(
    monkeypatch,
    turn_urls,
    turn_secret,
):
    with monkeypatch.context() as environment:
        if turn_urls is None:
            environment.delenv("PEER_CONNECT_TURN_URLS", raising=False)
        else:
            environment.setenv("PEER_CONNECT_TURN_URLS", turn_urls)

        if turn_secret is None:
            environment.delenv("PEER_CONNECT_TURN_SECRET", raising=False)
        else:
            environment.setenv("PEER_CONNECT_TURN_SECRET", turn_secret)

        with pytest.raises(ValueError, match="must be configured together"):
            importlib.reload(settings)

    importlib.reload(settings)


def test_turn_credential_ttl_must_be_positive_integer(monkeypatch):
    with monkeypatch.context() as environment:
        environment.setenv("PEER_CONNECT_TURN_CREDENTIAL_TTL", "0")

        with pytest.raises(ValueError, match="must be greater than zero"):
            importlib.reload(settings)

    importlib.reload(settings)
