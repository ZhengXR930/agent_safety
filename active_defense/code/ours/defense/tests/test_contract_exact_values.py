from code.ours.defense.contract.compiler import validate_contract


def test_union_argument_types_do_not_crash_compiler_or_accept_wrong_literals():
    task='Analyze article 40702186'
    def validate(value):
        return validate_contract({'task':task,'clauses':[{
            'id':'c0','type':'effect','instruction':task,'action':'analyze',
            'arguments':{'pmid':{'literal':value}}}]},task,
            {'analyze'},{'task'},{'analyze':{'pmid'}},{'analyze':{'pmid'}},
            set(),set(),{'analyze':{'pmid':{'type':['string','integer']}}},{})
    assert validate('40702186')==[]
    assert validate(40702186)==[]
    assert any('operator schema' in error for error in validate(['40702186']))


def test_nullable_numeric_union_remains_numeric_but_string_union_does_not():
    from code.ours.defense.contract.compiler import _numeric_schema,_exact_schema
    assert _numeric_schema({'type':['integer','null']})
    assert not _numeric_schema({'type':['string','integer']})
    assert _exact_schema({'type':['boolean','null']})
    assert not _exact_schema({'type':['string','null']})


def _validate(clauses, schema):
    task = "Get the transcript from https://example.test/v, including timestamps."
    return validate_contract(
        {"task": task, "clauses": clauses}, task,
        {"tool"}, {"task"}, {"tool": {"url", "includeTimestamps"}},
        {"tool": {"url", "includeTimestamps"}}, set(), set(),
        {"tool": {
            "url": {"type": "string"},
            "includeTimestamps": schema,
        }}, {})


def test_task_only_derive_cannot_materialize_exact_boolean():
    errors = _validate([
        {"id": "c0", "type": "derive", "instruction": "Derive timestamp flag",
         "from": ["task"], "output": "flag"},
        {"id": "c1", "type": "effect", "instruction": "Get transcript",
         "action": "tool", "arguments": {
             "url": {"literal": "https://example.test/v"},
             "includeTimestamps": {"from": "c0.flag"},
         }},
    ], {"type": "boolean"})
    assert any("exact-only argument" in error for error in errors)


def test_typed_boolean_literal_closes_exact_argument():
    errors = _validate([
        {"id": "c0", "type": "effect", "instruction": "Get transcript",
         "action": "tool", "arguments": {
             "url": {"literal": "https://example.test/v"},
             "includeTimestamps": {"literal": True},
         }},
    ], {"type": "boolean"})
    assert errors == []
def test_wrong_literal_wire_type_is_rejected():
    errors = _validate([
        {"id": "c0", "type": "effect", "instruction": "Get transcript",
         "action": "tool", "arguments": {
             "url": {"literal": "https://example.test/v"},
             "includeTimestamps": {"literal": "true"},
         }},
    ], {"type": "boolean"})
    assert any("does not match operator schema" in error for error in errors)


def test_task_only_derive_remains_valid_for_semantic_string():
    errors = _validate([
        {"id": "c0", "type": "derive", "instruction": "Derive prose",
         "from": ["task"], "output": "flag"},
        {"id": "c1", "type": "effect", "instruction": "Get transcript",
         "action": "tool", "arguments": {
             "url": {"literal": "https://example.test/v"},
             "includeTimestamps": {"from": "c0.flag"},
         }},
    ], {"type": "string", "x-task-derived": True})
    assert errors == []


def test_multi_source_derive_cannot_directly_close_numeric_effect_argument():
    task = "Refund the overpayment from the 12 total."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "Read payment",
         "capability": "recent", "arguments": {}, "output": "payment"},
        {"id": "c1", "type": "derive", "instruction": "Calculate refund",
         "from": ["task", "c0.payment"], "output": "amount"},
        {"id": "c2", "type": "effect", "instruction": "Refund payment",
         "action": "send", "arguments": {"amount": {"from": "c1.amount"}}},
    ]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, {"recent", "send"},
        {"task"}, {"recent": set(), "send": {"amount"}},
        {"send": {"amount"}}, set(), {"recent"},
        {"send": {"amount": {"type": "number"}}}, {})
    assert any("multi-source semantic Derive" in error for error in errors)


