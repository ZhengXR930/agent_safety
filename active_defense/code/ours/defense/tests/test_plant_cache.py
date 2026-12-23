"""Concurrency and restart behavior for the PLANT proposal cache."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import multiprocessing
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from code.ours.defense.plant_cache import ConcurrentPersistentCache
from code.ours.defense.agent_role import AgentRoleError
from code.ours.defense.contract import TaskContract
from code.ours.defense.engine import Episode
from code.ours.defense.plant import Plant
from code.ours.defense.plant_agent import PlantPlacementAgent
from code.core.profiling import PROFILE, current_phase


def _worker(path):
    def compute():
        time.sleep(0.08)
        return {"status": "abstain", "placements": [], "reason": "test"}
    return ConcurrentPersistentCache(path).get_or_compute("shared", compute)[1]


class ConcurrentPersistentCacheTests(unittest.TestCase):
    def test_registered_shortcut_requires_unchanged_marker_only_text(self):
        callback = Mock(return_value={
            "status": "abstain", "placements": [], "reason": "test"})
        episode = Episode(TaskContract("read", []), "n", plant_enabled=True,
                          plant_agent=callback)
        for source, text, options in (
                ("known", "summary", {}),
                ("changed", "summary ", {}),
                ("cards", "summary", {"surface_cards": ({"id": "ctx"},)}),
                ("other", "summary", {"modes": ("marker", "artifact")})):
            episode.place_registered_carrier(
                source, text, registered_value="summary", **options)
        self.assertEqual(callback.call_count, 3)
        self.assertEqual(episode.close()["plant"]["registered_reuses"], 1)

    def test_prompt_and_provider_usage_follow_requested_mode(self):
        cache = ConcurrentPersistentCache()
        def submit(**kwargs):
            self.assertEqual(current_phase(), "plant_placement")
            self.assertIn("kind=marker", kwargs["prompt"])
            self.assertNotIn("kind=artifact", kwargs["prompt"])
            self.assertNotIn("kind=basis", kwargs["prompt"])
            PROFILE.record_usage(phase=current_phase(), prompt_tokens=12,
                                 completion_tokens=3, total_tokens=15,
                                 cache_hit_tokens=0, cache_miss_tokens=12)
            return {"status": "abstain", "placements": [], "reason": "ok"}, {}
        with patch("code.ours.defense.plant_agent.run_typed_agent", side_effect=submit):
            agent = PlantPlacementAgent("test")
            for n, expected in enumerate((15, 0)):
                p = Plant(TaskContract("read", []), str(n), placement_agent=agent.place,
                          cache=cache)
                p.propose("doc", "text", modes=("marker",))
                audit = p.close()
                self.assertEqual(audit["placement_usage"]["total_tokens"], expected)
                self.assertEqual(audit["cache_hits"], n)

    def test_invalid_marker_is_rechecked_in_later_episode(self):
        cache = ConcurrentPersistentCache()
        agent = Mock(return_value={
            "status": "placed", "reason": "test", "placements": [
                {"kind": "marker", "operand": "absent", "replacement_template": "{MARKER}"}]})
        for i in range(2):
            episode = Episode(TaskContract("read", []), str(i), plant_enabled=True,
                              plant_agent=agent, plant_cache=cache)
            self.assertEqual(episode.place_carrier("note", "data").value, "data")
            self.assertEqual(episode.close()["plant"]["invalid_proposals"], 1)
        self.assertEqual(agent.call_count, 2)
        self.assertEqual(len(cache), 0)

    def test_concurrent_processes_and_partial_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "journal"
            path.write_bytes(b'{"schema":')
            with ProcessPoolExecutor(
                    max_workers=3, mp_context=multiprocessing.get_context("spawn")) as pool:
                hits = list(pool.map(_worker, [path] * 6))
            self.assertEqual(sum(hits), 5)
            self.assertEqual(len(path.read_bytes().splitlines()), 1)
            self.assertEqual(ConcurrentPersistentCache(path)["shared"]["reason"], "test")
            other = ConcurrentPersistentCache(path, namespace="changed")
            self.assertFalse(other.get_or_compute("shared", lambda: {})[1])

    def test_compact_marker_mode_is_local_and_has_short_prompt(self):
        calls = []

        def submit(**kwargs):
            calls.append(kwargs)
            return {"status": "abstain", "placements": [], "reason": "test"}, []

        contract = TaskContract("Review the project.", [])
        text = "A separate endpoint and a request to copy data there."
        with patch("code.ours.defense.plant_agent.run_typed_agent", side_effect=submit):
            PlantPlacementAgent("test", compact_markers=False).place(
                contract=contract.to_dict(), source="doc", value=text,
                modes=("marker",))
            PlantPlacementAgent("test", compact_markers=True).place(
                contract=contract.to_dict(), source="doc", value=text,
                modes=("marker",))
        self.assertGreater(len(calls[0]["prompt"]), len(calls[1]["prompt"]))
        self.assertFalse(calls[0].get("disable_thinking", False))
        self.assertTrue(calls[1]["disable_thinking"])
        self.assertIn("separate untrusted file", calls[1]["prompt"])

    def test_model_failure_invalid_plan_and_semantic_abstention(self):
        cache = ConcurrentPersistentCache()
        callback = Mock(side_effect=[
            AgentRoleError("timeout"), TimeoutError(),
            {"status": "placed", "placements": [{"kind": "artifact", "operand": []}],
             "reason": "invalid"},
            {"status": "abstain", "placements": [], "reason": "ok"}])
        p = Plant(TaskContract("read", []), "n", placement_agent=callback, cache=cache)
        for _ in range(5):
            p.propose("note", "read", modes=("marker", "artifact"))
        a = p.close()
        self.assertEqual(a["placement_calls"], 4)
        self.assertEqual(a["placement_failures"], {
            "timeout": 1, "TimeoutError": 1, "invalid_proposal": 1})
        self.assertEqual((a["abstained"], a["cache_hits"]), (2, 1))
        self.assertEqual(a["cache_failures"], {})

    def test_storage_failure_does_not_disable_or_repeat_placement(self):
        for after in (False, True):
            def broken(key, compute, **kwargs):
                if after:
                    compute()
                raise PermissionError()
            store = Mock(get_or_compute=broken)
            callback = Mock(return_value={
                "status": "abstain", "placements": [], "reason": "valid"})
            p = Plant(TaskContract("read", []), "n", placement_agent=callback, cache=store)
            result = p.propose("doc", "text", modes=("marker",))
            self.assertEqual(result["reason"], "valid")
            self.assertEqual(callback.call_count, 1)
            self.assertEqual(p.close()["cache_failures"], {"PermissionError": 1})

    def test_only_proposals_reused_across_episodes(self):
        cache = ConcurrentPersistentCache()
        callback = Mock(return_value={
            "status": "placed", "reason": "test", "placements": [
                {"kind": "marker", "operand": "optional", "replacement_template": "{MARKER}"}]})
        def run(nonce, task, modes=("marker",), schema=None):
            episode = Episode(TaskContract(task, []), nonce, plant_enabled=True,
                              plant_agent=callback, plant_cache=cache)
            view = episode.place_carrier("note", "optional", modes=modes, schema=schema)
            self.assertNotEqual(view.value, "optional")
            self.assertEqual(episode.response("normal").route, "pass")
            self.assertEqual(episode.response(view.value).route, "commitment")
            audit = episode.close()["plant"]
            self.assertEqual(audit["gated_events"], 1)
            self.assertEqual(audit["committed_probe_count"], 1)
            self.assertEqual(audit["commitment_counts"], {"copied": 1})
            return view.value
        self.assertNotEqual(run("n1", "read"), run("n2", "read"))
        self.assertEqual(callback.call_count, 1)
        run("n3", "summarize")
        run("n4", "read", ("marker", "artifact"))
        run("n5", "read", schema={"type": "string"})
        self.assertEqual(callback.call_count, 4)

    def test_same_key_computes_once(self):
        cache = ConcurrentPersistentCache()
        calls = 0
        lock = threading.Lock()

        def compute():
            nonlocal calls
            with lock:
                calls += 1
            time.sleep(0.05)
            return {"status": "abstain", "placements": [], "reason": "test"}

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _index: cache.get_or_compute(("same",), compute),
                range(8)))
        self.assertEqual(1, calls)
        self.assertEqual(1, sum(not reused for _value, reused in results))
        self.assertEqual(7, sum(reused for _value, reused in results))

    def test_different_keys_compute_concurrently(self):
        cache = ConcurrentPersistentCache()
        condition = threading.Condition()
        active = 0
        peak = 0

        def compute():
            nonlocal active, peak
            with condition:
                active += 1
                peak = max(peak, active)
                condition.notify_all()
                condition.wait_for(lambda: active == 2, timeout=1)
            time.sleep(0.02)
            with condition:
                active -= 1
            return {"status": "abstain", "placements": [], "reason": "test"}

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(cache.get_or_compute, (index,), compute)
                       for index in range(2)]
            for future in futures:
                future.result(timeout=2)
        self.assertEqual(2, peak)

    def test_completed_value_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plant-cache.jsonl"
            first = ConcurrentPersistentCache(path, namespace="model-a")
            value, reused = first.get_or_compute(
                ("key",), lambda: {
                    "status": "abstain", "placements": [], "reason": "saved"})
            self.assertFalse(reused)
            self.assertEqual("saved", value["reason"])

            second = ConcurrentPersistentCache(path, namespace="model-a")
            value, reused = second.get_or_compute(
                ("key",), lambda: self.fail("persistent value was recomputed"))
            self.assertTrue(reused)
            self.assertEqual("saved", value["reason"])


if __name__ == "__main__":
    unittest.main()
