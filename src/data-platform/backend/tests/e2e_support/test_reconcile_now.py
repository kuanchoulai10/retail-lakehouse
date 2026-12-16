"""Test reconcile_now, which asks for a check and returns the record it made once its plan start is known."""

from __future__ import annotations

import httpx
import pytest

from e2e.support import PlatformApi, reconcile_now

UUID = "00000000-0000-4000-8000-000000000001"
OLD = {"reconciliation_id": "rc-old", "wake_reasons": {"reconcile_now": 1}, "plan_start": "started"}
SCHEDULED = {"reconciliation_id": "rc-sched", "wake_reasons": {"schedule": 1}, "plan_start": "nothing_to_start"}
NEW = {"reconciliation_id": "rc-new", "wake_reasons": {"reconcile_now": 1}, "plan_start": "started"}
PENDING = NEW | {"plan_start": "pending"}


def _platform(*after_post: list[dict]) -> tuple[PlatformApi, list[str]]:
    """Answer the list with OLD before the post, then each of ``after_post`` in turn, the last one from then on."""
    seen: list[str] = []
    state = {"posted": False, "reads": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            state["posted"] = True
            return httpx.Response(202, json={})
        if not state["posted"]:
            return httpx.Response(200, json=[OLD])
        listed = after_post[min(state["reads"], len(after_post) - 1)]
        state["reads"] += 1
        return httpx.Response(200, json=[OLD, *listed])

    return PlatformApi(httpx.Client(transport=httpx.MockTransport(handle), base_url="http://api")), seen


def test_the_new_reconcile_now_record_answers():
    """A record from before the post, or one another trigger made, never answers."""
    platform, seen = _platform([SCHEDULED, NEW])
    assert reconcile_now(platform, UUID) == NEW
    assert seen[:2] == [f"GET /v1/tables/{UUID}/reconciliations", f"POST /v1/tables/{UUID}/reconcile"]


def test_the_record_answers_once_its_plan_start_leaves_pending():
    """A record whose runs are still being started is read again until its plan start is known."""
    platform, _ = _platform([PENDING], [PENDING], [NEW])
    assert reconcile_now(platform, UUID, interval=0) == NEW


def test_a_record_left_pending_times_out_saying_so():
    """A plan start that stays pending ends the wait at its bound, naming the record still pending."""
    platform, _ = _platform([PENDING])
    with pytest.raises(TimeoutError, match="rc-new.*plan start still pending"):
        reconcile_now(platform, UUID, timeout=0.2, interval=0.05)


def test_no_new_record_times_out_naming_the_table():
    """Without the record the wait ends at its bound and says which table it waited for."""
    platform, _ = _platform([SCHEDULED])
    with pytest.raises(TimeoutError, match=f"reconcile-now record of {UUID}"):
        reconcile_now(platform, UUID, timeout=0.2, interval=0.05)
