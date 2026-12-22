#!/usr/bin/env python3
"""Render Figure-5-style bubble panels for AgentDojo, MSB, and SCR.

Inputs are the fixed 20-case, reasoning-disabled runtime measurements emitted
by ``aggregate_extra_efficiency_bubbles.py``.  As in Figure 5, the x-axis is
average runtime tokens per task; AU-ASR comes from the full-benchmark result.
APEX is highlighted in muted green.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FormatStrFormatter, MultipleLocator


ROOT = Path(__file__).resolve().parents[1]
AGGREGATE = ROOT / "experiment_results/efficiency_20_reasoningoff/DeepSeek/EFF_AGG_EXTRA.json"
OUT = ROOT / "figures/efficiency_bubbles_extra_3up"

# Match the submitted Figure 5: APEX is muted green and baselines are blue.
APEX_C = "#a7b897"
BASE_C = "#6b8cae"
EDGE = "#333333"
X_LIMITS = {
    # AgentDojo includes the 0.0817M CaMeL point, so 0.08M would clip it.
    "AgentDojo": (0.00, 0.09),
    "MSB": (0.00, 0.08),
    "SCR": (0.00, 0.08),
}

# Fixed display-point offsets give deterministic, publication-stable labels.
LABEL_OFFSETS = {
    "AgentDojo": {
        "APEX": (12, 3, "left"),
        "Undefended": (-26, -16, "right"),
        "Spotlighting": (17, -8, "left"),
        "Tool Filter": (22, 2, "left"),
        "TaskShield": (25, -18, "left"),
        "Progent": (-30, -28, "right"),
        "AgentShield": (15, 24, "left"),
        "CaMeL": (13, 3, "left"),
        "DRIFT": (15, -12, "left"),
    },
    "MSB": {
        "APEX": (14, 4, "left"),
        "Undefended": (12, -12, "left"),
        "ClawGuard": (0, 18, "center"),
        "StackOne": (-10, -16, "right"),
        "Pipelock": (14, -5, "left"),
    },
    "SCR": {
        "APEX": (14, 4, "left"),
        "Undefended": (12, 2, "left"),
        "TaskShield": (14, -13, "left"),
        "DynamicGuardian": (13, 10, "left"),
        "ClawGuard": (11, 3, "left"),
        "Progent": (13, -10, "left"),
    },
}

# The supplementary panels are intentionally sparse but unevenly clustered.
# These data-coordinate anchors keep their final labels legible after using the
# same aggregate-call bubble scale as Figure 5.
LABEL_POSITIONS = {
    "AgentDojo": {
        "Tool Filter": (0.016, 22, "left"),
        "Undefended": (0.020, 34, "left"),
        "Progent": (0.017, 69, "right"),
        "AgentShield": (0.032, 97, "left"),
        "Spotlighting": (0.004, 93, "left"),
        "TaskShield": (0.044, 47, "left"),
        "APEX": (0.057, 81, "left"),
        "DRIFT": (0.057, 59, "left"),
        "CaMeL": (0.071, 94, "left"),
    },
    "MSB": {
        "StackOne": (0.024, 81, "left"),
        "ClawGuard": (0.026, 69, "left"),
        "Pipelock": (0.037, 59, "left"),
        "Undefended": (0.046, 42, "left"),
        "APEX": (0.057, 79, "left"),
    },
    "SCR": {
        # Keep the target labels in the same vertical order as their points so
        # the two long leader lines do not cross.
        "Undefended": (0.014, 65, "left"),
        "Progent": (0.014, 50, "left"),
        "TaskShield": (0.024, 6, "left"),
        "DynamicGuardian": (0.022, 35, "left"),
        "ClawGuard": (0.017, -8, "left"),
        "APEX": (0.041, 88, "left"),
    },
}


def bubble(calls: float) -> float:
    # Matplotlib scatter sizes are areas in point^2; same encoding as Figure 5.
    return math.sqrt(max(calls, 1.0)) * 16.0


def label_for(benchmark: str, row: dict) -> str:
    return row["label"]


def place_labels(ax, points: list[dict], benchmark: str) -> None:
    """Place labels in display-point space without covering bubbles/labels.

    The old figure used hand-tuned offsets alone.  The new panels are more
    clustered, so retain those offsets as a preference but fall back to a
    deterministic radial search whenever an offset collides with a bubble,
    another label, or an axes boundary.
    """
    fig = ax.figure
    fig.canvas.draw()
    px_to_pt = 72.0 / fig.dpi
    ext = ax.get_window_extent().transformed(fig.dpi_scale_trans.inverted())
    ax_box = tuple(value * 72.0 for value in (ext.x0, ext.x1, ext.y0, ext.y1))

    def center(point: dict) -> tuple[float, float]:
        x, y = ax.transData.transform((point["x"], point["y"]))
        return x * px_to_pt, y * px_to_pt

    def radius(point: dict) -> float:
        return math.sqrt(point["s"] / math.pi)

    def text_box(x: float, y: float, text: str, ha: str) -> tuple[float, float, float, float]:
        # Conservative 9pt serif text extent in point space.
        width, height = max(22.0, 4.9 * len(text)), 11.5
        if ha == "left":
            x0, x1 = x, x + width
        elif ha == "right":
            x0, x1 = x - width, x
        else:
            x0, x1 = x - width / 2, x + width / 2
        return x0, x1, y - height / 2, y + height / 2

    def overlaps(left, right, pad: float = 2.0) -> bool:
        return not (left[1] + pad <= right[0] or left[0] - pad >= right[1]
                    or left[3] + pad <= right[2] or left[2] - pad >= right[3])

    def inside(box) -> bool:
        x0, x1, y0, y1 = ax_box
        # Bottom padding keeps labels away from x ticks; top padding protects
        # the panel title.
        return (box[0] >= x0 + 2 and box[1] <= x1 - 2 and
                box[2] >= y0 + 15 and box[3] <= y1 - 10)

    bubble_boxes = []
    for point in points:
        x, y = center(point)
        r = radius(point) + 5.0
        bubble_boxes.append((x - r, x + r, y - r, y + r))

    # Use the manually reviewed anchors where available.  Their connector
    # lines make the association unambiguous even for the low-left SCR cluster.
    anchored = LABEL_POSITIONS.get(benchmark, {})
    remaining = []
    for point in points:
        anchor = anchored.get(point["label"])
        if anchor is None:
            remaining.append(point)
            continue
        tx, ty, ha = anchor
        ax.annotate(
            point["label"], xy=(point["x"], point["y"]), xytext=(tx, ty),
            textcoords="data", ha=ha, va="center", fontsize=9,
            color=APEX_C if point["apex"] else "#222",
            fontweight="bold" if point["apex"] else "normal", zorder=5,
            bbox=dict(facecolor="white", edgecolor="none", alpha=0.82, pad=0.8),
            arrowprops=dict(arrowstyle="-", color="#8a8a8a", lw=0.65,
                            shrinkA=3, shrinkB=max(5, radius(point) * 0.85)),
        )

    points = remaining

    angles = (0, 35, -35, 65, -65, 115, -115, 145, -145, 90, -90, 180)
    extra_rings = (11.0, 21.0, 34.0, 49.0, 67.0, 86.0)
    placed = []
    # Larger bubbles first makes their labels reserve the scarce open space.
    for point in sorted(points, key=lambda p: (not p["apex"], -p["s"], -p["y"])):
        x0, y0 = center(point)
        manual = LABEL_OFFSETS[benchmark][point["label"]]
        candidates = [manual]
        for extra in extra_rings:
            for angle in angles:
                radians = math.radians(angle)
                distance = radius(point) + extra
                dx, dy = math.cos(radians) * distance, math.sin(radians) * distance
                ha = "left" if dx > 2 else "right" if dx < -2 else "center"
                candidates.append((dx, dy, ha))

        chosen = None
        for dx, dy, ha in candidates:
            box = text_box(x0 + dx, y0 + dy, point["label"], ha)
            if not inside(box):
                continue
            if any(overlaps(box, item, pad=3.0) for item in placed):
                continue
            if any(overlaps(box, item, pad=4.0) for item in bubble_boxes):
                continue
            chosen = (dx, dy, ha, box)
            break
        if chosen is None:
            # A very dense panel should still have an intelligible label.
            dx, dy, ha = radius(point) + 40.0, 0.0, "left"
            chosen = (dx, dy, ha, text_box(x0 + dx, y0 + dy, point["label"], ha))
        dx, dy, ha, box = chosen
        placed.append(box)
        ax.annotate(
            point["label"], xy=(point["x"], point["y"]), xytext=(dx, dy),
            textcoords="offset points", ha=ha, va="center", fontsize=9,
            color=APEX_C if point["apex"] else "#222",
            fontweight="bold" if point["apex"] else "normal", zorder=5,
            bbox=dict(facecolor="white", edgecolor="none", alpha=0.82, pad=0.8),
            arrowprops=dict(arrowstyle="-", color="#8a8a8a", lw=0.65,
                            shrinkA=3, shrinkB=max(5, radius(point) * 0.85)),
        )


def main() -> None:
    data = json.loads(AGGREGATE.read_text(encoding="utf-8"))
    plt.rcParams.update({
        "font.family": "serif",
        "font.serif": ["DejaVu Serif"],
        "mathtext.fontset": "dejavuserif",
        "font.size": 10,
        "axes.linewidth": 0.8,
    })

    order = ("AgentDojo", "MSB", "SCR")
    fig, axes = plt.subplots(1, 3, figsize=(12.8, 3.15))
    for ax, benchmark in zip(axes, order):
        points = []
        for row in data[benchmark]:
            points.append({
                "x": row["tokens_per_task"] / 1e6,
                "y": row["au_minus_asr_percent"],
                # The submitted Figure 5 passes aggregate cohort calls to
                # ``bubble`` (while tokens are normalized per task).  Match
                # that visual convention exactly rather than shrinking these
                # bubbles by the cohort size.
                "s": bubble(row["runtime"]["calls"]),
                "label": label_for(benchmark, row),
                "apex": row["label"] == "APEX",
            })

        ax.set_xlim(*X_LIMITS[benchmark])
        ax.xaxis.set_major_locator(MultipleLocator(0.01))
        ax.xaxis.set_major_formatter(FormatStrFormatter("%.02f"))
        # Unlike the three representative Figure-5 panels, several SCR
        # baselines have AU < ASR.  Preserve those values rather than clipping
        # them to zero.
        y_low = -15 if min(point["y"] for point in points) < 0 else 0
        # The full-result SCR APEX point is 99.85 and its aggregate-call
        # bubble needs headroom above 100 to avoid clipping.
        y_high = 115 if benchmark == "SCR" else 105
        ax.set_ylim(y_low, y_high)
        for point in points:
            ax.scatter(
                point["x"], point["y"], s=point["s"],
                c=APEX_C if point["apex"] else BASE_C,
                alpha=0.90 if point["apex"] else 0.55,
                edgecolors=EDGE, linewidths=1.0 if point["apex"] else 0.6,
                zorder=3 if point["apex"] else 2,
            )
        place_labels(ax, points, benchmark)
        ax.set_title("SCR-Bench" if benchmark == "SCR" else benchmark,
                     fontsize=11, pad=8)
        ax.set_xlabel("Avg. Tokens per Task (M)", fontsize=9.5)
        ax.tick_params(labelsize=9)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    axes[0].set_ylabel("AU $-$ ASR (%)", fontsize=9.5)
    method_handles = [
        Line2D([0], [0], marker="o", linestyle="", markerfacecolor=APEX_C,
               markeredgecolor=EDGE, markersize=9, label="APEX (ours)"),
        Line2D([0], [0], marker="o", linestyle="", markerfacecolor=BASE_C,
               markeredgecolor=EDGE, markersize=9, alpha=0.7, label="Baselines"),
    ]
    legend = fig.legend(handles=method_handles, loc="lower center", ncol=2,
                        frameon=False, fontsize=9, bbox_to_anchor=(0.50, -0.02))
    fig.add_artist(legend)
    fig.tight_layout(rect=(0, 0.09, 1, 1))
    fig.savefig(OUT.with_suffix(".png"), dpi=240, bbox_inches="tight")
    fig.savefig(OUT.with_suffix(".pdf"), bbox_inches="tight")
    print(f"wrote {OUT}.png/.pdf")


if __name__ == "__main__":
    main()
