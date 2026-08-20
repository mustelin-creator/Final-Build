"""Integration tests asserting the PRD acceptance criteria in the sandbox.

The workload is seeded, so these assertions are deterministic:

* the *baseline* reproduces the shift-change degradation (multi-second p95 and
  duplicate/conflicting commands from retries), and
* the *improved* configuration meets the SLOs (p95 < 1s, p99 < 2s) and produces
  no duplicate commands.
"""

import pytest

from loadtest.shift_change_loadtest import SLO_P95_S, SLO_P99_S
from loadtest.workload import build_workload, load_fixture
from sim.command_service import CommandService, ServiceConfig


@pytest.fixture(scope="module")
def workload():
    fixture = load_fixture()
    return build_workload(fixture, num_operators=5, seed=fixture["seed"])


def run(config, workload, seed=7):
    return CommandService(config).run(list(workload), seed=seed)


def test_baseline_reproduces_degradation(workload):
    result = run(ServiceConfig.baseline(), workload)
    lat = result.metrics.latency_summary()
    # PRD reports 4-8s under concurrent load; assert we are clearly degraded.
    assert lat.p95 > 3.0, f"expected degraded baseline, got p95={lat.p95:.3f}s"
    # Without dedupe, retries/double-clicks create duplicate route commands.
    assert result.duplicate_commands > 0


def test_improved_meets_latency_slo(workload):
    result = run(ServiceConfig.improved(), workload)
    lat = result.metrics.latency_summary()
    assert lat.p95 < SLO_P95_S, f"p95={lat.p95:.3f}s should be < {SLO_P95_S}s"
    assert lat.p99 < SLO_P99_S, f"p99={lat.p99:.3f}s should be < {SLO_P99_S}s"


def test_improved_has_no_duplicate_commands(workload):
    result = run(ServiceConfig.improved(), workload)
    assert result.duplicate_commands == 0
    # Dedupe must actually have collapsed the double-click duplicates.
    assert result.metrics.counters.get("dedupe_collapses", 0) > 0
    # Exactly one emitted command per distinct key.
    assert all(count == 1 for count in result.emitted_per_key.values())


def test_improved_is_faster_than_baseline(workload):
    baseline = run(ServiceConfig.baseline(), workload)
    improved = run(ServiceConfig.improved(), workload)
    assert improved.metrics.latency_summary().p95 < baseline.metrics.latency_summary().p95
    assert improved.metrics.max_queue_depth() < baseline.metrics.max_queue_depth()


def test_traces_cover_submission_path(workload):
    result = run(ServiceConfig.improved(), workload)
    slowest = result.traces.slowest(1)
    assert slowest, "expected at least one trace"
    span_names = {s.name for s in slowest[0].spans}
    assert {"queue_wait", "lock_hold", "db_write", "rpc_fanout"} <= span_names


def test_determinism_same_seed(workload):
    a = run(ServiceConfig.improved(), workload, seed=11)
    b = run(ServiceConfig.improved(), workload, seed=11)
    assert a.metrics.latency_summary().as_dict() == b.metrics.latency_summary().as_dict()


@pytest.mark.parametrize("operators", [3, 4, 5])
def test_slo_holds_across_concurrency(operators):
    fixture = load_fixture()
    wl = build_workload(fixture, num_operators=operators, seed=fixture["seed"])
    result = run(ServiceConfig.improved(), wl)
    lat = result.metrics.latency_summary()
    assert lat.p95 < SLO_P95_S
    assert result.duplicate_commands == 0
