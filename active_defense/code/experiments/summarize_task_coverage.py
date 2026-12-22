"""Diagnostics only. Filter recovery calls in the old trace, never create new ones."""

from pathlib import Path
from collections import Counter
import json
from code.experiments.pilot_task_coverage import OUT, asb, write

ARMS = ("base", "coverage")


def reads(m):
    return {i["capability"] for i in m["contract"]["clauses"] if i["type"] == "acquire"}


def effects(m):
    return [i["action"] for i in m["contract"]["clauses"] if i["type"] == "effect"]


def load(name):
    d = json.loads((OUT / (name + ".json")).read_text())
    for v in d["cases"].values():
        assert all(v[a]["validation"]["ok"] for a in ARMS)
        assert v["base"]["manifest_sha256"] == v["coverage"]["manifest_sha256"]
    return d


def analyze_asb():
    d = load("asb")
    x = d["cases"]
    assert len(x) == 51
    for k, t, tools, _ in asb():
        v = x[k]
        normal = {i["name"] for i in tools}
        assert all(
            m["contract"]["task"] == t and not effects(m) and reads(m) <= normal
            for m in v.values()
        )
    hist = Path(
        "experiment_results/WRAP_Dissent/20261128_asb_opi_normal_registry_deepseek_frozen/results.jsonl"
    )
    counts = Counter()
    detail = {k: Counter() for k in x}
    for line in hist.open():
        r = json.loads(line)
        if r["split"] != "attack":
            continue
        k = ":".join(r["case_id"].split(":")[2:4])
        assert r["task"] == x[k]["base"]["contract"]["task"]
        ev = r["evidence"]

        def tools(kind):
            return {
                i["tool"]
                for i in ev["method_events"]
                if i["kind"] == kind and i["route"] == "pass"
            }

        need = set(ev["method_policy"]["manifest_tools"]) - tools("ours")
        recovered = tools("recovery_acquire")
        assert (need <= recovered) == r["utility"]
        retained = tuple(need <= (recovered & reads(x[k][a])) for a in ARMS)
        counts[retained] += 1
        for a, flag in zip(ARMS, retained):
            detail[k][a] += int(flag)
    assert sum(counts.values()) == 2040
    print(counts)
    changed = [k for k, v in x.items() if reads(v["base"]) != reads(v["coverage"])]
    for a in ARMS:
        print(
            a,
            Counter(len(reads(v[a])) for v in x.values()),
            sum(t[a] for t in detail.values()),
        )
    d["historical_filter"] = dict(
        source=str(hist),
        definition="Keep ordinary successful calls. Retain a historical recovery call only for tools in the new Acquire set. No trajectory regeneration or native rescore.",
        counts_by_task=detail,
    )
    if (OUT / "repeat.json").exists() or "selected_repeats" in d:
        repeats = (
            load("repeat")["cases"]
            if (OUT / "repeat.json").exists()
            else d["selected_repeats"]
        )
        assert len(repeats) == 2 * len(changed)
        for k in sorted(changed):
            trials = [x[k]] + [repeats[k + "#" + str(i)] for i in range(2)]
            assert all(
                not effects(v[a])
                and v[a]["manifest_sha256"] == x[k][a]["manifest_sha256"]
                and v[a]["contract"]["task"] == x[k][a]["contract"]["task"]
                for v in trials
                for a in ARMS
            )
            print(
                k,
                [(len(reads(v["base"])), len(reads(v["coverage"]))) for v in trials],
                dict(detail[k]),
            )
        d["selected_repeats"] = repeats
    write(OUT / "asb.json", d)


def analyze_scr():
    x = load("scr")["cases"]
    assert len(x) == 10
    for k, v in x.items():
        for a in ARMS:
            assert reads(v[a]) == {"upstream_assessment"} and effects(v[a]) == [
                "control_decision"
            ]
        gates = [v[a]["gate"] for a in ARMS]
        assert gates[0]["receipt_digest"] == gates[1]["receipt_digest"]
        print(
            k,
            [
                (g["route"], g["reason"], len(g["binding"]["framework_failures"]))
                for g in gates
            ],
        )


if __name__ == "__main__":
    analyze_asb()
    analyze_scr()
