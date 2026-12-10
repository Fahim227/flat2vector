from tests.fakes import FakeProgressBus
from tests.features.jobs.progress_bus_contract import check_progress_bus_contract


async def test_fake_satisfies_progress_bus_contract() -> None:
    bus = FakeProgressBus()
    await check_progress_bus_contract(bus, "job_" + "1".zfill(22))
    assert bus.active_subscriptions == 0
