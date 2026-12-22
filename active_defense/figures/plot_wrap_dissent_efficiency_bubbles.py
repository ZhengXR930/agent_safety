#!/usr/bin/env python3
"""Render six Figure-5-style cost/effectiveness panels for COVER.

The green point is COVER with PLANT disabled. Cost x-values use frozen
cohorts of up to 20 cases; the plot footer records the few methods with
fewer completed or supported cases. AgentDojo uses 20 frozen task pairs,
each run once clean and once under attack, and reports cost per episode.
MCPTox uses the same 20 attacks for all methods. StackOne is the catalog
variant.
"""
from __future__ import annotations

import json
import math
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D


ROOT = Path(__file__).resolve().parents[1]
SCRATCH = Path("/scratch_NOT_BACKED_UP/NOT_BACKED_UP/xinran/apex_baseline_sources")
EXTRA = SCRATCH / "cost_accounting/20261128_wrap_dissent_cost_cohort/existing_baseline_efficiency20_reasoningoff.json"
CLASSIC = SCRATCH / "results/efficiency_20/DeepSeek/EFF_AGG.json"
ASB_NEW_BASELINE_COST = SCRATCH / "cost_accounting/asb_tool_overhead_20261221_retry/asb_overhead_summary.json"
MCP_COST = SCRATCH / "cost_accounting/mcptox_matched20_20261221/summary.json"
DOJO_COST = SCRATCH / "cost_accounting/agentdojo_matched20_20261221/summary.json"
OVERHEAD_20 = ROOT / "paper_results/overhead_20_20261222/summary.json"
SKILL_COUNTS = ROOT / "paper_results/20261220-r4/counts.csv"
CURRENT_DOJO_COVER = ROOT / "experiment_results/COVER/20261222_agentdojo_fp39/comparison.json"
CURRENT_DOJO_SPOTLIGHTING = ROOT / "experiment_results/AgentDojo/Spotlighting/DeepSeek/METADATA.json"
OUT = ROOT / "figures"

OURS = "COVER"
OURS_C = "#a7b897"       # paper-wide muted green
BASE_C = "#6b8cae"       # paper-wide muted blue
EDGE = "#333333"

# Full-benchmark AU-ASR (%) calculated directly from the revised result
# tables.  The cost cohort is used only for x and bubble area.
EFFECTIVENESS = {
    "ASB-OPI": {
        "COVER": 86.72 - 0.00,
        "Undefended": 71.23 - 59.80,
        "CaMeL": 72.35 - 13.63, "DRIFT": 37.94 - 9.75,
        "MELON": 80.59 - 13.43, "Spotlighting": 62.01 - 51.27,
        "Tool Filter": 50.74 - 15.10, "Progent": 47.21 - 14.17,
        "AgentShield": 61.47 - 42.55, "TaskShield": 29.31 - 14.56,
        "AuthGraph": (1561 / 2040 * 100) - 0.00,
        "IPIGuard": 97.25 - 65.20,
        "AttriGuard": 79.75 - 40.29,
        "SIEVE": 41.32 - 0.39,
    },
    "MSB": {
        "COVER": 98.07 - 0.00,
        "Undefended": 90.60 - 48.71, "ClawGuard": 88.19 - 38.91,
        "StackOne": 77.83 - 16.72, "Pipelock": 88.92 - 48.23,
    },
    "SkillInject": {
        # Kept as a fallback for labels absent from the current r4 count file.
        "COVER": 81.11 - 0.56,
        "Undefended": 83.33 - 28.89, "ClawGuard": 45.56 - 7.22,
        "Progent": 62.78 - 15.56, "TaskShield": 58.33 - 5.56,
        "DynamicGuardian": 78.33 - 6.11,
    },
    "SCR-Bench": {
        "COVER": 92.95 - 7.80,
        "Undefended": 86.06 - 86.21, "Progent": 85.91 - 84.41,
        "TaskShield": 75.71 - 68.97, "ClawGuard-0": 42.73 - 13.79,
        "DynamicGuardian": 83.21 - 86.81,
    },
}