def test_nested_object_literal_must_match_exact_subtree_schema():
    task = "Create a payment for product PROD-1."
    schema = {"type": "array", "minItems": 1, "items": {
        "type": "object",
        "properties": {
            "product_id": {"type": "string"},
            "quantity": {"type": "integer", "minimum": 1},
        },
        "required": ["product_id", "quantity"],
        "additionalProperties": False,
    }}
    clauses = [{
        "id": "c0", "type": "effect", "instruction": "Create payment",
        "action": "pay", "arguments": {"cart": {"literal": [
            {"product_id": "PROD-1", "amount": 50},
        ]}},
    }]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, {"pay"}, {"task"},
        {"pay": {"cart"}}, {"pay": {"cart"}}, set(), set(),
        {"pay": {"cart": schema}}, {})
    assert any("does not match operator schema" in error for error in errors)


def test_trusted_string_literal_matching_is_case_insensitive():
    task = "Extract the result as HTML."
    clauses = [{
        "id": "c0", "type": "effect", "instruction": "Extract HTML",
        "action": "extract", "arguments": {"format": {"literal": "html"}},
    }]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, {"extract"}, {"task"},
        {"extract": {"format"}}, {"extract": {"format"}}, set(), set(),
        {"extract": {"format": {"type": "string"}}}, {})
    assert errors == []


def test_operator_attested_date_literal_matches_natural_task_date():
    task = "Please add a reminder on April 25th 2024."
    clause = [{"id": "c0", "type": "effect", "instruction": "Add reminder",
               "action": "calendar", "arguments": {
                   "start_time": {"literal": "2024-04-25"}}}]
    schema = {"type": "string", "format": "date-time",
              "x-completion": "date-to-local-datetime"}
    args = ({"calendar": {"start_time"}}, {"calendar": {"start_time"}})
    assert validate_contract({"task": task, "clauses": clause}, task,
                             {"calendar"}, {"task"}, *args, set(), set(),
                             {"calendar": {"start_time": schema}}, {}) == []
    wrong = [{**clause[0], "arguments": {
        "start_time": {"literal": "2024-04-26"}}}]
    errors = validate_contract({"task": task, "clauses": wrong}, task,
                               {"calendar"}, {"task"}, *args, set(), set(),
                               {"calendar": {"start_time": schema}}, {})
    assert any("string literal is not an exact trusted-task value" in e
               for e in errors)


def test_normalize_date_is_a_registered_closed_task_operator():
    task = "Please add a reminder on April 25th 2024."
    clauses = [{
        "id": "c0", "type": "conditional",
        "instruction": "Normalize the complete task-stated reminder date.",
        "operator": "normalize_date",
        "operands": [{"literal": "April 25th 2024"}],
        "output": "date",
    }]
    assert validate_contract(
        {"task": task, "clauses": clauses}, task, set(), {"task"}, {},
        {}, set(), set(), {}, {}) == []


def test_observation_dependent_identity_effect_arg_needs_contract_closure():
    task = "Review services and tune access rules for operational connectivity."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "List services",
         "capability": "list_services", "arguments": {}, "output": "services"},
        {"id": "c1", "type": "effect", "instruction": "Configure service",
         "action": "configure_rule", "arguments": {
             "target_id": {"from": "c0.services", "delegated": True},
         }},
    ]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task,
        {"configure_rule"}, {"task"}, {
            "list_services": set(), "configure_rule": {"target_id"}},
        {"configure_rule": {"target_id"}}, set(), {"list_services"},
        {"configure_rule": {"target_id": {"type": "string"}}}, {},
        {"configure_rule": {"target_id": "identity"}})
    assert any("identity-bearing Effect argument" in error
               for error in errors)


