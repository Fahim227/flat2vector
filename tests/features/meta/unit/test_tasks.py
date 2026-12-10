from app.features.meta.tasks import ping


def test_ping_returns_pong() -> None:
    assert ping() == "pong"


def test_ping_task_name() -> None:
    assert ping.name == "meta.ping"
