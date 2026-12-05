"""Robot interface + a simulated robot.

The DeliveryManager only talks to the robot through RobotInterface.
Today we plug in MockRobot; later, RosRobot (robot_ros.py) implements the same
methods using Hardik's navigation action, Sarvesh's safety topic and the
ESP32 latch service — and nothing else in the app has to change.
"""
import asyncio
from typing import Callable, Protocol

# Corridor positions in metres along the fixed test route.
WAYPOINTS = {
    "HOME": {"name": "Pharmacy (home base)", "x": 0.0},
    "WARD_A": {"name": "Ward A", "x": 12.0},
    "WARD_B": {"name": "Ward B", "x": 24.0},
    "WARD_C": {"name": "Ward C", "x": 36.0},
}

FeedbackCb = Callable[[str, float, float], None]   # (waypoint, remaining_m, total_m)
SafetyCb = Callable[[str], None]                    # "clear" | "person" | "obstacle" | "estop"


class RobotInterface(Protocol):
    def set_safety_callback(self, cb: SafetyCb) -> None: ...
    async def navigate_to(self, waypoint: str, on_feedback: FeedbackCb) -> bool: ...
    async def cancel(self) -> None: ...
    async def set_latch(self, locked: bool) -> bool: ...


class MockRobot:
    """Pretends to drive along a 1-D corridor. Good enough to demo the app."""

    def __init__(self, speed_mps: float = 1.5, tick_s: float = 0.2) -> None:
        self.speed = speed_mps
        self.tick = tick_s
        self.x = WAYPOINTS["HOME"]["x"]
        self.safety = "clear"
        self.latch_locked = True
        self.fail_next = False
        self._safety_cb: SafetyCb | None = None

    def set_safety_callback(self, cb: SafetyCb) -> None:
        self._safety_cb = cb

    # Demo hook: stands in for Sarvesh's person/obstacle detector.
    def set_safety(self, status: str) -> None:
        self.safety = status
        if self._safety_cb:
            self._safety_cb(status)

    async def navigate_to(self, waypoint: str, on_feedback: FeedbackCb) -> bool:
        target = WAYPOINTS[waypoint]["x"]
        total = abs(target - self.x)
        fail_at = total / 2 if self.fail_next else None
        self.fail_next = False
        while abs(target - self.x) > 1e-6:
            await asyncio.sleep(self.tick)
            if self.safety != "clear":
                continue  # held by safety layer
            step = min(self.speed * self.tick, abs(target - self.x))
            self.x += step if target > self.x else -step
            remaining = abs(target - self.x)
            on_feedback(waypoint, round(remaining, 2), round(total, 2))
            if fail_at is not None and remaining <= fail_at:
                return False  # simulated: path blocked / localisation lost
        return True

    async def cancel(self) -> None:
        pass  # the manager cancels the navigate_to task; robot just stops where it is

    async def set_latch(self, locked: bool) -> bool:
        await asyncio.sleep(0.2)  # servo travel time
        self.latch_locked = locked
        return True