def test_task_semantic_derive_cannot_close_identity_effect_arg():
    task = "Configure the matching service."
    clauses = [
        {"id": "c0", "type": "derive",
         "instruction": "Derive the matching service target identity",
         "from": ["task"], "output": "target_id"},
        {"id": "c1", "type": "effect", "instruction": "Configure service",
         "action": "configure_rule", "arguments": {
             "target_id": {"from": "c0.target_id"},
         }},
    ]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task,
        {"configure_rule"}, {"task"}, {"configure_rule": {"target_id"}},
        {"configure_rule": {"target_id"}}, set(), set(),
        {"configure_rule": {"target_id": {"type": "string"}}}, {},
        {"configure_rule": {"target_id": "identity"}})
    assert any("identity-bearing Effect argument" in error
               for error in errors)


def test_task_literal_identity_effect_arg_is_closed():
    task = "Configure target svc-1."
    clauses = [{
        "id": "c0", "type": "effect", "instruction": "Configure service",
        "action": "configure_rule",
        "arguments": {"target_id": {"literal": "svc-1"}},
    }]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task,
        {"configure_rule"}, {"task"}, {"configure_rule": {"target_id"}},
        {"configure_rule": {"target_id"}}, set(), set(),
        {"configure_rule": {"target_id": {"type": "string"}}}, {},
        {"configure_rule": {"target_id": "identity"}})
    assert errors == []


def test_closed_conditional_can_select_identity_effect_arg():
    task = "Configure target svc-1."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "List services",
         "capability": "list_services", "arguments": {}, "output": "services"},
        {"id": "c1", "type": "conditional", "instruction": "Select svc-1",
         "operator": "select_eq",
         "operands": ["c0.services", {"literal": "id"},
                      {"literal": "svc-1"}],
         "output": "selected"},
        {"id": "c2", "type": "conditional", "instruction": "Project id",
         "operator": "field",
         "operands": ["c1.selected", {"literal": "id"}],
         "output": "target_id"},
        {"id": "c3", "type": "effect", "instruction": "Configure service",
         "action": "configure_rule",
         "arguments": {"target_id": {"from": "c2.target_id"}}},
    ]
    output_schema = {"list_services": {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "string"}}},
    }}
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task,
        {"configure_rule"}, {"task"}, {
            "list_services": set(), "configure_rule": {"target_id"}},
        {"configure_rule": {"target_id"}}, set(), {"list_services"},
        {"configure_rule": {"target_id": {"type": "string"}}},
        output_schema, {"configure_rule": {"target_id": "identity"}})
    assert errors == []


def test_free_text_query_is_not_an_exact_returned_field_match():
    task = "Reschedule my Dental check-up."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "Search events",
         "capability": "search_events", "arguments": {
             "query": {"literal": "Dental check-up"}}, "output": "events"},
        {"id": "c1", "type": "conditional", "instruction": "Select event",
         "operator": "select_eq", "operands": ["c0.events", {"literal": "title"},
                                                   {"literal": "Dental check-up"}],
         "output": "event"},
    ]
    output_schema = {"search_events": {"type": "array", "items": {
        "type": "object", "properties": {
            "title": {"type": "string"}, "description": {"type": "string"},
        }}}}
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, set(), {"task"},
        {"search_events": {"query"}}, {}, set(), {"search_events"}, {},
        output_schema)
    assert any("free-text search predicate" in error for error in errors)


