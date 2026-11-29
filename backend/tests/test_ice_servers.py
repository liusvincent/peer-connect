import settings
from ice_servers import create_client_ice_servers


def test_create_client_ice_servers_without_turn(monkeypatch):
    monkeypatch.setattr(settings, "STUN_URLS", ("stun:stun.example.com:3478",))
    monkeypatch.setattr(settings, "TURN_URLS", ())
    monkeypatch.setattr(settings, "TURN_SECRET", None)

    servers = create_client_ice_servers("user-1", current_time=1000)

    assert len(servers) == 1
    assert servers[0].urls == ["stun:stun.example.com:3478"]
    assert servers[0].username is None
    assert servers[0].credential is None


def test_create_client_ice_servers_with_temporary_turn_credentials(monkeypatch):
    monkeypatch.setattr(settings, "STUN_URLS", ("stun:stun.example.com:3478",))
    monkeypatch.setattr(
        settings,
        "TURN_URLS",
        (
            "turn:turn.example.com:3478?transport=udp",
            "turns:turn.example.com:5349?transport=tcp",
        ),
    )
    monkeypatch.setattr(settings, "TURN_SECRET", "test-secret")
    monkeypatch.setattr(settings, "TURN_CREDENTIAL_TTL_SECONDS", 3600)

    servers = create_client_ice_servers("user-1", current_time=1000)

    assert len(servers) == 2
    assert servers[1].urls == [
        "turn:turn.example.com:3478?transport=udp",
        "turns:turn.example.com:5349?transport=tcp",
    ]
    assert servers[1].username == "4600:user-1"
    assert servers[1].credential == "ghSnf4PTGHhqoCtgUec6Sx0OluY="


def test_create_client_ice_servers_can_disable_all_discovery_servers(monkeypatch):
    monkeypatch.setattr(settings, "STUN_URLS", ())
    monkeypatch.setattr(settings, "TURN_URLS", ())
    monkeypatch.setattr(settings, "TURN_SECRET", None)

    assert create_client_ice_servers("user-1", current_time=1000) == []
