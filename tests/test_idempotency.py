"""Unit tests for the idempotency / dedupe layer.

These verify the core safety property from the PRD: repeated submissions
(retries, double-clicks) collapse onto the first accepted submission and never
create a second route command.
"""

from sim.idempotency import IdempotencyStore, SubmissionState


def test_first_submission_is_new():
    store = IdempotencyStore()
    result = store.register("key-1", now_s=0.0)
    assert result.is_new is True
    assert store.has("key-1")
    assert result.record.state == SubmissionState.IN_FLIGHT


def test_duplicate_submission_collapses():
    store = IdempotencyStore()
    store.register("key-1", now_s=0.0)
    dup = store.register("key-1", now_s=0.2)
    assert dup.is_new is False
    assert store.collapsed_count == 1
    # The collapsed submission points at the original record.
    assert dup.record.first_seen_s == 0.0


def test_many_retries_collapse_to_single_record():
    store = IdempotencyStore()
    store.register("key-1", now_s=0.0)
    for i in range(5):
        res = store.register("key-1", now_s=float(i))
        assert res.is_new is False
    assert store.collapsed_count == 5


def test_distinct_keys_do_not_collapse():
    store = IdempotencyStore()
    assert store.register("key-1", now_s=0.0).is_new is True
    assert store.register("key-2", now_s=0.0).is_new is True
    assert store.collapsed_count == 0


def test_mark_completed_sets_command_id():
    store = IdempotencyStore()
    store.register("key-1", now_s=0.0)
    store.mark_completed("key-1", "cmd-abc")
    # A later duplicate still collapses onto the completed record.
    dup = store.register("key-1", now_s=1.0)
    assert dup.record.state == SubmissionState.COMPLETED
    assert dup.record.command_id == "cmd-abc"
