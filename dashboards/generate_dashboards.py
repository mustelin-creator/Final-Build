"""Render dashboard PNGs from a scenario report.

These stand in for the Grafana/observability dashboards described in the PRD.
We draw two panels that a reviewer (or on-call engineer) would actually use:

* submission-latency percentiles, baseline vs improved, with the SLO lines;
* queue depth over time, baseline vs improved.

matplotlib is only needed here; the core simulation and tests are stdlib-only.
"""

from __future__ import annotations

import os
from typing import List, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

SLO_P95_S = 1.0
SLO_P99_S = 2.0


def _latency_panel(baseline: dict, improved: dict, path: str) -> None:
    labels = ["p50", "p95", "p99", "max"]
    b = baseline["latency"]
    i = improved["latency"]
    bvals = [b["p50_s"], b["p95_s"], b["p99_s"], b["max_s"]]
    ivals = [i["p50_s"], i["p95_s"], i["p99_s"], i["max_s"]]

    x = range(len(labels))
    width = 0.38
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.bar([xi - width / 2 for xi in x], bvals, width, label="baseline", color="#d9534f")
    ax.bar([xi + width / 2 for xi in x], ivals, width, label="improved", color="#5cb85c")
    ax.axhline(SLO_P95_S, ls="--", color="#f0ad4e", lw=1, label=f"p95 SLO ({SLO_P95_S:.0f}s)")
    ax.axhline(SLO_P99_S, ls=":", color="#999999", lw=1, label=f"p99 SLO ({SLO_P99_S:.0f}s)")
    ax.set_ylabel("submission latency (s)")
    ax.set_title("Route-override submission latency — shift change")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels)
    for xi, v in zip(x, bvals):
        ax.text(xi - width / 2, v, f"{v:.2f}", ha="center", va="bottom", fontsize=8)
    for xi, v in zip(x, ivals):
        ax.text(xi + width / 2, v, f"{v:.2f}", ha="center", va="bottom", fontsize=8)
    ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def _downsample(series: List[Tuple[float, int]], n: int = 400) -> Tuple[List[float], List[int]]:
    if not series:
        return [], []
    step = max(1, len(series) // n)
    xs = [t for t, _ in series[::step]]
    ys = [d for _, d in series[::step]]
    return xs, ys


def _queue_depth_panel(baseline: dict, improved: dict, path: str) -> None:
    bx, by = _downsample(baseline["queue_depth_series"])
    ix, iy = _downsample(improved["queue_depth_series"])
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.plot(bx, by, label=f"baseline (max {baseline['queue_depth_max']})", color="#d9534f")
    ax.plot(ix, iy, label=f"improved (max {improved['queue_depth_max']})", color="#5cb85c")
    ax.set_xlabel("time since start (s)")
    ax.set_ylabel("in-flight submissions (queue depth)")
    ax.set_title("Command-queue depth during shift change")
    ax.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def render_all(baseline: dict, improved: dict, out_dir: str) -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    p1 = os.path.join(out_dir, "latency_percentiles.png")
    p2 = os.path.join(out_dir, "queue_depth.png")
    _latency_panel(baseline, improved, p1)
    _queue_depth_panel(baseline, improved, p2)
    return [p1, p2]
