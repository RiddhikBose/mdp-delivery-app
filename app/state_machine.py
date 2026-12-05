"""Delivery state machine for the hospital delivery robot.

Pure Python, no ROS and no web code, so it can be unit-tested on any laptop.
Every allowed move is listed in TRANSITIONS; anything else raises
InvalidTransition. This table is the single source of truth for the
delivery logic (and the state diagram in the report).
"""
from dataclasses import dataclass
from enum import Enum


class State(str, Enum):
    WAITING = "WAITING"          # at home base, ready for a job
    DISPATCHED = "DISPATCHED"    # job accepted, sending goal to navigation
    DRIVING = "DRIVING"          # travelling to the ward
    ARRIVED = "ARRIVED"          # at the ward, waiting for staff PIN
    UNLOCKED = "UNLOCKED"        # correct PIN entered, box open
    CONFIRMED = "CONFIRMED"      # staff confirmed receipt, box locked again
    RETURNING = "RETURNING"      # travelling back to home base
    FAILED = "FAILED"            # could not reach the ward
    ABORTED = "ABORTED"          # cancelled by staff
    ERROR = "ERROR"              # could not get home; needs manual reset


class Event(str, Enum):
    DISPATCH = "dispatch"
    NAV_STARTED = "nav_started"
    NAV_SUCCEEDED = "nav_succeeded"
    NAV_FAILED = "nav_failed"
    UNLOCK_OK = "unlock_ok"
    PICKUP_TIMEOUT = "pickup_timeout"
    RECEIPT_CONFIRMED = "receipt_confirmed"
    START_RETURN = "start_return"
    RETURNED_HOME = "returned_home"
    ABORT = "abort"
    RESET = "reset"
    SAFETY_STOP = "safety_stop"
    SAFETY_CLEAR = "safety_clear"


S, E = State, Event

TRANSITIONS: dict[tuple[State, Event], State] = {
    (S.WAITING, E.DISPATCH): S.DISPATCHED,
    (S.DISPATCHED, E.NAV_STARTED): S.DRIVING,
    (S.DRIVING, E.NAV_SUCCEEDED): S.ARRIVED,
    (S.DRIVING, E.NAV_FAILED): S.FAILED,
    (S.ARRIVED, E.UNLOCK_OK): S.UNLOCKED,
    (S.ARRIVED, E.PICKUP_TIMEOUT): S.RETURNING,
    (S.UNLOCKED, E.RECEIPT_CONFIRMED): S.CONFIRMED,
    (S.CONFIRMED, E.START_RETURN): S.RETURNING,
    (S.FAILED, E.START_RETURN): S.RETURNING,
    (S.ABORTED, E.START_RETURN): S.RETURNING,
    (S.RETURNING, E.RETURNED_HOME): S.WAITING,
    (S.RETURNING, E.NAV_FAILED): S.ERROR,
    (S.ERROR, E.RESET): S.WAITING,
}

# Staff may cancel a delivery from any of these states.
ABORTABLE = {S.DISPATCHED, S.DRIVING, S.ARRIVED, S.UNLOCKED}
# Safety pauses only make sense while the robot is moving.
MOVING = {S.DRIVING, S.RETURNING}


class InvalidTransition(Exception):
    pass


@dataclass
class Transition:
    from_state: State
    to_state: State
    event: Event


class DeliveryStateMachine:
    def __init__(self) -> None:
        self.state = State.WAITING
        self.paused = False  # True while the safety layer is holding the robot

    def can(self, event: Event) -> bool:
        if event == E.ABORT:
            return self.state in ABORTABLE
        if event == E.SAFETY_STOP:
            return self.state in MOVING and not self.paused
        if event == E.SAFETY_CLEAR:
            return self.paused
        return (self.state, event) in TRANSITIONS

    def handle(self, event: Event) -> Transition:
        if not self.can(event):
            raise InvalidTransition(f"{event.value} not allowed in {self.state.value}"
                                    + (" (paused)" if self.paused else ""))
        old = self.state
        if event == E.SAFETY_STOP:
            self.paused = True
            return Transition(old, old, event)
        if event == E.SAFETY_CLEAR:
            self.paused = False
            return Transition(old, old, event)
        new = S.ABORTED if event == E.ABORT else TRANSITIONS[(old, event)]
        self.state = new
        if new not in MOVING:
            self.paused = False
        return Transition(old, new, event)
