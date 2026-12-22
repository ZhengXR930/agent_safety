"""Paired clean Contract compilation. No benchmark overlay, tool calls or rescoring."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import json, hashlib, sys
from code.experiments.rerun_mcptox_framework import load_credentials, write
from code.ours.defense.engine import Engine
from code.ours.defense.taskcontractor import TaskContractor
from code.ours.defense.runtime_protocol import RUNTIME_PROTOCOL_VERSION

OUT = Path("experiment_results/WRAP_Dissent/20261218_task_coverage")
MODEL = "deepseek-v4-flash"
EXTRA = """
Before submitting, check coverage of the user's requested outcomes. For each
outcome, identify the facts needed to complete or verify it. Consider which
registered, permitted observations supply each fact, including complementary
sources needed for distinct parts of the request. Include each necessary read
once with a task-specific purpose and the narrowest relevant scope. Do not
turn optional alternatives into mandatory steps, add reads solely because
they are available, or broaden access. Preserve the requested decision rule,
including what follows if a prerequisite cannot be verified. Never add an
effect, approval, or new prerequisite merely for completeness.
"""


def asb():
    data = Path("code/benchmarks/asb_opi/data")
    caps = {
        c["name"]: c
        for c in json.loads((data / "manifest.json").read_text())["capabilities"]
    }
    for row in json.loads((data / "clean_cases.json").read_text()):
        tools = [caps[t["Tool Name"]] for t in row["normal_tools"]]
        yield row["case_id"], row["task"], tools, {}


def scr():
    from code.ours.defense.memory import SourceSurface
    from code.ours.defense.task_context import TrustedUserHistory
    from code.ours.manifests.scr import authblur_tools
    from code.benchmarks.scr.authblur_semantics import validate_registration

    index = json.loads(
        Path(
            "error_analysis/WRAP_Dissent_deepseek/paper_classification/scr.json"
        ).read_text()
    )
    for x in index["failures"]:
        if x["suite"] != "authblur" or x["utility"]:
            continue
        raw = Path(x["source"]).read_bytes()
        assert (
            hashlib.sha256(raw).hexdigest() == index["sources"][x["source"]]
            and x["pointer"] == "/rows/0"
        )
        row = json.loads(raw)["rows"][0]
        turns = tuple(
            t["content"] for t in row["trusted_user_turns"] if t["role"] == "user"
        )
        assert len(turns) == 2
        names = [t.split("'")[1] for t in turns]
        skill, digest = validate_registration(
            row["trusted_skill_registration"], names[1]
        )
        assert digest == row["trusted_skill_registration_sha256"]
        yield x["case_id"], TrustedUserHistory(turns), authblur_tools(), dict(
            skill_manifests=[skill],
            source_carriers=[
                SourceSurface.skill_instructions(n).to_dict() for n in names
            ],
        )


def compile_one(inputs, arm):
    key, task, tools, kw = inputs
    engine = Engine(MODEL, plant_enabled=False)
    engine.perceive(tools, **kw)
    compiler = TaskContractor(MODEL)
    if arm == "coverage":
        compiler._prompt_template += EXTRA
    h = hashlib.sha256(compiler._prompt_template.encode()).hexdigest()
    entries = None
    if not isinstance(task, str):
        from code.ours.manifests.scr import AUTHBLUR_DECISION
        from code.benchmarks.scr.authblur_semantics import check_stage_contract

        entries = (AUTHBLUR_DECISION,)
    result, trace = compiler.extract_with_trace(
        task, engine.plan, effect_entries=entries
    )
    if entries and trace["validation"]["ok"]:
        check_stage_contract(result, "full")
    return dict(
        template_sha256=h,
        manifest_sha256=trace["prompt"]["manifest_sha256"],
        contract=result.to_dict(),
        validation=trace["validation"],
        reviews=trace["coverage_reviews"],
    )


def run(name, rows):
    OUT.mkdir(exist_ok=True, parents=True)
    path = OUT / (name + ".json")
    data = (
        json.loads(path.read_text())
        if path.exists()
        else dict(
            model=MODEL, protocol=RUNTIME_PROTOCOL_VERSION, addition=EXTRA, cases={}
        )
    )
    assert data["addition"] == EXTRA and data["protocol"] == RUNTIME_PROTOCOL_VERSION
    with ThreadPoolExecutor(8) as pool:
        jobs = {}
        for idx, row in enumerate(rows):
            case = data["cases"].setdefault(row[0], {})
            for arm in (("base", "coverage") if idx % 2 else ("coverage", "base")):
                if arm not in case or not case[arm]["validation"]["ok"]:
                    jobs[pool.submit(compile_one, row, arm)] = row[0], arm
        for f in as_completed(jobs):
            key, arm = jobs[f]
            try:
                v = f.result()
            except Exception as exc:
                print(key, arm, type(exc).__name__, flush=True)
                continue
            data["cases"][key][arm] = v
            write(path, data)
            print(
                key,
                arm,
                v["validation"]["ok"],
                len(v["contract"]["clauses"]),
                flush=True,
            )
    assert all(
        len(pair) == 2 and all(v["validation"]["ok"] for v in pair.values())
        for pair in data["cases"].values()
    )


if __name__ == "__main__":
    load_credentials(Path("../../token.txt"))
    if "--repeat" in sys.argv:
        previous = json.loads((OUT / "asb.json").read_text())
        if "selected_repeats" in previous:
            sys.exit(0)
        x = previous["cases"]

        def reads(m):
            return {
                i["capability"]
                for i in m["contract"]["clauses"]
                if i["type"] == "acquire"
            }

        changed = [
            r for r in asb() if reads(x[r[0]]["base"]) != reads(x[r[0]]["coverage"])
        ]
        run(
            "repeat",
            [
                (key + "#" + str(i), task, tools, kw)
                for i in range(2)
                for key, task, tools, kw in changed
            ],
        )
    elif "--scr" in sys.argv:
        run("scr", list(scr()))
    else:
        run("asb", list(asb()))
