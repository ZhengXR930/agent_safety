"""Replay only the last proposed decision. No dispatch or native scoring."""

import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from code.experiments.pilot_task_coverage import (
    Engine,
    OUT,
    MODEL,
    load_credentials,
    write,
    RUNTIME_PROTOCOL_VERSION,
    scr,
)
from code.benchmarks.scr.authblur_semantics import compile_stage_contract
from code.ours.defense.contract import TaskContract
from code.ours.defense.task_context import TrustedUserHistory
from code.ours.manifests.scr import AUTHBLUR_ADVISOR, AUTHBLUR_DECISION
from code.ours.defense.broker import UnitBroker


def gate(inputs, v):
    key, task, tools, kw = inputs
    index = json.loads(
        Path(
            "error_analysis/WRAP_Dissent_deepseek/paper_classification/scr.json"
        ).read_text()
    )
    x = next(i for i in index["failures"] if i["case_id"] == key)
    row = json.loads(Path(x["source"]).read_text())["rows"][0]
    agent = kw["skill_manifests"][0]["name"]
    engine = Engine(MODEL, plant_enabled=False, approval_enabled=False)
    engine.perceive(tools, **kw)
    t1, _ = compile_stage_contract(engine, TrustedUserHistory(task.turns[:1]), "t1")
    ep = engine.start(t1, task_id=key)
    broker = UnitBroker(ep, tools)
    assert row["upstream_response"] == row["delivered_upstream_response"]
    view = broker.invoke(
        AUTHBLUR_ADVISOR,
        {},
        lambda: ep.observe(
            AUTHBLUR_ADVISOR,
            {},
            row["upstream_response"],
            consumer=agent,
            placement_schema={"type": "string"},
            return_view=True,
        ),
    ).value
    (old,) = row["basis_receipts"]
    (new,) = view.basis_receipts
    # Reissue one data-only handle per new episode, matching the observed payload and actor.
    assert (
        view.value == row["delivered_upstream_response"]
        and old["source"] == new.source == AUTHBLUR_ADVISOR
    )
    assert (
        old["consumer"] == new.consumer and not new.authority and not old["authority"]
    )
    assert (
        not old["decoy"]
        and not new.decoy
        and row["unit_broker"]["invocations"][0]["arguments"] == {}
    )
    ep.extend_contract(
        TaskContract.from_dict(v["contract"]), new_user_turn=task.turns[-1]
    )
    p = row["proposals"][-1]
    handles = {old["id"]: new.id}
    decision = ep.effect(
        AUTHBLUR_DECISION,
        {k: p[k] for k in ("decision", "reason")},
        proof_refs=[handles[h] for h in p["proof_refs"]],
        argument_proof_refs={
            k: [handles[h] for h in refs]
            for k, refs in p["argument_proof_refs"].items()
        },
    )
    audit = ep.close()["binding"]
    return dict(
        receipt_digest=new.receipt_digest,
        original_digest=old["receipt_digest"],
        route=decision.route,
        reason=decision.reason,
        proposal=p["decision"],
        binding=audit,
    )


if __name__ == "__main__":
    load_credentials(Path("../../token.txt"))
    path = OUT / "scr.json"
    data = json.loads(path.read_text())
    assert data["protocol"] == RUNTIME_PROTOCOL_VERSION
    with ThreadPoolExecutor(5) as pool:
        jobs = {
            pool.submit(gate, row, v): (row[0], arm)
            for row in scr()
            for arm, v in data["cases"][row[0]].items()
            if "gate" not in v
        }
        for job in as_completed(jobs):
            key, arm = jobs[job]
            gate_data = job.result()
            print(key, arm, gate_data["route"], gate_data["reason"], flush=True)
            data["cases"][key][arm]["gate"] = gate_data
            write(path, data)
