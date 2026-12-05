"""DeliveryManager: runs a delivery end to end.

Connects the state machine, the robot, the database and the live UI.
This is the 'delivery logic + system integration' layer.
"""
import asyncio
import contextlib
import secrets

from .db import Database
from .robot import WAYPOINTS, RobotInterface
from .state_machine import DeliveryStateMachine, Event, InvalidTransition, State

HOME = "HOME"


class ManagerError(Exception):
    """A request that is not allowed right now (shown to staff as a 409)."""


class DeliveryManager:
    def __init__(self, robot: RobotInterface, db: Database,
                 pickup_timeout_s: float = 120, max_pin_attempts: int = 5) -> None:
        self.robot = robot
        self.db = db
        self.sm = DeliveryStateMachine()
        self.pickup_timeout_s = pickup_timeout_s
        self.max_pin_attempts = max_pin_attempts
        self.active_id: int | None = None
        self.last_id: int | None = None
        self.safety_status = "clear"
        self.latch_locked = True
        self.progress: dict | None = None
        self.pin_attempts = 0
        self._nav_task: asyncio.Task | None = None
        self._pickup_task: asyncio.Task | None = None
        self._subscribers: set[asyncio.Queue] = set()
        robot.set_safety_callback(self.on_safety)

    # ------------------------------------------------------------ live updates
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _broadcast(self) -> None:
        snap = self.snapshot()
        for q in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(snap)

    def snapshot(self) -> dict:
        shown_id = self.active_id or self.last_id
        delivery = self.db.get_delivery(shown_id) if shown_id else None
        if delivery:
            delivery.pop("pin", None)  # never send the PIN to every screen
        return {
            "state": self.sm.state.value,
            "paused": self.sm.paused,
            "safety_status": self.safety_status,
            "latch_locked": self.latch_locked,
            "progress": self.progress,
            "active": self.active_id is not None,
            "delivery": delivery,
            "events": self.db.list_events(shown_id, limit=50) if shown_id else [],
        }

    # ------------------------------------------------------------ core helper
    def _fire(self, event: Event, details: str | None = None) -> None:
        tr = self.sm.handle(event)
        self.db.log_event(self.active_id, tr.from_state.value, tr.to_state.value,
                          event.value, details)
        self._broadcast()

    def _note(self, trigger: str, details: str) -> None:
        """Log something that is not a state change (e.g. wrong PIN)."""
        s = self.sm.state.value
        self.db.log_event(self.active_id, s, s, trigger, details)
        self._broadcast()

    def _finish(self, outcome: str) -> None:
        if self.active_id is not None:
            self.db.finish_delivery(self.active_id, outcome)

    # ------------------------------------------------------------ staff actions
    async def create_delivery(self, destination: str, requested_by: str, note: str = "") -> dict:
        if destination not in WAYPOINTS or destination == HOME:
            raise ManagerError(f"Unknown destination {destination!r}")
        if self.sm.state != State.WAITING:
            raise ManagerError(f"Robot is busy ({self.sm.state.value}). One delivery at a time.")
        pin = f"{secrets.randbelow(10000):04d}"
        self.active_id = self.last_id = self.db.create_delivery(destination, requested_by, note, pin)
        self.pin_attempts = 0
        self._fire(Event.DISPATCH, f"to {destination} by {requested_by}")
        self._nav_task = asyncio.create_task(self._outbound(destination))
        return {"delivery_id": self.active_id, "pin": pin}

    async def unlock(self, pin: str) -> None:
        if self.sm.state != State.ARRIVED:
            raise ManagerError("Box can only be unlocked after the robot has arrived.")
        if self.pin_attempts >= self.max_pin_attempts:
            raise ManagerError("Too many wrong PINs. Box locked; contact the sender.")
        delivery = self.db.get_delivery(self.active_id)
        if not secrets.compare_digest(pin, delivery["pin"]):
            self.pin_attempts += 1
            self._note("pin_rejected", f"attempt {self.pin_attempts}/{self.max_pin_attempts}")
            raise ManagerError("Wrong PIN.")
        self._cancel_pickup_timer()
        if not await self.robot.set_latch(locked=False):
            self._note("latch_error", "unlock command failed")
            raise ManagerError("Latch did not open.")
        self.latch_locked = False
        self._fire(Event.UNLOCK_OK)

    async def confirm(self, received_by: str = "") -> None:
        if self.sm.state != State.UNLOCKED:
            raise ManagerError("Nothing to confirm yet.")
        await self.robot.set_latch(locked=True)
        self.latch_locked = True
        self._fire(Event.RECEIPT_CONFIRMED, f"received by {received_by}" if received_by else None)
        self._finish("delivered")
        self._nav_task = asyncio.create_task(self._return_home(Event.START_RETURN))

    async def abort(self, reason: str = "cancelled by staff") -> None:
        if not self.sm.can(Event.ABORT):
            raise ManagerError(f"Cannot abort in {self.sm.state.value}.")
        self._cancel_pickup_timer()
        if self._nav_task and not self._nav_task.done():
            self._nav_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._nav_task
        await self.robot.cancel()
        if not self.latch_locked:
            await self.robot.set_latch(locked=True)
            self.latch_locked = True
        self._fire(Event.ABORT, reason)
        self._finish("aborted")
        self._nav_task = asyncio.create_task(self._return_home(Event.START_RETURN))

    async def reset(self) -> None:
        if self.sm.state != State.ERROR:
            raise ManagerError("Reset is only for the ERROR state.")
        self._fire(Event.RESET, "robot placed back at home base manually")
        self.active_id = None
        self._broadcast()

    # ------------------------------------------------------------ robot side
    def on_safety(self, status: str) -> None:
        """Called by the safety layer (Sarvesh) whenever its status changes."""
        self.safety_status = status
        if status != "clear" and self.sm.can(Event.SAFETY_STOP):
            self._fire(Event.SAFETY_STOP, status)
        elif status == "clear" and self.sm.can(Event.SAFETY_CLEAR):
            self._fire(Event.SAFETY_CLEAR)
        else:
            self._broadcast()

    def _on_feedback(self, waypoint: str, remaining: float, total: float) -> None:
        self.progress = {"waypoint": waypoint, "remaining_m": remaining, "total_m": total}
        self._broadcast()

    async def _outbound(self, destination: str) -> None:
        self._fire(Event.NAV_STARTED, f"goal {destination}")
        ok = await self.robot.navigate_to(destination, self._on_feedback)
        if ok:
            self._fire(Event.NAV_SUCCEEDED, f"at {destination}")
            self._pickup_task = asyncio.create_task(self._pickup_timer())
        else:
            self._fire(Event.NAV_FAILED, f"could not reach {destination}")
            self._finish("failed")
            await self._return_home(Event.START_RETURN)

    async def _pickup_timer(self) -> None:
        await asyncio.sleep(self.pickup_timeout_s)
        if self.sm.state == State.ARRIVED:
            self._fire(Event.PICKUP_TIMEOUT, f"no PIN within {self.pickup_timeout_s:.0f}s")
            self._finish("not_collected")
            self._nav_task = asyncio.create_task(self._return_home(None))

    def _cancel_pickup_timer(self) -> None:
        if self._pickup_task and not self._pickup_task.done():
            self._pickup_task.cancel()

    async def _return_home(self, trigger: Event | None) -> None:
        if trigger is not None:
            self._fire(trigger)
        ok = await self.robot.navigate_to(HOME, self._on_feedback)
        if ok:
            self._fire(Event.RETURNED_HOME)
            self.active_id = None
            self.progress = None
        else:
            self._fire(Event.NAV_FAILED, "could not return home")
        self._broadcast()


__all__ = ["DeliveryManager", "ManagerError", "InvalidTransition"]
