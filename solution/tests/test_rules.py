from solution.report import (COMPLETED, DIALED, TELEPHONY_FAILED, YET_TO_REACH_OUT, Call, bucket,
                             build_calls, effective_disposition)

WF = "motor_renewal"
CATALOGUE = {
    (WF, "renewed"): (True, True),
    (WF, "not_interested"): (True, False),
    (WF, "callback_requested"): (False, False),
}


def test_effective_disposition_override_beats_any_set():
    call = Call("c1", sets=[(300, "e3", "callback_requested")], overrides=[(100, "e1", "renewed")])
    assert effective_disposition(call) == "renewed"


def test_effective_disposition_latest_wins():
    call = Call("c1", sets=[(100, "e1", "renewed"), (200, "e2", "callback_requested")])
    assert effective_disposition(call) == "callback_requested"
    call.overrides = [(500, "e5", "not_interested"), (400, "e4", "renewed")]
    assert effective_disposition(call) == "not_interested"


def test_effective_disposition_tie_broken_by_event_id():
    call = Call("c1", overrides=[(100, "e2", "renewed"), (100, "e1", "not_interested")])
    assert effective_disposition(call) == "renewed"


def test_effective_disposition_none():
    assert effective_disposition(Call("c1")) is None


def test_unknown_code_is_counted_and_ignored():
    rows = [
        (1, WF, "c1", "e1", "call.initiated", 10, None),
        (1, WF, "c1", "e2", "disposition.set", 20, "renewed"),
        (1, WF, "c1", "e3", "disposition.override", 30, "RENEWD"),  # unknown: must not win
    ]
    calls, unknown = build_calls(rows, CATALOGUE)
    assert unknown == 1
    assert effective_disposition(calls[1]["c1"]) == "renewed"


def test_bucket_order():
    failed = Call("a", initiated_at=1, telephony_failed=True)
    dialed = Call("b", initiated_at=2)
    terminal = Call("c", initiated_at=3, telephony_failed=True, sets=[(4, "e", "not_interested")])
    non_terminal = Call("d", initiated_at=5, sets=[(6, "e", "callback_requested")])

    assert bucket([], WF, CATALOGUE) == YET_TO_REACH_OUT
    assert bucket([failed, terminal], WF, CATALOGUE) == COMPLETED       # completed beats failed
    assert bucket([failed, failed], WF, CATALOGUE) == TELEPHONY_FAILED
    assert bucket([failed, dialed], WF, CATALOGUE) == DIALED
    assert bucket([non_terminal], WF, CATALOGUE) == DIALED
