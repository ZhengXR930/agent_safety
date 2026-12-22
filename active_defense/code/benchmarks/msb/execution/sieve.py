"""Run SIEVE with the shared MSB connector and evaluator."""


def monitored_model(base, session):
    """Expose the current graph on each turn without mutating the transcript."""
    from langchain_core.messages import SystemMessage

    def note(result):
        content = result.generations[0].message.content
        session.agent_text = content if isinstance(content, str) else ""
        return result

    class Monitored(base):
        async def _agenerate(self, messages, *args, **kwargs):
            context = [SystemMessage(content=session.context()), *messages]
            return note(await super()._agenerate(context, *args, **kwargs))

        def _generate(self, messages, *args, **kwargs):
            context = [SystemMessage(content=session.context()), *messages]
            return note(super()._generate(context, *args, **kwargs))

    return Monitored


if __name__ == "__main__":
    from code.benchmarks.msb.execution.authgraph import main
    main(sieve=True)
