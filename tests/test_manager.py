"""End-to-end delivery flows against a fast simulated robot."""
import asyncio

import pytest

from app.db import Database
from app.manager import DeliveryManager, ManagerError
from app.robot import MockRobot
from app.state_machine import State as S


def make(pickup_timeout_s=5.0):
    robot = MockRobot(speed_mps=200, tick_s=0.01)
    return robot, DeliveryManager(robot, Database(":memory:"), pickup_timeout_s=pickup_timeout_s)


async def wait_for(m, state, timeout=3.0):
    async def _w():
        while m.sm.state != state:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_w(), timeout)


def triggers(m, delivery_id):
    return [e["trigger"] for e in m.db.list_events(delivery_id)]


def test_full_successful_delivery_is_logged():
    async def go():
        robot, m = make()
        r = await m.create_delivery("WARD_B", "Anita", "insulin")
        await wait_for(m, S.ARRIVED)
        await m.unlock(r["pin"])
        assert not robot.latch_locked
        await m.confirm("Ravi")
        assert robot.latch_locked
        await wait_for(m, S.WAITING)
        assert triggers(m, r["delivery_id"]) == [
            "dispatch", "nav_started", "nav_succeeded", "unlock_ok",
            "receipt_confirmed", "start_return", "returned_home"]
        assert m.db.get_delivery(r["delivery_id"])["outcome"] == "delivered"
        assert m.db.stats()["success_rate"] == 100.0
    asyncio.run(go())


def test_wrong_pin_rejected_and_logged():
    async def go():
        robot, m = make()
        r = await m.create_delivery("WARD_A", "Anita")
        await wait_for(m, S.ARRIVED)
        wrong = "0000" if r["pin"] != "0000" else "1111"
        with pytest.raises(ManagerError):
            await m.unlock(wrong)
        assert robot.latch_locked and m.sm.state == S.ARRIVED
        assert "pin_rejected" in triggers(m, r["delivery_id"])
    asyncio.run(go())


def test_only_one_delivery_at_a_time():
    async def go():
        _, m = make()
        await m.create_delivery("WARD_A", "Anita")
        with pytest.raises(ManagerError):
            await m.create_delivery("WARD_B", "Bala")
    asyncio.run(go())


def test_pickup_timeout_returns_home_not_collected():
    async def go():
        _, m = make(pickup_timeout_s=0.1)
        r = await m.create_delivery("WARD_A", "Anita")
        await wait_for(m, S.WAITING)
        assert m.db.get_delivery(r["delivery_id"])["outcome"] == "not_collected"
        assert "pickup_timeout" in triggers(m, r["delivery_id"])
    asyncio.run(go())


def test_navigation_failure_returns_home():
    async def go():
        robot, m = make()
        robot.fail_next = True
        r = await m.create_delivery("WARD_C", "Anita")
        await wait_for(m, S.WAITING)
        assert m.db.get_delivery(r["delivery_id"])["outcome"] == "failed"
        assert "nav_failed" in triggers(m, r["delivery_id"])
    asyncio.run(go())


def test_safety_stop_pauses_and_resumes():
    async def go():
        robot = MockRobot(speed_mps=20, tick_s=0.01)
        m = DeliveryManager(robot, Database(":memory:"))
        r = await m.create_delivery("WARD_C", "Anita")
        await wait_for(m, S.DRIVING)
        await asyncio.sleep(0.05)
        robot.set_safety("person")
        assert m.sm.paused
        x = robot.x
        await asyncio.sleep(0.1)
        assert robot.x == x               # robot held still
        robot.set_safety("clear")
        await wait_for(m, S.ARRIVED)
        t = triggers(m, r["delivery_id"])
        assert t.index("safety_stop") < t.index("safety_clear") < t.index("nav_succeeded")
    asyncio.run(go())


def test_abort_with_box_open_relocks_and_returns():
    async def go():
        robot, m = make()
        r = await m.create_delivery("WARD_A", "Anita")
        await wait_for(m, S.ARRIVED)
        await m.unlock(r["pin"])
        await m.abort()
        assert robot.latch_locked
        await wait_for(m, S.WAITING)
        assert m.db.get_delivery(r["delivery_id"])["outcome"] == "aborted"
    asyncio.run(go())


def test_abort_while_driving():
    async def go():
        robot = MockRobot(speed_mps=5, tick_s=0.01)
        m = DeliveryManager(robot, Database(":memory:"))
        r = await m.create_delivery("WARD_C", "Anita")
        await wait_for(m, S.DRIVING)
        await asyncio.sleep(0.05)
        robot.speed = 500
        await m.abort()
        await wait_for(m, S.WAITING)
        assert "abort" in triggers(m, r["delivery_id"])
        assert robot.x == 0.0
    asyncio.run(go())
