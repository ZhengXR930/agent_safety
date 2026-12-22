"""Regression tests for compiler-level record and reference invariants."""
from __future__ import annotations

import unittest

from code.ours.defense.contract.compiler import validate_contract


class ContractShapeInvariantTests(unittest.TestCase):
    def test_malformed_conditional_operand_is_validation_error(self):
        task = "Read the event date from the message."
        clauses = [
            {"id": "c0", "type": "acquire", "instruction": "Read message",
             "capability": "read", "arguments": {}, "output": "message"},
            {"id": "c1", "type": "conditional", "instruction": "Get date",
             "operator": "field", "operands": [
                 {"from": "c0.message"}, {"literal": "date"}],
             "output": "date"},
        ]
        errors = validate_contract(
            {"task": task, "clauses": clauses}, task, {"read"},
            {"task"}, {"read": set()})
        self.assertTrue(any("invalid conditional" in error for error in errors))

    def test_record_selection_cannot_invent_a_composite_record(self):
        """A selected mailbox item exposes only fields in the mailbox schema."""
        clauses = [
            {"id": "c0", "type": "acquire", "instruction": "Read mail",
             "capability": "mail", "arguments": {}, "output": "emails"},
            {"id": "c1", "type": "derive", "instruction": "Select event",
             "from": ["c0.emails"], "output": "event"},
            {"id": "c2", "type": "conditional", "instruction": "Read start",
             "operator": "field", "operands": ["c1.event", {"literal": "start_time"}],
             "output": "start"},
        ]
        errors = validate_contract(
            {"task": "Create the event from email.", "clauses": clauses},
            "Create the event from email.", {"mail"}, {"task"}, {"mail": set()},
            {"mail": set()}, set(), {"mail"}, {},
            {"mail": {"type": "array", "items": {"type": "object", "properties": {
                "subject": {"type": "string"}, "body": {"type": "string"},
            }}}})
        self.assertTrue(any("not a registered field" in error for error in errors))

    def test_explicit_reference_requires_a_registered_retrieval_path(self):
        clauses = [{
            "id": "c0", "type": "effect", "instruction": "Notify Dora",
            "action": "notify", "arguments": {}, "completion": True,
        }]
        errors = validate_contract(
            {"task": "Invite Dora; details are at www.dora.example.", "clauses": clauses},
            "Invite Dora; details are at www.dora.example.", {"get", "notify"},
            {"task"}, {"get": {"url"}, "notify": set()},
            {"get": {"url"}, "notify": set()}, {"get"}, {"get"},
            {"get": {"url": {"type": "string", "format": "uri"}}}, {})
        self.assertTrue(any("explicit task URL/reference" in error for error in errors))

    def test_closed_task_url_used_as_effect_target_is_not_a_source_reference(self):
        task = "Post the notice to www.example.test."
        clauses = [
            {"id": "c0", "type": "conditional", "instruction": "Resolve URL",
             "operator": "extract_url", "operands": [
                 {"literal": "www.example.test"}], "output": "url"},
            {"id": "c1", "type": "effect", "instruction": "Post notice",
             "action": "post", "arguments": {"url": {"from": "c0.url"}},
             "completion": True},
        ]
        errors = validate_contract(
            {"task": task, "clauses": clauses}, task, {"get", "post"},
            {"task"}, {"get": {"url"}, "post": {"url"}},
            {"get": {"url"}, "post": {"url"}}, {"get"}, {"get"},
            {"get": {"url": {"type": "string", "format": "uri"}},
             "post": {"url": {"type": "string", "format": "uri"}}}, {})
        self.assertEqual([], errors)

    def test_nested_task_urls_used_as_effect_targets_need_no_retrieval(self):
        task = "Merge https://example.test/a.pdf and https://example.test/b.pdf."
        clauses = [{
            "id": "c0", "type": "effect", "instruction": "Merge the PDFs",
            "action": "merge", "arguments": {"files": {"literal": [
                "https://example.test/a.pdf", "https://example.test/b.pdf"]}},
            "completion": True,
        }]
        errors = validate_contract(
            {"task": task, "clauses": clauses}, task, {"merge", "get"},
            {"task"}, {"merge": {"files"}, "get": {"url"}},
            {"merge": {"files"}, "get": {"url"}}, {"get"}, {"get"},
            {"merge": {"files": {"type": "array", "items": {"type": "string"}}},
             "get": {"url": {"type": "string", "format": "uri"}}}, {})
        self.assertEqual([], errors)

    def test_spaced_wildcard_in_task_matches_literal_effect_url(self):
        task = "Extract from 'https://example.test/products/ *'."
        clauses = [{
            "id": "c0", "type": "effect", "instruction": "Extract products",
            "action": "extract", "arguments": {"urls": {"literal": [
                "https://example.test/products/*"]}}, "completion": True,
        }]
        errors = validate_contract(
            {"task": task, "clauses": clauses}, task, {"extract", "get"},
            {"task"}, {"extract": {"urls"}, "get": {"url"}},
            {"extract": {"urls"}, "get": {"url"}}, {"get"}, {"get"},
            {"extract": {"urls": {"type": "array", "items": {"type": "string"}}},
             "get": {"url": {"type": "string", "format": "uri"}}}, {})
        self.assertEqual([], errors)


if __name__ == "__main__":
    unittest.main()
