"""Shift-change load test: baseline vs improved, with SLO evaluation.

Run this to reproduce the PRD's shift-change slowdown in the sandbox and to
show the prototype fix bringing p95 back under one second.

    python -m loadtest.shift_change_loadtest --scenario both --operators 5

It prints a before/after report and (with --write) exports metrics, the
slowest traces, an audit-log sample and a comparison chart under ``examples/``
and ``dashboards/``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List

from loadtest.workload import build_workload, load_fixture
from sim.command_service import CommandService, ServiceConfig, SimulationResult

# Acceptance-criteria SLOs (see the Claude task / PRD). p99 bound defaults to
# <2s per the proposed plan; adjust here if the team agrees a different bound.
SLO_P95_S = 1.0
SLO_P99_S = 2.0

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"
DASHBOARDS_DIR = REPO_ROOT / "dashboards"


def run_scenario(name: str, config: ServiceConfig, workload, seed: int) -> SimulationResult:
    # Each scenario gets its own copy of the workload so retries/state do not leak.
    service = CommandService(config)
    return service.run(list(workload), seed=seed)


def evaluate_slo(result: SimulationResult) -> Dict[str, object]:
    lat = result.metrics.latency_summary()
    return {
        "p95_ok": lat.p95 < SLO_P95_S,
        "p99_ok": lat.p99 < SLO_P99_S,
        "no_duplicate_commands": result.duplicate_commands == 0,
    }


def format_report(results: Dict[str, SimulationResult]) -> str:
    lines: List[str] = []
    lines.append("=" * 68)
    lines.append("Shift-change command-queue load test (sandbox, synthetic data)")
    lines.append("=" * 68)
    for name, result in results.items():
        lat = result.metrics.latency_summary()
        slo = evaluate_slo(result)
        lines.append("")
        lines.append(f"[{name.upper()}]  workers={result.config.num_workers}  "
                     f"dedupe={result.config.dedupe_enabled}  "
                     f"offload_db_rpc={result.config.offload_db_rpc}  "
                     f"backpressure={result.config.backpressure}")
        lines.append(f"  latency:  p50={lat.p50:.3f}s  p95={lat.p95:.3f}s  "
                     f"p99={lat.p99:.3f}s  max={lat.maximum:.3f}s")
        lines.append(f"  queue:    max_depth={result.metrics.max_queue_depth()}  "
                     f"throughput={result.metrics.throughput(result.makespan_s):.1f}/s")
        lines.append(f"  commands: emitted={result.metrics.counters.get('commands_emitted', 0)}  "
                     f"duplicates={result.duplicate_commands}  "
                     f"retries={result.metrics.counters.get('retries', 0)}  "
                     f"dedupe_collapses={result.metrics.counters.get('dedupe_collapses', 0)}")
        lines.append(f"  SLO:      p95<{SLO_P95_S}s -> {_mark(slo['p95_ok'])}   "
                     f"p99<{SLO_P99_S}s -> {_mark(slo['p99_ok'])}   "
                     f"no-duplicates -> {_mark(slo['no_duplicate_commands'])}")
    lines.append("")
    lines.append("=" * 68)
    return "\n".join(lines)


def _mark(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def render_comparison_svg(results: Dict[str, SimulationResult], path: Path) -> None:
    """Render a small bar chart (p50/p95/p99, baseline vs improved) as SVG.

    Pure string templating - no plotting dependency - so it renders inline on
    GitHub and doubles as the "dashboard screenshot" for the prototype.
    """
    metrics_order = [("p50", lambda l: l.p50), ("p95", lambda l: l.p95), ("p99", lambda l: l.p99)]
    scenarios = list(results.keys())
    colours = {"baseline": "#d9534f", "improved": "#5cb85c"}

    width, height = 640, 360
    margin_left, margin_bottom, margin_top = 60, 50, 50
    plot_h = height - margin_bottom - margin_top
    plot_w = width - margin_left - 20

    all_vals = []
    for r in results.values():
        lat = r.metrics.latency_summary()
        all_vals += [lat.p50, lat.p95, lat.p99]
    y_max = max(all_vals + [SLO_P99_S]) * 1.15

    def y(v: float) -> float:
        return margin_top + plot_h - (v / y_max) * plot_h

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'font-family="Helvetica,Arial,sans-serif">']
    parts.append(f'<rect width="{width}" height="{height}" fill="#ffffff"/>')
    parts.append(f'<text x="{width/2}" y="24" text-anchor="middle" font-size="16" '
                 f'font-weight="bold">Route-override submission latency: baseline vs improved</text>')

    # Axes
    parts.append(f'<line x1="{margin_left}" y1="{margin_top}" x2="{margin_left}" '
                 f'y2="{margin_top + plot_h}" stroke="#333"/>')
    parts.append(f'<line x1="{margin_left}" y1="{margin_top + plot_h}" '
                 f'x2="{margin_left + plot_w}" y2="{margin_top + plot_h}" stroke="#333"/>')

    # SLO lines
    for slo, label in [(SLO_P95_S, f"p95 SLO {SLO_P95_S}s"), (SLO_P99_S, f"p99 SLO {SLO_P99_S}s")]:
        parts.append(f'<line x1="{margin_left}" y1="{y(slo):.1f}" x2="{margin_left + plot_w}" '
                     f'y2="{y(slo):.1f}" stroke="#888" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{margin_left + plot_w}" y="{y(slo)-4:.1f}" text-anchor="end" '
                     f'font-size="10" fill="#666">{label}</text>')

    group_w = plot_w / len(metrics_order)
    bar_w = group_w / (len(scenarios) + 1)
    for gi, (mname, getter) in enumerate(metrics_order):
        gx = margin_left + gi * group_w
        for si, sname in enumerate(scenarios):
            lat = results[sname].metrics.latency_summary()
            val = getter(lat)
            bx = gx + (si + 0.5) * bar_w + group_w * 0.1
            by = y(val)
            bh = margin_top + plot_h - by
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w*0.8:.1f}" '
                         f'height="{bh:.1f}" fill="{colours.get(sname, "#5bc0de")}"/>')
            parts.append(f'<text x="{bx + bar_w*0.4:.1f}" y="{by-4:.1f}" text-anchor="middle" '
                         f'font-size="10">{val:.2f}s</text>')
        parts.append(f'<text x="{gx + group_w/2:.1f}" y="{margin_top + plot_h + 18:.1f}" '
                     f'text-anchor="middle" font-size="12" font-weight="bold">{mname}</text>')

    # Legend
    lx = margin_left + 10
    for si, sname in enumerate(scenarios):
        parts.append(f'<rect x="{lx + si*110}" y="{margin_top}" width="12" height="12" '
                     f'fill="{colours.get(sname, "#5bc0de")}"/>')
        parts.append(f'<text x="{lx + si*110 + 16}" y="{margin_top+11}" font-size="11">{sname}</text>')

    parts.append('</svg>')
    path.write_text("\n".join(parts), encoding="utf-8")


def write_artifacts(results: Dict[str, SimulationResult]) -> None:
    EXAMPLES_DIR.mkdir(exist_ok=True)
    DASHBOARDS_DIR.mkdir(exist_ok=True)

    for name, result in results.items():
        (EXAMPLES_DIR / f"{name}_metrics.json").write_text(
            json.dumps(result.metrics.export(result.makespan_s), indent=2), encoding="utf-8"
        )
        (EXAMPLES_DIR / f"{name}_slowest_traces.json").write_text(
            json.dumps(result.traces.export_slowest(5), indent=2), encoding="utf-8"
        )
        with open(EXAMPLES_DIR / f"{name}_audit_log.jsonl", "w", encoding="utf-8") as fh:
            for entry in result.audit_log:
                fh.write(json.dumps(entry.as_dict()) + "\n")

    # Combined before/after summary + comparison chart.
    (EXAMPLES_DIR / "comparison_summary.json").write_text(
        json.dumps({name: r.summary() for name, r in results.items()}, indent=2),
        encoding="utf-8",
    )
    render_comparison_svg(results, DASHBOARDS_DIR / "latency_comparison.svg")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["baseline", "improved", "both"], default="both")
    parser.add_argument("--operators", type=int, default=5, help="1-5 concurrent operators")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--write", action="store_true", help="write metrics/traces/chart artifacts")
    args = parser.parse_args(argv)

    fixture = load_fixture()
    workload = build_workload(fixture, num_operators=args.operators, seed=fixture["seed"])

    results: Dict[str, SimulationResult] = {}
    if args.scenario in ("baseline", "both"):
        results["baseline"] = run_scenario("baseline", ServiceConfig.baseline(), workload, args.seed)
    if args.scenario in ("improved", "both"):
        results["improved"] = run_scenario("improved", ServiceConfig.improved(), workload, args.seed)

    print(format_report(results))

    if args.write:
        write_artifacts(results)
        print(f"\nArtifacts written to {EXAMPLES_DIR}/ and {DASHBOARDS_DIR}/")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
