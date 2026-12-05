import pytest

from app.state_machine import DeliveryStateMachine, Event as E, InvalidTransition, State as S


def run(sm, *events):
    for e in events:
        sm.handle(e)
    return sm.state


def test_happy_path_visits_every_main_state():
    sm = DeliveryStateMachine()
    seen = [sm.state]
    for e in [E.DISPATCH, E.NAV_STARTED, E.NAV_SUCCEEDED, E.UNLOCK_OK,
              E.RECEIPT_CONFIRMED, E.START_RETURN, E.RETURNED_HOME]:
        seen.append(sm.handle(e).to_state)
    assert seen == [S.WAITING, S.DISPATCHED, S.DRIVING, S.ARRIVED, S.UNLOCKED,
                    S.CONFIRMED, S.RETURNING, S.WAITING]


def test_cannot_unlock_before_arrival():
    sm = DeliveryStateMachine()
    run(sm, E.DISPATCH, E.NAV_STARTED)
    with pytest.raises(InvalidTransition):
        sm.handle(E.UNLOCK_OK)
    assert sm.state == S.DRIVING


def test_cannot_dispatch_while_busy():
    sm = DeliveryStateMachine()
    run(sm, E.DISPATCH)
    with pytest.raises(InvalidTransition):
        sm.handle(E.DISPATCH)


def test_safety_pause_only_while_moving():
    sm = DeliveryStateMachine()
    assert not sm.can(E.SAFETY_STOP)          # parked at home
    run(sm, E.DISPATCH, E.NAV_STARTED)
    t = sm.handle(E.SAFETY_STOP)
    assert sm.paused and t.from_state == t.to_state == S.DRIVING
    assert not sm.can(E.SAFETY_STOP)          # already paused
    sm.handle(E.SAFETY_CLEAR)
    assert not sm.paused


def test_pause_cleared_when_leaving_moving_state():
    sm = DeliveryStateMachine()
    run(sm, E.DISPATCH, E.NAV_STARTED, E.SAFETY_STOP, E.NAV_SUCCEEDED)
    assert sm.state == S.ARRIVED and not sm.paused


def test_nav_failure_returns_home():
    sm = DeliveryStateMachine()
    assert run(sm, E.DISPATCH, E.NAV_STARTED, E.NAV_FAILED) == S.FAILED
    assert run(sm, E.START_RETURN, E.RETURNED_HOME) == S.WAITING


def test_pickup_timeout_goes_straight_to_returning():
    sm = DeliveryStateMachine()
    assert run(sm, E.DISPATCH, E.NAV_STARTED, E.NAV_SUCCEEDED, E.PICKUP_TIMEOUT) == S.RETURNING


@pytest.mark.parametrize("prefix", [
    [E.DISPATCH],
    [E.DISPATCH, E.NAV_STARTED],
    [E.DISPATCH, E.NAV_STARTED, E.NAV_SUCCEEDED],
    [E.DISPATCH, E.NAV_STARTED, E.NAV_SUCCEEDED, E.UNLOCK_OK],
])
def test_abort_allowed_during_delivery(prefix):
    sm = DeliveryStateMachine()
    run(sm, *prefix)
    assert sm.handle(E.ABORT).to_state == S.ABORTED
    assert run(sm, E.START_RETURN) == S.RETURNING


def test_abort_not_allowed_when_idle_or_returning():
    sm = DeliveryStateMachine()
    assert not sm.can(E.ABORT)
    run(sm, E.DISPATCH, E.NAV_STARTED, E.NAV_FAILED, E.START_RETURN)
    assert not sm.can(E.ABORT)


def test_failed_return_needs_manual_reset():
    sm = DeliveryStateMachine()
    run(sm, E.DISPATCH, E.NAV_STARTED, E.NAV_FAILED, E.START_RETURN)
    assert run(sm, E.NAV_FAILED) == S.ERROR
    assert not sm.can(E.DISPATCH)
    assert run(sm, E.RESET) == S.WAITING