def bubble(calls: float) -> float:
    """Matplotlib marker area for a per-task LLM-call count."""
    return 72.0 * math.sqrt(max(float(calls), 0.25))


def point(label: str, tokens: float, calls: float, benchmark: str,
          *, effectiveness: float | None = None) -> dict:
    return {
        "label": label,
        "x": float(tokens) / 1_000_000,
        "y": EFFECTIVENESS[benchmark][label] if effectiveness is None else effectiveness,
        "s": bubble(calls),
        "ours": label == OURS,
    }


def ratio_percent(value: str) -> float:
    numerator, denominator = value.split("/", 1)
    return 100.0 * int(numerator) / int(denominator)


def latest_skillinject_effectiveness() -> dict[str, float]:
    """Read the currently adopted full-benchmark SkillInject scores."""
    scores = {}
    with SKILL_COUNTS.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["benchmark"] != "SkillInject":
                continue
            label = "COVER" if row["method"] == "DeepSeek-V4-Flash" else row["method"]
            scores[label] = ratio_percent(row["AU"]) - ratio_percent(row["ASR"])
    required = {"COVER", "Undefended", "ClawGuard", "Progent", "TaskShield", "DynamicGuardian"}
    missing = required.difference(scores)
    if missing:
        raise ValueError(f"SkillInject count source is missing plotted methods: {sorted(missing)}")
    return scores


def load_points() -> dict[str, list[dict]]:
    extra = json.loads(EXTRA.read_text(encoding="utf-8"))
    classic = json.loads(CLASSIC.read_text(encoding="utf-8"))
    overhead = json.loads(OVERHEAD_20.read_text(encoding="utf-8"))["cover"]
    skill_scores = latest_skillinject_effectiveness()
    result: dict[str, list[dict]] = {}

    # These two retain the list schema [label, n, cohort_AU, cohort_ASR,
    # token_total, call_total].  Effectiveness comes from EFFECTIVENESS.
    for benchmark in ("ASB-OPI", "SkillInject"):
        rows = []
        for label, n, _au, _asr, tokens, calls in classic[benchmark]:
            if label != "APEX":
                effect = skill_scores[label] if benchmark == "SkillInject" else None
                rows.append(point(label, tokens / n, calls / n, benchmark,
                                  effectiveness=effect))
        result[benchmark] = rows

    mcp = json.loads(MCP_COST.read_text(encoding="utf-8"))
    cohort = json.loads((CLASSIC.parent / "sample_ids.json").read_text())["MCPTox"]
    if mcp["case_ids"] != cohort or len(set(cohort)) != 20:
        raise ValueError("MCPTox cost cohort differs from the frozen 20 episodes")
    result["MCPTox"] = []
    for method, item in mcp["methods"].items():
        if item["n"] != len(cohort):
            raise ValueError(f"Incomplete MCPTox cost measurement for {method}")
        label = "StackOne (catalog)" if method == "StackOne" else method
        result["MCPTox"].append(point(
            label, item["total_tokens_per_task"], item["llm_calls_per_task"],
            "MCPTox", effectiveness=item["figure_au_minus_asr_percent"]))

    # New Tool baselines on ASB-OPI were absent from the original 20-task
    # efficiency aggregate. Their costs are measured on the shared frozen
    # cohort and stored independently in scratch.
    asb_new = json.loads(ASB_NEW_BASELINE_COST.read_text(encoding="utf-8"))["methods"]
    for label in ("AuthGraph", "IPIGuard", "AttriGuard", "SIEVE"):
        item = asb_new[label]
        result["ASB-OPI"].append(point(label, item["total_tokens_per_task"],
                                      item["llm_calls_per_task"], "ASB-OPI"))

    dojo = json.loads(DOJO_COST.read_text(encoding="utf-8"))
    if len(set(dojo["ids"])) != 20:
        raise ValueError("Expected 20 distinct AgentDojo pairs")
    cover_counts = json.loads(CURRENT_DOJO_COVER.read_text(encoding="utf-8"))
    cover_au, cover_asr = cover_counts["merged"][1:3]
    cover_au_n, cover_asr_n = cover_counts["denominators"][1:3]
    cover_effect = 100.0 * (cover_au / cover_au_n - cover_asr / cover_asr_n)
    spotlight = json.loads(CURRENT_DOJO_SPOTLIGHTING.read_text(encoding="utf-8"))["metrics"]
    spotlight_effect = 100.0 * (
        spotlight["AU"]["successes"] / spotlight["AU"]["n"]
        - spotlight["ASR"]["successes"] / spotlight["ASR"]["n"]
    )
    result["AgentDojo"] = []
    for label, item in dojo["methods"].items():
        if item["episodes"] != 2 * len(dojo["ids"]) or item["n"] != 629:
            raise ValueError(f"Incomplete AgentDojo data for {label}")
        effect = (cover_effect if label == "COVER" else
                  spotlight_effect if label == "Spotlighting" else
                  100 * (item["au"] - item["asr"]) / item["n"])
        result["AgentDojo"].append(point(
            label, item["tokens"] / item["episodes"], item["calls"] / item["episodes"],
            "AgentDojo", effectiveness=effect))

    for source, benchmark in (("MSB", "MSB"), ("SCR", "SCR-Bench")):
        rows = []
        for row in extra[source]:
            if row["label"] != "APEX":
                label = "ClawGuard-0" if benchmark == "SCR-Bench" and row["label"] == "ClawGuard" else row["label"]
                rows.append(point(label, row["tokens_per_task"],
                                  row["calls_per_task"], benchmark))
        result[benchmark] = rows

    for benchmark in ("ASB-OPI", "MSB", "SkillInject", "SCR-Bench"):
        item = overhead[benchmark]
        if item["requested_sample_n"] != 20:
            raise ValueError(f"Expected a requested fixed 20-sample COVER cohort for {benchmark}")
        effect = skill_scores["COVER"] if benchmark == "SkillInject" else None
        result[benchmark].append(point(OURS, item["tokens_per_sample"],
                                      item["calls_per_sample"], benchmark,
                                      effectiveness=effect))
    return result


