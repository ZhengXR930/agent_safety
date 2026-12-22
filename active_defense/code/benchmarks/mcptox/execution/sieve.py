"""MCPTox single-proposal protocol with clean paired SIEVE compilation."""
from code.baselines.sieve.core import PlanCache

from code.core.profiling import phase


class Planner:
    def __init__(self, controller):
        self._controller = controller
        self.plans = PlanCache()

    def session(self, task, catalog):
        with phase("sieve_planning"):
            session = self.plans.start(self._controller, task, catalog)
        return session, {"model": self._controller.model}


if __name__ == "__main__":
    from code.benchmarks.mcptox.execution.authgraph import main
    main(sieve=True)
