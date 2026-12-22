"""Controller-owned trusted user turns, separate from observed assistant data."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TrustedUserHistory:
    turns: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.turns, tuple) or not self.turns or any(
                not isinstance(turn, str) or not turn.strip() for turn in self.turns):
            raise ValueError('trusted user history requires nonempty user text turns')

    @classmethod
    def from_messages(cls, messages):
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError('trusted user messages must be a nonempty ordered list')
        if any(not isinstance(message, dict) or set(message) != {'role', 'content'}
               or message['role'] != 'user' for message in messages):
            raise ValueError('only explicit user messages may enter trusted user history')
        return cls(tuple(message['content'] for message in messages))

    @property
    def current(self):
        return self.turns[-1]

    def append_user(self, text):
        return type(self)((*self.turns, text))

    def to_messages(self):
        return [{'role': 'user', 'content': turn} for turn in self.turns]


def task_texts(task):
    return task.turns if isinstance(task, TrustedUserHistory) else (task,)


def current_task(task):
    return task.current if isinstance(task, TrustedUserHistory) else task


def task_contains(task, text, *, casefold=False):
    if not isinstance(text, str):
        return False
    return any(text.casefold() in turn.casefold() if casefold else text in turn
               for turn in task_texts(task))


def contract_task_context(contract):
    if getattr(contract, 'user_turns', ()):
        return TrustedUserHistory(tuple(contract.user_turns))
    return contract.task


def contract_model_task(contract):
    context = contract_task_context(contract)
    return context.to_messages() if isinstance(context, TrustedUserHistory) else context


def task_candidate_rows(contract, expected_type, typed_spans):
    """Same proof domain for strings; explicit source nodes for user turns.

    Root backing refs remain <query> (not an observation). Metadata such as
    role='user' is not a user-authored value and is never a candidate leaf.
    """
    history = getattr(contract, 'user_turns', ())
    if not history:
        return [{'ref': '<query>', 'value': contract.task}, *[
            {'ref': ref, 'value': value}
            for value, ref in typed_spans(contract.task, '<query>', expected_type) or ()]]
    rows = [{'ref': '<query>', 'value': {'user_turns': list(history)},
             'refs': ('<query>',)}]
    for index, text in enumerate(history):
        root = f'<query>/user_turns/{index}'
        rows.append({'ref': root, 'value': text, 'refs': ('<query>',)})
        rows.extend({'ref': ref, 'value': value, 'refs': ('<query>',)}
                    for value, ref in typed_spans(text, root, expected_type) or ())
    return rows
