import pytest
from design_state.assumption_lifecycle import transition_assumption

def test_valid_transitions():
    # unconfirmed -> confirmed
    a1 = {'id': 1, 'status': 'unconfirmed'}
    res = transition_assumption(a1, 'confirmed')
    assert res['status'] == 'confirmed'
    assert res is a1

    # unconfirmed -> rejected
    a2 = {'id': 2, 'status': 'unconfirmed'}
    assert transition_assumption(a2, 'rejected')['status'] == 'rejected'

    # confirmed -> superseded
    a3 = {'id': 3, 'status': 'confirmed'}
    assert transition_assumption(a3, 'superseded')['status'] == 'superseded'

    # confirmed -> unconfirmed
    a4 = {'id': 4, 'status': 'confirmed'}
    assert transition_assumption(a4, 'unconfirmed')['status'] == 'unconfirmed'

    # rejected -> unconfirmed
    a5 = {'id': 5, 'status': 'rejected'}
    assert transition_assumption(a5, 'unconfirmed')['status'] == 'unconfirmed'


def test_invalid_transitions():
    # superseded -> confirmed (superseded is terminal)
    a1 = {'id': 1, 'status': 'superseded'}
    with pytest.raises(ValueError):
        transition_assumption(a1, 'confirmed')

    # rejected -> confirmed (rejected must go to unconfirmed first)
    a2 = {'id': 2, 'status': 'rejected'}
    with pytest.raises(ValueError):
        transition_assumption(a2, 'confirmed')

    # unconfirmed -> superseded (must be confirmed first)
    a3 = {'id': 3, 'status': 'unconfirmed'}
    with pytest.raises(ValueError):
        transition_assumption(a3, 'superseded')


def test_invalid_status_values():
    a1 = {'id': 1, 'status': 'unknown'}
    with pytest.raises(ValueError):
        transition_assumption(a1, 'confirmed')

    a2 = {'id': 2, 'status': 'unconfirmed'}
    with pytest.raises(ValueError):
        transition_assumption(a2, 'unknown')


def test_same_status_transition():
    a1 = {'id': 1, 'status': 'unconfirmed'}
    res = transition_assumption(a1, 'unconfirmed')
    assert res['status'] == 'unconfirmed'