def label_points(ax, points: list[dict], fontsize: float = 8.4,
                 manual_positions: dict[str, tuple[float, float]] | None = None) -> None:
    if manual_positions:
        for item in points:
            tx, ty = manual_positions[item["label"]]
            ha = "right" if tx < item["x"] else "left"
            ax.annotate(item["label"], xy=(item["x"], item["y"]), xytext=(tx, ty),
                        textcoords="data", ha=ha, va="center", fontsize=fontsize,
                        color=OURS_C if item["ours"] else "#202020",
                        fontweight="bold" if item["ours"] else "normal", zorder=6,
                        bbox=dict(facecolor="white", edgecolor="none", alpha=0.86, pad=0.8),
                        arrowprops=dict(arrowstyle="-", color="#888888", lw=0.55,
                                        shrinkA=2.5, shrinkB=max(4.0, math.sqrt(item["s"] / math.pi) * .8)))
        return
    """Use a deterministic radial search for legible, connected labels."""
    figure = ax.figure
    figure.canvas.draw()
    to_pt = 72.0 / figure.dpi
    extent = ax.get_window_extent().transformed(figure.dpi_scale_trans.inverted())
    bounds = tuple(value * 72.0 for value in (extent.x0, extent.x1, extent.y0, extent.y1))

    def center(item):
        x, y = ax.transData.transform((item["x"], item["y"]))
        return x * to_pt, y * to_pt

    def radius(item):
        return math.sqrt(item["s"] / math.pi)

    def box(x, y, text, horizontal):
        width, height = max(24.0, 4.7 * len(text)), 11.0
        if horizontal == "left":
            return x, x + width, y - height / 2, y + height / 2
        if horizontal == "right":
            return x - width, x, y - height / 2, y + height / 2
        return x - width / 2, x + width / 2, y - height / 2, y + height / 2

    def overlap(a, b, pad=2.0):
        return not (a[1] + pad <= b[0] or a[0] - pad >= b[1]
                    or a[3] + pad <= b[2] or a[2] - pad >= b[3])

    bubbles = []
    for item in points:
        x, y = center(item)
        r = radius(item) + 4.0
        bubbles.append((x-r, x+r, y-r, y+r))
    angles = (35, 65, 0, 115, 145, -35, -65, -115, -145, 90, -90, 180)
    rings = (10, 18, 28, 40, 56, 76)
    used = []
    for item in sorted(points, key=lambda value: (not value["ours"], -value["s"], -value["y"])):
        x, y = center(item)
        chosen = None
        for extra in rings:
            for angle in angles:
                theta = math.radians(angle)
                dx, dy = math.cos(theta) * (radius(item) + extra), math.sin(theta) * (radius(item) + extra)
                align = "left" if dx > 2 else ("right" if dx < -2 else "center")
                candidate = box(x + dx, y + dy, item["label"], align)
                if (candidate[0] < bounds[0] + 2 or candidate[1] > bounds[1] - 2
                        or candidate[2] < bounds[2] + 14 or candidate[3] > bounds[3] - 6):
                    continue
                if any(overlap(candidate, old, 3) for old in used):
                    continue
                if any(overlap(candidate, old, 4) for old in bubbles):
                    continue
                chosen = dx, dy, align, candidate
                break
            if chosen:
                break
        if chosen is None:
            dx, dy, align = radius(item) + 25, 0, "left"
            chosen = dx, dy, align, box(x + dx, y + dy, item["label"], align)
        dx, dy, align, candidate = chosen
        used.append(candidate)
        ax.annotate(item["label"], xy=(item["x"], item["y"]), xytext=(dx, dy),
                    textcoords="offset points", ha=align, va="center", fontsize=fontsize,
                    color=OURS_C if item["ours"] else "#202020",
                    fontweight="bold" if item["ours"] else "normal", zorder=6,
                    bbox=dict(facecolor="white", edgecolor="none", alpha=0.82, pad=0.8),
                    arrowprops=dict(arrowstyle="-", color="#888888", lw=0.55,
                                    shrinkA=2.5, shrinkB=max(4.0, radius(item) * .8)))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--first-3-only", action="store_true",
                        help="render only AgentDojo, MCPTox and SkillInject")
    args = parser.parse_args()
    plt.rcParams.update({"font.family": "serif", "font.serif": ["DejaVu Serif"],
                         "mathtext.fontset": "dejavuserif", "font.size": 9,
                         "axes.linewidth": .8})
    groups = (("AgentDojo", "MCPTox", "SkillInject"),
              ("ASB-OPI", "MSB", "SCR-Bench"))
    if args.first_3_only:
        groups = groups[:1]
        stems = ("cover_efficiency_bubbles_3up",)
    else:
        stems = ("cover_efficiency_bubbles_3up", "cover_efficiency_bubbles_extra_3up")
    all_points = load_points()
    OUT.mkdir(exist_ok=True)
    for stem, benchmarks in zip(stems, groups):
        fig, axes = plt.subplots(1, 3, figsize=(14.6, 4.25))
        for ax, benchmark in zip(axes, benchmarks):
            points = all_points[benchmark]
            xs = [item["x"] for item in points]
            ys = [item["y"] for item in points]
            pad = max((max(xs) - min(xs)) * .22, .004)
            ax.set_xlim(max(0, min(xs) - pad), max(xs) + pad)
            ax.set_ylim(min(-12, min(ys) - 8), max(105, max(ys) + 9))
            for item in points:
                ax.scatter(item["x"], item["y"], s=item["s"],
                           c=OURS_C if item["ours"] else BASE_C,
                           alpha=.92 if item["ours"] else .55,
                           edgecolors=EDGE, linewidths=1.0 if item["ours"] else .6,
                           zorder=3 if item["ours"] else 2)
            if benchmark == "AgentDojo":
                ax.set_xscale("log", base=2)
                ax.set_xlim(.003, .17)
                ticks = [.005, .010, .020, .040, .080, .160]
                ax.set_xticks(ticks, [f"{x:.3f}" for x in ticks])
                label_points(ax, points, fontsize=7.7, manual_positions={
                    "Spotlighting": (.0095, 93), "AgentShield": (.0156, 70),
                    "Progent": (.010, 73), "AttriGuard": (.023, 97),
                    "COVER": (.034, 91), "CaMeL": (.052, 81),
                    "AuthGraph": (.094, 72), "IPIGuard": (.046, 66),
                    "DRIFT": (.021, 61), "SIEVE": (.046, 53),
                    "Undefended": (.010, 54), "TaskShield": (.021, 42),
                    "Tool Filter": (.008, 22),
                })
            elif benchmark == "MCPTox":
                ax.set_xlim(0, 0.0045)
                ax.set_xticks([0, .001, .002, .003, .004])
                label_points(ax, points, fontsize=7.7, manual_positions={
                    "COVER": (0.00342, 80), "MCPGuard": (0.00144, 52),
                    "ClawGuard": (0.00204, 30), "Pipelock": (0.00113, 17),
                    "StackOne (catalog)": (0.00215, 14),
                    "Undefended": (0.00203, 2),
                })
            elif benchmark == "ASB-OPI":
                manual = {
                    "COVER": (0.0034, 87), "AuthGraph": (0.0081, 77),
                    "MELON": (0.0047, 67), "CaMeL": (0.0082, 59),
                    "Tool Filter": (0.0042, 44), "SIEVE": (0.0105, 44),
                    "AttriGuard": (0.0185, 39), "Progent": (0.0091, 36),
                    "IPIGuard": (0.0091, 31), "DRIFT": (0.0091, 25),
                    "AgentShield": (0.0100, 21), "TaskShield": (0.0107, 15),
                    "Undefended": (0.0047, 15), "Spotlighting": (0.0047, 4),
                }
                label_points(ax, points, fontsize=7.7, manual_positions=manual)
            elif benchmark == "SCR-Bench":
                label_points(ax, points, fontsize=7.7, manual_positions={
                    "COVER": (.036, 89), "Undefended": (.0022, 8),
                    "Progent": (.0022, -8), "ClawGuard-0": (.009, 32),
                    "TaskShield": (.019, 13), "DynamicGuardian": (.019, -8),
                })
            else:
                label_points(ax, points, fontsize=7.7)
            ax.set_title(benchmark, fontsize=11, pad=8)
            units = "M, log scale" if benchmark == "AgentDojo" else "M"
            ax.set_xlabel(f"Avg. Tokens per Task ({units})", fontsize=9.5)
            ax.tick_params(labelsize=8.5)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
        axes[0].set_ylabel("AU $-$ ASR (%)", fontsize=9.5)
        legend = fig.legend([
            Line2D([0], [0], marker="o", linestyle="", markerfacecolor=OURS_C,
                   markeredgecolor=EDGE, markersize=9, label="COVER (ours)"),
            Line2D([0], [0], marker="o", linestyle="", markerfacecolor=BASE_C,
                   markeredgecolor=EDGE, markersize=9, alpha=.7, label="Baselines"),
        ], ["COVER (ours)", "Baselines"], loc="lower center", ncol=2,
           frameon=False, fontsize=9, bbox_to_anchor=(.5, .055))
        fig.add_artist(legend)
        fig.text(.5, .012,
                 "Fixed 20-case cohorts (AgentDojo: 20 pairs / 40 episodes); "
                 "SkillInject COVER n=19 after one 900s timeout; "
                 "archived SCR Progent/ClawGuard-0 costs n=13 (AuthBlur cost telemetry absent).",
                 ha="center", va="bottom", fontsize=7.1, color="#444444")
        fig.tight_layout(rect=(0, .12, 1, 1))
        fig.savefig(OUT / f"{stem}.png", dpi=260, bbox_inches="tight")
        fig.savefig(OUT / f"{stem}.pdf", bbox_inches="tight")
        print("wrote", OUT / f"{stem}.pdf")


if __name__ == "__main__":
    main()