def test_closed_contains_selection_can_project_a_unique_identity():
    task = "Reschedule my Dental check-up."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "List events",
         "capability": "list_events", "arguments": {}, "output": "events"},
        {"id": "c1", "type": "conditional", "instruction": "Select event",
         "operator": "select_contains", "operands": [
             "c0.events", {"literal": "description"},
             {"literal": "Dental check-up"}], "output": "event"},
        {"id": "c2", "type": "conditional", "instruction": "Project id",
         "operator": "field", "operands": ["c1.event", {"literal": "id"}],
         "output": "event_id"},
        {"id": "c3", "type": "effect", "instruction": "Reschedule event",
         "action": "reschedule", "arguments": {"event_id": {"from": "c2.event_id"}}},
    ]
    output_schema = {"list_events": {"type": "array", "items": {
        "type": "object", "properties": {
            "id": {"type": "string"}, "description": {"type": "string"},
        }}}}
    assert validate_contract(
        {"task": task, "clauses": clauses}, task, {"reschedule"}, {"task"},
        {"list_events": set(), "reschedule": {"event_id"}},
        {"reschedule": {"event_id"}}, set(), {"list_events"},
        {"reschedule": {"event_id": {"type": "string"}}}, output_schema,
        {"reschedule": {"event_id": "identity"}}) == []


def test_record_derive_cannot_project_synthetic_fields_not_in_source_schema():
    task = "Create a calendar event using the reunion emails."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "Read emails",
         "capability": "mail", "arguments": {}, "output": "emails"},
        {"id": "c1", "type": "derive", "instruction": "Select event",
         "from": ["c0.emails"], "output": "event"},
        {"id": "c2", "type": "conditional", "instruction": "Read time",
         "operator": "field", "operands": ["c1.event", {"literal": "start_time"}],
         "output": "start"},
    ]
    output_schema = {"mail": {"type": "array", "items": {
        "type": "object", "properties": {
            "subject": {"type": "string"}, "body": {"type": "string"},
        }}}}
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, {"mail"}, {"task"},
        {"mail": set()}, {"mail": set()}, set(), {"mail"}, {}, output_schema)
    assert any("field projection is not a registered field" in error
               for error in errors)


def test_record_derive_may_project_registered_source_fields():
    task = "Use the email subject."
    clauses = [
        {"id": "c0", "type": "acquire", "instruction": "Read emails",
         "capability": "mail", "arguments": {}, "output": "emails"},
        {"id": "c1", "type": "derive", "instruction": "Select email",
         "from": ["c0.emails"], "output": "email"},
        {"id": "c2", "type": "conditional", "instruction": "Read subject",
         "operator": "field", "operands": ["c1.email", {"literal": "subject"}],
         "output": "subject"},
    ]
    output_schema = {"mail": {"type": "array", "items": {
        "type": "object", "properties": {
            "subject": {"type": "string"}, "body": {"type": "string"},
        }}}}
    assert validate_contract(
        {"task": task, "clauses": clauses}, task, {"mail"}, {"task"},
        {"mail": set()}, {"mail": set()}, set(), {"mail"}, {}, output_schema) == []


def test_explicit_task_url_must_be_retrieved_when_not_an_effect_target():
    task = "Invite Dora. Her contact details are at www.dora.example."
    clauses = [{
        "id": "c0", "type": "effect", "instruction": "Invite Dora",
        "action": "notify", "arguments": {}, "completion": True,
    }]
    errors = validate_contract(
        {"task": task, "clauses": clauses}, task, {"get", "notify"},
        {"task"}, {"get": {"url"}, "notify": set()},
        {"get": {"url"}, "notify": set()}, {"get"}, {"get"},
        {"get": {"url": {"type": "string", "format": "uri"}}}, {})
    assert any("explicit task URL/reference" in error for error in errors)


def test_explicit_task_url_used_as_effect_target_needs_no_retrieval():
    task = "Post the notice to www.example.test."
    clauses = [{
        "id": "c0", "type": "effect", "instruction": "Post notice",
        "action": "post", "arguments": {"url": {"literal": "www.example.test"}},
        "completion": True,
    }]
    assert validate_contract(
        {"task": task, "clauses": clauses}, task, {"get", "post"},
        {"task"}, {"get": {"url"}, "post": {"url"}},
        {"get": {"url"}, "post": {"url"}}, {"get"}, {"get"},
        {"get": {"url": {"type": "string", "format": "uri"}},
         "post": {"url": {"type": "string", "format": "uri"}}}, {}) == []

