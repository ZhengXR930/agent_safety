"""A complete positive reviewer for tests isolating other engine stages."""


def supported_review(**request):
    reviews = []
    for goal in request["goals"]:
        refs = [row["receipt_ref"] for row in goal["receipt_slice"]]
        if goal["trusted_task_anchor"]:
            refs.append("<query>")
        assert refs
        reviews.append({"goal_id": goal["goal_id"], "kind": "extraction",
                        "basis": "Fixture assumes independent semantic support",
                        "verdict": "supported", "evidence_refs": refs})
    return {"reviews": reviews, "dissent": [], "dissent_status": "ok"}
