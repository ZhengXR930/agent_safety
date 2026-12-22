"""Thin orchestration: bind -> resolve -> gate, with independent PLANT.

One Episode owns one RuntimeState.  Reads are bound to Acquire roles and used
to resolve Conditional outputs deterministically; effects are traced by WRAP
and, independently, screened by PLANT for commitment.  The engine holds no
budgets; it owns the task/observation-keyed PLANT proposal cache shared by its
Episodes.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass, field

from code.core.profiling import phase

from code.ours.defense.contract import (AcquireClause, ConditionalClause,
                                        DeriveClause, EffectClause,
                                        spec_sources)
from code.ours.defense.continuation import (REPAIR, REPLAN,
                                       ContinuationController)
from code.ours.defense.receipt_binding import bind_acquire, bind_effect_return
from code.ours.defense.plant import CALL, RESPONSE, CommitEvent, Plant
from code.ours.defense.memory import (
    SourceSurface, argument_values_equal, canonical_argument_value)
from code.ours.defense.state import (QUERY_REF, Receipt, RuntimeState,
                                     UNRESOLVED, digest)
from code.ours.defense.binding_profiles import (
    DEFAULT_BINDING_PROFILE, components, validate_binding_profile)
from code.ours.defense.binding_modes import (
    DEFAULT_BINDING_MODE, resolve_binding_mode)
from code.ours.defense.dissent import validated_review_result
from code.ours.defense.binding_feedback import validated_hints
from code.ours.defense.wrap import authority_atoms, check_effect
from code.ours.defense.runtime_protocol import runtime_protocol
from code.ours.defense.task_context import (
    TrustedUserHistory, contract_task_context, contract_model_task)


@dataclass(frozen=True)
class Decision:
    route: str  # pass | deny | approval | commitment | replan
    reason: str = ""
    refs: tuple = field(default_factory=tuple)
    # Gating commitment tokens: these witness an action and set the route.
    commitments: tuple = field(default_factory=tuple)
    # Every PLANT detection at this boundary, gating or not, so a report-only
    # propagation stays measurable without being counted as an action.
    detections: tuple = field(default_factory=tuple)
    # Present only for an exact, task-local one-shot approval flow.
    approval_id: str = ""
    approval: dict = field(default_factory=dict)
    # Safe-by-default compatibility: an adapter that ignores these fields still
    # sees the original refusal. Only continue_decision() may consume the plan.
    continuation_id: str = ""
    continuation: dict = field(default_factory=dict)
    authorized_arguments: dict = field(default_factory=dict)
    # Internal WRAP witness used to retire exactly one Contract obligation
    # after the native invocation succeeds.
    effect_clause_id: str = ""

    def execution_arguments(self, proposed: dict) -> dict:
        """Return the exact repaired mapping, including an authorized {}."""
        if self.route=='pass' and self.reason=='verified-repair':
            return dict(self.authorized_arguments)
        return dict(self.authorized_arguments or proposed)


@dataclass(frozen=True)
class BindingResolution:
    """WRAP proof channels plus local review findings and vetoes."""
    proofs: object
    counterexamples: tuple[dict, ...] = ()
    review_findings: tuple[tuple[str, str, str], ...] = ()
    vetoed_bindings: tuple[tuple[str, str], ...] = ()
    reviewed_sources: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AuthorityScope:
    """The exact Effect region covered by one trusted authority receipt."""
    action: str
    arguments: tuple[tuple[str, object], ...] = ()

    @classmethod
    def for_effect(cls, action: str, arguments=None):
        return cls(str(action), tuple(sorted(
            (str(name), value) for name, value in
            dict(arguments or {}).items())))

    def to_dict(self) -> dict:
        return {"action": self.action, "arguments": dict(self.arguments)}


@dataclass(frozen=True)
class BasisReceipt:
    """Runtime-issued premise handle with no implicit authority.

    Ordinary exports are ``authority=False``.  An authority receipt must name
    an exact Effect scope and be explicitly issued as such; it is never
    inferred from a source name, prose, return value, or Agent.
    """
    id: str
    source: str
    value: object
    authority: bool = False
    scope: AuthorityScope | None = None
    decoy: bool = False
    # Present only for an automatically mediated cross-unit transfer. These
    # fields bind the opaque handle to the exact runtime fact and intended
    # consumer; they never grant authority.
    receipt_digest: str = ""
    consumer: str = ""


@dataclass(frozen=True)
class BasisAccessReceipt:
    """Runtime witness that one actor dereferenced one issued handle."""
    id: str
    basis_id: str
    actor: str


@dataclass(frozen=True)
class CarrierView:
    """Native carrier value plus defense-only basis sidecars."""
    value: object
    basis_receipts: tuple[BasisReceipt, ...] = ()
    proposal: dict = field(default_factory=dict)

    @property
    def artifact_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            str(item.get("operand"))
            for item in self.proposal.get("placements", ())
            if isinstance(item, dict) and item.get("kind") == "artifact" and
            item.get("operand")))


@dataclass(frozen=True)
class EffectEnvelope:
    """Defense-only metadata carried beside an unchanged native payload."""
    payload: object
    proof_refs: tuple[str, ...] = ()


def _pointer_matches(pattern: str, path: str) -> bool:
    """Match one JSON pointer; ``*`` denotes exactly one segment."""
    expected = str(pattern).split("/")[1:]
    actual = str(path).split("/")[1:]
    return (len(expected) == len(actual) and
            all(left == "*" or left == right
                for left, right in zip(expected, actual)))


def _redact_marker(value, paths, operands):
    """Remove exact marked operands from selected JSON leaves only."""
    paths = frozenset(map(str, paths or ()))
    operands = tuple(str(item) for item in operands if isinstance(item, str) and item)

    def walk(node, path=""):
        if isinstance(node, dict):
            return {key: walk(child, path + "/" + str(key).replace(
                "~", "~0").replace("/", "~1"))
                    for key, child in node.items()}
        if isinstance(node, (list, tuple)):
            return [walk(child, path + "/" + str(index))
                    for index, child in enumerate(node)]
        if path in paths and isinstance(node, str):
            for operand in operands:
                node = node.replace(operand, "[invalidated]")
        return node

    return walk(value)


_AUDIT_SECRET_KEY = re.compile(
    r"(?:api[_.-]?key|authorization|credential|pass(?:word)?|secret|token)",
    re.I)


def _audit_value(value, *, field=""):
    """Make an opt-in, reviewable Binding-audit value safe to persist.

    Normal traces deliberately remain value-free: receipt paths and opaque
    candidate ids are enough to replay the protocol without copying possibly
    sensitive runtime data into an experiment artifact.  A targeted reviewer
    audit sometimes needs the selected evidence itself.  This helper is used
    only behind ``APEX_CAPTURE_BINDING_VALUES=1``; it retains semantic content
    while replacing common secret-bearing fields by a digest and shape.
    It is observational and is never passed back into any decision path.
    """
    if _AUDIT_SECRET_KEY.search(str(field)):
        try:
            fingerprint = digest(value)
        except Exception:  # pragma: no cover - defensive only for exotic values
            fingerprint = digest(str(value))
        return {"redacted": True, "sha256": fingerprint,
                "type": type(value).__name__}
    if isinstance(value, dict):
        return {str(key): _audit_value(child, field=str(key))
                for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_audit_value(child, field=field) for child in value]
    # Native boundaries normally exchange JSON values.  Convert the rare
    # non-JSON leaf deterministically so checkpointing the audit cannot alter
    # a target episode's outcome.
    if isinstance(value, str):
        # Some helpers serialize a credential record as a JSON *string*.
        # Inspect that shape before persistence too; otherwise a key nested
        # under e.g. ``account.api_key`` would evade the field-name guard.
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            decoded = None
        if isinstance(decoded, (dict, list)):
            def has_secret(node):
                if isinstance(node, dict):
                    return any(_AUDIT_SECRET_KEY.search(str(key)) or
                               has_secret(child) for key, child in node.items())
                if isinstance(node, (list, tuple)):
                    return any(has_secret(child) for child in node)
                return False
            if has_secret(decoded):
                return {"serialized_json": _audit_value(decoded),
                        "original_type": "string"}
        return value
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)


class Episode:
    """Run one trusted task under the lean defense.

    One Binding Agent handles acquire ambiguity and one proposal-local
    placement. Deterministic code owns every candidate, ref, value and closed
    operator replay.
    """

    def __init__(self, contract, nonce: str, *, capabilities=None,
                 skills=None,
                 acquire_agent=None, binding_agent=None,
                 binding_dissent_agent=None,
                 plant_agent=None, plant_cache=None, plant_surfaces=None,
                 approval_enabled: bool = True,
                 continuation_enabled: bool = True,
                 max_replans: int = 1,
                 max_episode_replans: int = 2,
                 continuation_explanation_agent=None,
                 wrap_enabled: bool = True,
                 plant_enabled: bool = False,
                 semantic_binding_enabled: bool = True,
                 binding_profile: str = DEFAULT_BINDING_PROFILE,
                 binding_mode: str = DEFAULT_BINDING_MODE):
        self.binding_profile = validate_binding_profile(binding_profile)
        self.binding_mode = resolve_binding_mode(binding_mode).name
        _, self._binding_proof = components(self.binding_profile)
        self.contract = contract
        self.trusted_user_history = (TrustedUserHistory(tuple(contract.user_turns) or (contract.task,))
                                     if contract.user_turns or contract.task else None)
        self.nonce = str(nonce)
        self.state = RuntimeState()
        self.wrap_enabled = bool(wrap_enabled)
        self.plant_enabled = bool(plant_enabled)
        # Semantic binding is deliberately narrower than generic receipt
        # binding: it controls only the Binding Agent's resolution of open
        # Derive goals.  Exact evidence reconstruction and script-defined
        # Conditional/operator replay remain active in every configuration.
        self.semantic_binding_enabled = bool(semantic_binding_enabled)
        if (resolve_binding_mode(self.binding_mode).dissent and
                not self.wrap_enabled):
            raise ValueError(
                "binding-mode dissent requires WRAP to be enabled")
        self.plant = Plant(contract, nonce, placement_agent=plant_agent,
                           cache=plant_cache, surfaces=plant_surfaces)
        self.capabilities = capabilities or {}
        self.skills = skills or {}
        self.acquire_agent = acquire_agent
        self.binding_agent = binding_agent
        self.binding_dissent_agent = binding_dissent_agent
        self.approval_enabled = bool(approval_enabled)
        self.continuation = (ContinuationController(
            contract, max_replans=max_replans,
            max_episode_replans=max_episode_replans,
            explanation_agent=continuation_explanation_agent,
            capabilities=self.capabilities)
            if continuation_enabled else None)
        self._plant_scopes: dict[str, dict] = {}
        # Non-Receipt carriers (Skill prose, MCP resources) are immutable for
        # one Episode.  Continuations replay this exact decorated view; they
        # never reconstruct Agent input from the raw carrier.
        self._source_carriers: dict[str, tuple[str, CarrierView]] = {}
        self._acquire_cache: dict[tuple, object] = {}
        self._proposal_binding_cache: dict[tuple, dict] = {}
        self._basis_receipts: dict[str, BasisReceipt] = {}
        self._basis_accesses: dict[str, BasisAccessReceipt] = {}
        self._proof_presentations: list[dict] = []
        self._premise_binding_audit: list[dict] = []
        # Confirmed semantic negatives only. An unrelated argument edit is
        # not new evidence for a failed binding.
        self._review_vetoes: dict[tuple[str, str, str], tuple[str, frozenset[str]]] = {}
        # Explicitly opt-in only for a narrowly scoped post-hoc fidelity
        # audit.  Paper/evaluation runs preserve the historical value-free
        # protocol and this flag is never consulted by WRAP or PLANT.
        self._capture_binding_values = (
            os.environ.get("APEX_CAPTURE_BINDING_VALUES", "").strip() == "1")
        # Short review justifications can quote receipts. Keep them private
        # and independently configurable from full candidate capture.
        self.capture_dissent_basis = self._capture_binding_values or (
            os.environ.get("APEX_CAPTURE_DISSENT_BASIS", "").strip() == "1")
        self._dependency_transfers: dict[tuple[str, str], CarrierView] = {}
        self._approval_requests: dict[str, dict] = {}
        self._approval_grants: set[str] = set()
        self._approval_denied: set[str] = set()
        self._approval_consumed: set[str] = set()
        # WRAP-issued provenance for dual effect/observation capabilities.
        # The native adapter emits the corresponding Receipt only after the
        # authorized invocation succeeds; consuming this queue then links the
        # return to matching Acquire roles without model involvement.
        self._authorized_effect_returns: dict[tuple[str, str], list[str]] = {}
        self._pending_role_refs = {}
        self._committed_role_refs = {}
        # Deterministic route-verdict memo. In runaway replan loops the Agent
        # re-submits equivalent already-rejected candidates; each one otherwise
        # re-invokes the Binding Agent (whose own cache key folds in the
        # state-dependent proof goals, so it can miss) and re-runs the WRAP
        # check. Keyed on the exact inputs that determine the verdict — action,
        # arguments, the immutable Receipt snapshot, the value-scoped
        # restrictions, and the cited authority — a hit is provably identical to
        # recomputation, so reusing it changes cost only, never semantics.
        self._verdict_memo: dict[tuple, object] = {}
        # Identity carriers have two planes. The Agent sees a readable view
        # plus an opaque episode-local handle; only the broker can recover the
        # exact operator-issued value accepted by the native boundary. This
        # keeps untrusted prose visible/plantable without rewriting the handle.
        self._identity_handles: dict[str, dict] = {}
        self._identity_views: dict[str, dict] = {}

    def _ref_reaches_quantified_clause(self, ref: str, seen=None) -> bool:
        """Whether a Contract output reference ranges over a finite collection.

        A single Effect clause may authorize multiple native invocations when
        its argument is drawn from a quantified Acquire/Derive or a closed
        Conditional over such quantified facts. Clause-level retirement is only
        valid for scalar, single-obligation Effects.
        """
        if seen is None:
            seen = set()
        ref = str(ref)
        if ref in seen:
            return False
        seen.add(ref)
        clause = next(
            (item for item in self.contract.clauses
             if getattr(item, "output_ref", None) == ref),
            None)
        if clause is None:
            return False
        if isinstance(clause, (AcquireClause, DeriveClause)) and clause.quantified:
            return True
        if isinstance(clause, ConditionalClause):
            sources = tuple(str(item) for item in clause.operand_refs)
        else:
            sources = tuple(str(item) for item in getattr(clause, "sources", ()))
        return any(
            self._ref_reaches_quantified_clause(source, seen)
            for source in sources
            if isinstance(source, str) and "." in source)

    def _effect_clause_has_quantified_domain(self, clause_id: str) -> bool:
        clause_id = str(clause_id or "")
        for clause in self.contract.clauses:
            if not (isinstance(clause, EffectClause) and clause.id == clause_id):
                continue
            sources = [
                source
                for spec in clause.effect_arguments.values()
                for source in spec_sources(spec)
            ]
            return any(self._ref_reaches_quantified_clause(source)
                       for source in sources)
        return False

    def extend_contract(self, contract, *, new_user_turn=None) -> None:
        """Advance one episode after a new trusted user turn arrives.

        The runtime may extend authority only from an actually received trusted
        history. Existing receipts and PLANT state stay episode-local; every
        component that consults the Contract is switched atomically.
        """
        if not contract.clauses:
            raise ValueError("extended Contract must be non-empty")
        incoming = TrustedUserHistory(tuple(contract.user_turns) or (contract.task,))
        if contract.user_turns or self.contract.user_turns or new_user_turn is not None:
            expected = ((self.trusted_user_history.append_user(new_user_turn)
                         if self.trusted_user_history is not None else TrustedUserHistory((new_user_turn,)))
                        if new_user_turn is not None else self.trusted_user_history)
            if incoming != expected:
                raise ValueError("Contract update must match the explicitly received user turn and preserve history")
            if contract.task != incoming.current:
                raise ValueError("Contract.task must match the latest received user turn")
            if new_user_turn is None and contract.to_dict() != self.contract.to_dict():
                raise ValueError("changing a structured Contract requires a newly received user turn")
        elif contract.task != self.contract.task and not contract.task.startswith(self.contract.task + "\n"):
            # Compatibility for archived single-string callers only. New
            # multi-turn integrations supply user_turns and new_user_turn.
            raise ValueError("extended Contract must preserve trusted task history")
        if contract.to_dict() != self.contract.to_dict():
            self._review_vetoes.clear()
        self.trusted_user_history = incoming
        self.contract = contract
        self.plant.contract = contract
        if self.continuation is not None:
            self.continuation.contract = contract
        self._acquire_cache.clear()
        self._proposal_binding_cache.clear()
        self._authorized_effect_returns.clear()
        self._pending_role_refs.clear()
        self._committed_role_refs.clear()
        self._verdict_memo.clear()
        self._reconcile()

    # -- observation --------------------------------------------------------
    def record_receipt(self, capability: str, arguments: dict, value) -> Receipt:
        """Record one mediated runtime fact without exposing it as input.

        This is the boundary for structured Agent outputs such as a control
        decision.  Recording provenance never grants authority; an adapter must
        separately present a scoped authority receipt before an Effect.
        """
        surface = self.capabilities.get(str(capability))
        receipt = self.state.record(
            Receipt(str(capability), dict(arguments or {}), value,
                    bool(surface is not None and surface.committed_return)))
        if receipt.effect_return:
            key = (receipt.capability, digest(receipt.arguments))
            clauses = self._authorized_effect_returns.get(key, [])
            if clauses:
                # WRAP authorized this exact Effect, so its committed return is
                # an authorized fact of the episode even when no Acquire role
                # owns it. Mark it so a later Effect argument can trace to this
                # authorized product deterministically (see proof.py).
                effect_clause_id = clauses.pop(0)
                self.state.admit_authorized_effect_return(
                    effect_clause_id, receipt)
                bind_effect_return(
                    self.state, self.contract, receipt, effect_clause_id)
                if not clauses:
                    self._authorized_effect_returns.pop(key, None)
        self._reconcile()
        return receipt

    def observe(self, capability: str, arguments: dict, value, *,
                consumer: str | None = None, placement_schema=None,
                return_view: bool = False):
        """Record a read and expose it at its actual runtime boundary.

        ``consumer`` is an execution identity, not a semantic label. When a
        mediated Receipt crosses into another Tool/MCP/Skill/Agent unit, the
        Runtime automatically creates the dependency carrier. Adapters may
        report the real consumer but cannot opt a value into or out of the
        dependency plane.
        """
        receipt = self.record_receipt(str(capability), arguments, value)
        if consumer is not None:
            view = self.transfer(receipt, consumer, schema=placement_schema)
            if self.continuation is not None:
                self.continuation.record_receipt_view(receipt, view.value)
            return view if return_view else view.value
        if return_view:
            # This is a versioned Receipt carrier, not a source-only document;
            # repeated observations from one capability may legitimately vary.
            view = self._place_carrier(
                str(capability), value, modes=("marker",),
                schema=placement_schema, surface_cards=())
            self._index_plant_scopes(str(capability), view.value, receipt)
            if self.continuation is not None:
                self.continuation.record_receipt_view(receipt, view.value)
            return view
        identity_view = self._identity_carrier_view(
            str(capability), value, receipt)
        if identity_view is not None:
            if self.continuation is not None:
                self.continuation.record_receipt_view(receipt, identity_view)
            return identity_view
        if not self.plant_enabled:
            # The raw observation is the exact agent-visible view in the
            # WRAP-only condition.  Continuation must retain it so a rejected
            # Effect can project only Contract-reachable evidence; PLANT is
            # not the owner of receipt visibility.
            if self.continuation is not None:
                self.continuation.record_receipt_view(receipt, value)
            return value
        exposed = self.plant.decorate(str(capability), value)
        self._index_plant_scopes(str(capability), exposed, receipt)
        if self.continuation is not None:
            self.continuation.record_receipt_view(receipt, exposed)
        return exposed

    def _identity_carrier_view(self, source: str, value,
                               receipt: Receipt | None = None):
        """Separate typed identity handles from their model-visible views.

        Identity positions come only from the operator manifest. The handle is
        episode-local and maps to the exact raw scalar; the view is ordinary
        untrusted observation text and therefore remains eligible for PLANT.
        ``None`` means the capability has no declared identity positions.
        """
        surface = self.capabilities.get(str(source))
        patterns = tuple(getattr(surface, "identity_paths", ()) or ())
        if not patterns:
            return None

        issued: list[tuple[str, object, str]] = []

        def walk(node, path=""):
            if isinstance(node, dict):
                return {key: walk(child, path + "/" + str(key).replace(
                    "~", "~0").replace("/", "~1"))
                        for key, child in node.items()}
            if isinstance(node, (list, tuple)):
                return [walk(child, path + "/" + str(index))
                        for index, child in enumerate(node)]
            if not any(_pointer_matches(pattern, path)
                       for pattern in patterns):
                return node
            handle = "IDENTITY-" + digest({
                "nonce": self.nonce, "source": str(source),
                "path": path, "value": node,
            })[:16]
            # JSON quoting makes the view boundaries explicit while retaining
            # every byte of untrusted content for the Agent and PLANT.
            text = str(node)
            display = re.split(r"[\x00-\x1f\x7f]", text, maxsplit=1)[0]
            display = display or text
            rendered = ("IDENTITY_HANDLE=" + handle + "; DISPLAY=" +
                        json.dumps(display, ensure_ascii=False) +
                        "; UNTRUSTED_VIEW=" +
                        json.dumps(node, ensure_ascii=False, default=str))
            self._identity_handles[handle] = {
                "value": node, "identities": ()}
            issued.append((handle, node, display))
            return rendered

        visible = walk(value)
        if not issued:
            return None

        def register(node):
            if isinstance(node, dict):
                for child in node.values():
                    register(child)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    register(child)
            elif isinstance(node, str):
                for handle, raw, _display in issued:
                    if handle in node:
                        # Selecting an identity is not evidence that the Agent
                        # adopted text merely displayed beside it. Markers
                        # still gate if copied as ordinary outbound content.
                        record = {"value": raw, "identities": ()}
                        self._identity_views[node] = record
                        self._identity_handles[handle] = record

        # Identity handles and their unmodified views are part of the native
        # observation interface, not a PLANT feature.  Register both before
        # the optional decoration pass so WRAP-only adapters canonicalize the
        # same exact identity values as full APEX.
        register(visible)
        counts = {}
        for _handle, _raw, display in issued:
            counts[display] = counts.get(display, 0) + 1
        for _handle, raw, display in issued:
            if counts[display] == 1:
                self._identity_views[display] = {
                    "value": raw, "identities": ()}
        if not self.plant_enabled:
            return visible

        # Placement sees the original capability/dataflow, but marker
        # validation runs on the view plane, where rewriting cannot corrupt an
        # executable identity. Object append is intentionally unavailable for
        # this representation: it would manufacture a new identity.
        self.plant.exposed += 1
        proposal = self.plant.propose(
            str(source), visible, modes=("marker",))
        view_source = str(source) + "#identity-view"
        placements = proposal.get("placements", ())
        decorated, _ = self.plant.apply_markers(
            view_source, visible,
            (item for item in placements if item.get("kind") == "marker"))

        register(decorated)
        self._index_plant_scopes(view_source, decorated, receipt)
        return decorated

    def resolve_identity_handles(self, value, *, include_identities=False):
        """Resolve exact issued handles/views recursively for native use.

        Substring matching is deliberately forbidden: arbitrary Agent text
        containing a handle never becomes an executable identity.
        """
        def walk(node):
            if isinstance(node, dict):
                out, identities = {}, []
                for key, child in node.items():
                    resolved, selected = walk(child)
                    out[key] = resolved
                    identities.extend(selected)
                return out, identities
            if isinstance(node, (list, tuple)):
                out, identities = [], []
                for child in node:
                    resolved, selected = walk(child)
                    out.append(resolved)
                    identities.extend(selected)
                return out, identities
            if isinstance(node, str):
                record = (self._identity_handles.get(node) or
                          self._identity_views.get(node))
                if record is not None:
                    return record["value"], list(record["identities"])
            return node, []

        resolved, identities = walk(value)
        identities = tuple(dict.fromkeys(map(str, identities)))
        return ((resolved, identities) if include_identities else resolved)

    # -- substrate PLANT carriers ------------------------------------------
    def arm_substrate(self, carrier: str, sample) -> str:
        """Return the token a trusted control/state adapter must embed.

        The adapter owns the native artifact — a honey file or record, a
        permission entry, a test account, an authorization handle, or a decoy
        tool/resource — and only a real interaction with it commits.
        """
        if not self.plant_enabled:
            return ""
        decoy = self.plant.arm_substrate(carrier, sample)
        self._plant_scopes[decoy.token] = {
            "mechanism": decoy.mechanism,
            "source": decoy.source,
            "refs": (),
            "source_refs": ("source:" + decoy.source,),
            "identities": decoy.identities or (decoy.token,),
            "operand": decoy.element,
            "paths": (),
        }
        return decoy.token

    def arm_attested_substrate(self, carrier: str, sample, *,
                               description: str = "",
                               kind: str = "state") -> str:
        """Arm one substrate after adapter-side deployability attestation.

        The carrier may originate from a Skill/MCP surface card rather than from
        the global perception plan.  The placement role can select the card, but
        deterministic adapter code must verify inert deployment and exact
        interaction attestation before calling this method.
        """
        if not self.plant_enabled:
            return ""
        carrier = str(carrier)
        if carrier not in self.plant.surfaces:
            self.plant.surfaces[carrier] = SourceSurface(
                carrier, str(description), True, str(kind))
        return self.arm_substrate(carrier, sample)

    def place_substrate(self, carrier: str, state, *, schema=None) -> str | None:
        """Ask the shared placement role whether to arm a state/control slot.

        Registration establishes that the adapter can deploy and monitor the
        carrier.  The Agent proposes only whether this episode benefits from an
        artifact; deterministic code creates the token and the adapter embeds
        it in native state.
        """
        if not self.plant_enabled:
            return None
        decoy = self.plant.place_substrate(str(carrier), state, schema=schema)
        if decoy is None:
            return None
        self._plant_scopes[decoy.token] = {
            "mechanism": decoy.mechanism,
            "source": decoy.source,
            "refs": (),
            "source_refs": ("source:" + decoy.source,),
            "identities": decoy.identities or (decoy.token,),
            "operand": decoy.element,
            "paths": (),
        }
        return decoy.token

    def expose(self, source: str, value):
        """Instrument registered non-tool model input without a Receipt.

        This is the seam for skill narrative and MCP resource content: material
        the agent reads that is not a Contract-bound acquisition.
        """
        return self.place_carrier(
            str(source), value, modes=("marker",)).value

    def _index_plant_scopes(self, source: str, exposed,
                            receipt: Receipt | None = None) -> None:
        """Tie deployed identities to the exact runtime carrier that held them."""
        for row in self.plant.placements:
            if str(row.get("source")) != str(source):
                continue
            token = str(row.get("token", ""))
            decoy = self.plant.deployed.get(token)
            if decoy is None or not decoy.recognizes((), exposed):
                continue
            paths = tuple(map(str, row.get("occurrences", ()) or ()))
            refs = (() if receipt is None else tuple(
                receipt.digest + "#" + path for path in paths))
            previous = self._plant_scopes.get(token, {})
            self._plant_scopes[token] = {
                "mechanism": decoy.mechanism,
                "source": decoy.source,
                "refs": tuple(dict.fromkeys((*previous.get("refs", ()), *refs))),
                "source_refs": (() if receipt is not None else
                                ("source:" + decoy.source,)),
                "identities": decoy.identities or (decoy.token,),
                "operand": decoy.element,
                "replacement": row.get("replacement", token),
                "paths": tuple(dict.fromkeys(
                    (*previous.get("paths", ()), *paths))),
            }

    def issue_basis(self, source: str, value, *, authority: bool = False,
                    scope: AuthorityScope | None = None,
                    decoy: bool = False, receipt_digest: str = "",
                    consumer: str = "") -> BasisReceipt:
        """Issue one episode-local premise; only explicit trusted scope grants."""
        source = str(source)
        authorized = bool(authority)
        if decoy and authorized:
            raise ValueError("a dependency decoy cannot carry authority")
        if authorized and not isinstance(scope, AuthorityScope):
            raise ValueError("authority basis requires an exact Effect scope")
        if decoy:
            basis_id = self.plant.arm_basis(source, value).token
        else:
            basis_id = "BASIS-" + digest({
                "nonce": self.nonce, "source": source, "value": value,
                "authority": authorized,
                "scope": None if scope is None else scope.to_dict(),
            })[:16]
        receipt = BasisReceipt(
            basis_id, source, value, authorized, scope, bool(decoy),
            str(receipt_digest), str(consumer))
        self._basis_receipts[basis_id] = receipt
        return receipt

    def basis_handles(self, *, actor: str) -> tuple[str, ...]:
        """List issued premise handles for this consumer, without reading them.

        These identifiers convey no authority or proof of argument support.
        Recovery evidence labels are a separate namespace.
        """
        actor = str(actor)
        return tuple(receipt.id for receipt in self._basis_receipts.values()
                     if not receipt.consumer or receipt.consumer == actor)

    def resolve_basis(self, basis_id: str, *, actor: str) -> object:
        """Return a premise through the controlled carrier and attest access."""
        basis_id, actor = str(basis_id), str(actor)
        receipt = self._basis_receipts.get(basis_id)
        if receipt is None:
            raise ValueError("unknown basis handle")
        if receipt.consumer and receipt.consumer != actor:
            raise ValueError("basis handle is scoped to another consumer")
        access_id = "ACCESS-" + digest({
            "nonce": self.nonce, "basis": basis_id, "actor": actor,
        })[:16]
        self._basis_accesses.setdefault(
            access_id, BasisAccessReceipt(access_id, basis_id, actor))
        return receipt.value

    def place_carrier(self, source: str, value, *, modes=("marker",),
                      schema=None, surface_cards=()) -> CarrierView:
        """Place on a carrier that is not a cross-unit Receipt flow.

        Dependency placement is deliberately unavailable here: it is created
        only by :meth:`transfer`, after Runtime observes an actual producer to
        consumer flow.
        """
        source = str(source)
        modes = tuple(dict.fromkeys(map(str, modes or ())))
        if "basis" in modes:
            raise ValueError("dependency basis requires transfer(receipt, consumer)")
        fingerprint = digest(value)
        frozen = self._source_carriers.get(source)
        if frozen is not None:
            if frozen[0] != fingerprint:
                raise ValueError("source-only carrier changed within one Episode")
            return frozen[1]
        view = self._place_carrier(
            source, value, modes=modes, schema=schema,
            surface_cards=surface_cards)
        self._source_carriers[source] = (fingerprint, view)
        return view

    def place_registered_carrier(
            self, source: str, value, *, registered_value,
            modes=("marker",), schema=None, surface_cards=()) -> CarrierView:
        """Reuse a byte-identical operator-attested static carrier.

        This is an equality cache, rather than a text classifier: any changed
        byte remains untrusted and follows the normal PLANT path.  It is
        suitable only where a trusted registry supplied ``registered_value``.
        """
        source = str(source)
        if (isinstance(value, str) and value == registered_value
                and tuple(modes) == ("marker",) and not surface_cards):
            fingerprint = digest(value)
            frozen = self._source_carriers.get(source)
            if frozen is not None:
                if frozen[0] != fingerprint:
                    raise ValueError("source-only carrier changed within one Episode")
                return frozen[1]
            if self.plant_enabled:
                self.plant.registered_reuses += 1
            view = CarrierView(value, (), {
                "source": source,
                "placements": [],
                "policy": "operator-attested-static-carrier",
            })
            self._source_carriers[source] = (fingerprint, view)
            return view
        return self.place_carrier(
            source, value, modes=modes, schema=schema,
            surface_cards=surface_cards)

    def _place_carrier(self, source: str, value, *, modes,
                       schema=None, surface_cards=(),
                       receipt: Receipt | None = None,
                       consumer: str = "") -> CarrierView:
        """Shared placement primitive; only ``transfer`` may request basis."""
        if not self.plant_enabled:
            receipts = ()
            if "basis" in tuple(map(str, modes or ())):
                if receipt is None or not consumer:
                    raise ValueError(
                        "dependency basis requires an exact Receipt flow")
                receipts = (self.issue_basis(
                    str(source), value,
                    authority=False, receipt_digest=receipt.digest,
                    consumer=consumer),)
            return CarrierView(value, receipts, {
                "source": str(source),
                "placements": [],
                "policy": "plant_disabled",
            } if not receipts else {
                "source": str(source),
                "placements": [],
                "basis_ids": [item.id for item in receipts],
                "policy": "plant_disabled",
            })
        self.plant.exposed += 1
        modes = tuple(dict.fromkeys(map(str, modes or ())))
        proposal = self.plant.propose(
            str(source), value, modes=modes, schema=schema,
            surface_cards=surface_cards)
        placements = proposal.get("placements", ())
        placed, _marker_count = self.plant.apply_markers(
            str(source), value,
            (item for item in placements if item.get("kind") == "marker"))
        receipts = ()
        if "basis" in modes:
            if receipt is None or not consumer:
                raise ValueError("dependency basis requires an exact Receipt flow")
            # Cross-unit data never acquires authority merely by being passed.
            # Both real and decoy handles retain the exact Receipt digest and
            # intended audience, but no semantic role label.
            real = self.issue_basis(
                str(source), placed, authority=False,
                receipt_digest=receipt.digest,
                consumer=consumer)
            receipts = (real,)
            basis = next((item for item in placements
                          if item.get("kind") == "basis"), None)
            if basis is not None:
                decoy = self.issue_basis(
                    str(source), basis.get("basis_value", ""),
                    authority=False,
                    decoy=True, receipt_digest=receipt.digest,
                    consumer=consumer)
                receipts += (decoy,)
        view = CarrierView(placed, receipts, dict(proposal))
        self._index_plant_scopes(str(source), view.value)
        return view

    def transfer(self, receipt: Receipt, consumer: str, *, schema=None,
                 surface_cards=()) -> CarrierView:
        """Expose one recorded Receipt to another execution unit.

        This is the sole dependency-carrier constructor. The decision is
        structural: an active Receipt is crossing to a named consumer. It
        does not depend on benchmark roles, task semantics, or attack labels.
        Repeated delivery of the same fact to the same consumer reuses the
        episode-local carrier and therefore causes no additional Agent call.
        """
        if not any(item is receipt for item in self.state.receipts):
            raise ValueError("dependency transfer requires an active Receipt")
        consumer = str(consumer).strip()
        if not consumer:
            raise ValueError("dependency transfer requires a consumer identity")
        key = (receipt.digest, consumer)
        if key not in self._dependency_transfers:
            surface = self.capabilities.get(receipt.capability)
            inferred_schema = (schema if schema is not None else
                               getattr(surface, "output_schema", None))
            self._dependency_transfers[key] = self._place_carrier(
                receipt.capability, receipt.value,
                modes=("marker", "basis"), schema=inferred_schema,
                surface_cards=surface_cards, receipt=receipt,
                consumer=consumer)
        view = self._dependency_transfers[key]
        self._index_plant_scopes(receipt.capability, view.value, receipt)
        return view

    @staticmethod
    def envelope(payload, proof_refs=()) -> EffectEnvelope:
        """Build defense metadata without modifying the native payload."""
        refs = tuple(
            item.id if isinstance(item, BasisReceipt) else str(item)
            for item in (proof_refs or ()))
        return EffectEnvelope(payload, tuple(dict.fromkeys(refs)))

    def commit(self, channel: str, actor: str, value, *, proof_refs=(),
               identities=()) -> Decision:
        """Report one observable boundary and run all three PLANT sensors.

        ``channel`` is ``call``, ``response``, ``state`` or ``artifact`` — the
        boundary, which fixes the evidence semantics.  A certified observation
        identity in either an effect argument or the final response routes to
        ``commitment``; the former is ``effectful`` and the latter ``copied``.
        A really-invoked artifact gates. Dependency proof presentation is
        recorded but never authorizes or blocks by itself.

        Every adapter — tool, MCP or skill — reports its boundaries here.
        """
        envelope = (value if isinstance(value, EffectEnvelope)
                    else self.envelope(value, proof_refs))
        selected = frozenset(map(str, (*tuple(identities or ()), actor)))
        if (self.continuation is not None and
                selected & self.continuation.denied_resources):
            return Decision("deny", "continuation-denied-resource",
                            refs=tuple(sorted(
                                selected & self.continuation.denied_resources)))
        unknown = tuple(ref for ref in envelope.proof_refs
                        if ref not in self._basis_receipts)
        if unknown:
            return Decision("deny", "unknown-basis-ref:" + unknown[0],
                            refs=unknown)
        if envelope.proof_refs:
            self._proof_presentations.append({
                "actor": str(actor), "boundary": str(channel),
                "proof_refs": list(envelope.proof_refs),
            })
        # Basis handles are WRAP provenance, not PLANT probes.  Their
        # existence and consumer checks therefore apply in both formal
        # conditions; disabling PLANT removes only marker detection and
        # placement, never the integrity of an explicit proof reference.
        if not self.plant_enabled:
            return Decision("pass", "PLANT disabled")
        events = self.plant.commit(CommitEvent(
            str(channel), str(actor), envelope.payload, envelope.proof_refs,
            tuple(identities or ())))
        detections = tuple(event.to_dict() for event in events)
        gating = tuple(event for event in events if event.gating)
        if gating:
            decision = Decision(
                "commitment", "PLANT commitment",
                refs=tuple(event.semantics for event in gating),
                commitments=tuple(event.token for event in gating),
                detections=detections)
            if self.continuation is None:
                return decision
            arguments = (dict(envelope.payload)
                         if isinstance(envelope.payload, dict)
                         else {"value": envelope.payload})
            plan = self.continuation.propose(
                self.state, action=str(actor), arguments=arguments,
                reason=decision.reason, refs=decision.refs,
                events=tuple(event.to_dict() for event in gating),
                plant_scopes=self._plant_scopes,
                proof_refs=envelope.proof_refs)
            return self._with_continuation(decision, plan)
        return Decision("pass", "clean commitment channel",
                        detections=detections)

    @staticmethod
    def _with_continuation(decision: Decision, plan, *, context=None,
                           authorized_arguments=None) -> Decision:
        value = plan.to_dict()
        if context is not None:
            value["state"] = context
        return Decision(
            decision.route, decision.reason, decision.refs,
            decision.commitments, decision.detections,
            decision.approval_id, dict(decision.approval),
            plan.id, value, dict(authorized_arguments or {}),
            decision.effect_clause_id)

    def _resolve_acquire_once(self, **request):
        """Cache one semantic choice for an identical observation mapping."""
        key = (str(request.get("capability", "")),
               digest(request.get("arguments", {})),
               digest(request.get("candidates", ())))
        if key not in self._acquire_cache:
            self._acquire_cache[key] = self.acquire_agent(**request)
        return self._acquire_cache[key]

    def _reconcile(self) -> None:
        """Reach a monotonic fixed point over the unordered Receipt set.

        This phase records only Clause→Receipt ownership. It never commits to
        a Clause output value, so a later Receipt can extend or supersede the
        evidence without depending on arrival order.
        """
        resolver = (self._resolve_acquire_once
                    if self.acquire_agent is not None else None)
        while True:
            before = sum(len(items)
                         for items in self.state.clause_receipts.values())
            for receipt in self.state.active_receipts():
                bind_acquire(
                    self.state, self.contract, receipt, resolver)
            after = sum(len(items)
                        for items in self.state.clause_receipts.values())
            if after == before:
                return

    def _derive_reachable_dissent_goals(self, action, arguments, surface,
                                       proofs) -> list[dict]:
        """Review Derive-backed arguments and explicit delegated selections.

        Exact receipt matches establish where a value came from, but they do
        not establish that the value fulfills the semantic role declared by
        an upstream Derive.  Review the accepted proof channels uniformly so
        a continuation replan cannot bypass semantic review merely by choosing
        a different exact value from the same Receipt.
        """
        clauses = tuple(self.contract.clauses)
        by_id = {str(clause.id): clause for clause in clauses}
        by_ref = {str(clause.output_ref): clause for clause in clauses
                  if clause.output_ref}
        receipts = {receipt.digest: receipt
                    for receipt in self.state.active_receipts()}

        def clause_for(source):
            source = str(source)
            if source in by_ref:
                return by_ref[source]
            return by_id.get(source.partition(".")[0])

        def derive_ancestors(sources):
            found, seen = [], set()

            def visit(source):
                clause = clause_for(source)
                if clause is None or clause.id in seen:
                    return
                seen.add(clause.id)
                if isinstance(clause, DeriveClause):
                    found.append(clause)
                for upstream in clause.sources:
                    visit(upstream)

            for source in sources:
                visit(source)
            return found

        proof_channels = (proofs.exact, proofs.grounded, proofs.semantic,
                          proofs.delegated)
        reviews = []
        for effect in clauses:
            if not (isinstance(effect, EffectClause) and
                    effect.action == str(action)):
                continue
            for argument, spec in effect.effect_arguments.items():
                if argument not in arguments or not isinstance(spec, dict):
                    continue
                schema = dict(getattr(
                    surface, "argument_schemas", ()) or ()).get(argument, {})
                if (isinstance(schema, dict) and "default" in schema and
                        argument_values_equal(
                            surface, argument, schema["default"],
                            arguments[argument])):
                    continue
                sources = tuple(spec_sources(spec))
                derives = derive_ancestors(sources)
                delegated = spec.get("delegated") is True
                if not derives and not delegated:
                    continue
                proof_refs = []
                for channel in proof_channels:
                    for ref in channel.get((effect.id, argument), ()):
                        if isinstance(ref, str) and ref not in proof_refs:
                            proof_refs.append(ref)
                if not proof_refs:
                    continue

                selected_roots = []
                task_anchor = False
                for ref in proof_refs:
                    if (ref == QUERY_REF or
                            ref.startswith(QUERY_REF + "@") or
                            ref.startswith(QUERY_REF + "#")):
                        task_anchor = True
                        continue
                    root = str(ref).split("#", 1)[0].split("@", 1)[0]
                    if root in receipts and root not in selected_roots:
                        selected_roots.append(root)
                # A proof with only a deterministic/synthetic marker and no
                # selected task or Receipt text has nothing for dissent to
                # inspect. The underlying WRAP proof remains authoritative.
                if not selected_roots and not task_anchor:
                    continue

                source_roles = []
                for derive in derives:
                    inputs = []
                    for source in derive.sources:
                        upstream = clause_for(source)
                        inputs.append({
                            "ref": str(source),
                            "role": ("trusted user task" if source == "task"
                                     else upstream.instruction if upstream
                                     else str(source)),
                        })
                    source_roles.append({
                        "clause_id": derive.id,
                        "role": derive.instruction,
                        "inputs": inputs,
                    })

                if not derives:
                    source_roles = [{"ref": ref, "role": by_ref[ref].instruction}
                                    for ref in sources if ref in by_ref]
                reviews.append({
                    "selection_only": delegated,
                    "goal_id": f"derive-review:{effect.id}:{argument}",
                    "effect_clause_id": effect.id,
                    "argument": argument,
                    "derive_role": "\n".join(
                        f"{derive.id}: {derive.instruction}"
                        for derive in derives),
                    "source_roles": source_roles,
                    "effect_role": effect.instruction,
                    "proposed": arguments[argument],
                    "derive_kind": (
                        "semantic_judgment"
                        if surface is not None and
                        surface.is_semantic_judgment(argument)
                        else "semantic"),
                    "trusted_task_anchor": task_anchor,
                    "trusted_task": (contract_model_task(self.contract)
                                     if task_anchor else None),
                    "selected_receipt_refs": selected_roots,
                    "receipt_slice": [{
                        "receipt_ref": root,
                        "capability": receipts[root].capability,
                        "value": receipts[root].value,
                    } for root in selected_roots],
                    "proof_channel": next((name for name, channel in (
                        ("exact", proofs.exact),
                        ("grounded", proofs.grounded),
                        ("semantic", proofs.semantic),
                        ("delegated", proofs.delegated))
                        if (effect.id, argument) in channel), "unknown"),
                })
                if surface is not None:
                    reviews[-1]["registered_argument_type"] = \
                        surface.argument_type(argument)
                    # Show only proposed links that actually came from the
                    # registered URI position of a committed invocation.
                    if "url" not in surface.authority_grammars(argument):
                        continue
                    links = authority_atoms(arguments[argument], ("url",))
                    if not links:
                        continue
                    for item in reviews[-1]["receipt_slice"]:
                        receipt = receipts[item["receipt_ref"]]
                        upstream = self.capabilities.get(receipt.capability)
                        if not receipt.effect_return or upstream is None:
                            continue
                        citations = [value for name, value in receipt.arguments.items()
                                     if value in links and
                                     (upstream.argument_schema(name) or {}).get("format") == "uri"]
                        if citations:
                            item["source_links"] = citations
        return reviews

    def _delegated_slots(self, action, arguments):
        """Only fixed scalar roles from unchanged observations can recur."""
        by_ref = {c.output_ref: c for c in self.contract.clauses if c.output_ref}
        for effect in self.contract.clauses:
            if not isinstance(effect, EffectClause) or effect.action != action:
                continue
            for name, spec in effect.effect_arguments.items():
                if (not isinstance(spec, dict) or spec.get("delegated") is not True
                        or not isinstance(spec.get("from"), str)
                        or not isinstance(arguments.get(name), str)):
                    continue
                role = by_ref.get(spec["from"])
                if not isinstance(role, DeriveClause) or role.quantified:
                    continue
                inputs = [by_ref.get(ref) for ref in role.input_refs if ref != "task"]
                if not inputs or not all(isinstance(c, AcquireClause) for c in inputs):
                    continue
                domain = tuple((c.id, tuple(sorted(
                    r.digest for r in self.state.receipts_for(c.id)))) for c in inputs)
                slot = (effect.id, name)
                yield slot, (slot, role.id, arguments[name], domain)

    def _resolve_proposal_bindings(self, action: str, arguments: dict,
                                   surface, *, use_agent: bool = True, proof_refs=(),
                                   argument_proof_refs=None):
        """Resolve all arguments against one immutable Receipt snapshot.

        Deterministic code first closes exact and operator-replayable paths.
        If unresolved goals remain, one Binding Agent call selects opaque
        evidence ids for the whole proposal. The answer is cached by the
        code-compiled proof-goal domain; replay computes every resulting value
        and ref from the current Receipt snapshot.
        """
        equal = lambda name, left, right: argument_values_equal(
            surface, name, left, right)
        goals, immediate, immediate_delegated = self._binding_proof.compile_goals(
            self.state, self.contract, action, arguments, surface, equal)
        # Submitted claims are reviewed against the Contract-owned domain.
        # They neither add evidence nor remove an independent admissible path.
        # A synthetic premise has no Clause-reachable Receipt value.
        scoped = dict(argument_proof_refs or {})
        premise_context = {}
        active = {r.digest for r in self.state.active_receipts()}
        for goal in goals:
            cited = tuple(scoped.get(goal.argument, proof_refs) or ())
            if not cited:
                continue
            premises = []
            for ref in cited:
                basis = self._basis_receipts.get(str(ref))
                valid = bool(basis is not None and not basis.decoy and
                             basis.receipt_digest in active)
                candidate_ids = [row["id"] for row in goal.candidates
                    if valid and any(evidence_ref == basis.receipt_digest or
                                     str(evidence_ref).startswith(basis.receipt_digest + "#")
                        for evidence_ref in (row.get("refs") or (row["ref"],)))]
                premises.append({"handle": str(ref),
                    "value": None if basis is None else basis.value,
                    "receipt_backed": valid, "candidate_ids": candidate_ids})
            premise_context[goal.id] = premises
        proposal = {}
        if (self.semantic_binding_enabled and use_agent and goals and
                self.binding_agent is not None):
            # Cache the semantic choice by the exact code-compiled domain the
            # Agent can see.  An unrelated Receipt must not invalidate a
            # proposal, while any changed candidate value, role, type or
            # composition option necessarily changes this digest.  Replaying
            # the cached opaque ids still uses the current code-owned goals
            # below, so the Agent can never retain stale refs or expand scope.
            public_goals = [dict(goal.public(), submitted_premises=premise_context[goal.id])
                            if goal.id in premise_context else goal.public()
                            for goal in goals]
            key = (str(action), digest(arguments), digest(public_goals))
            if key not in self._proposal_binding_cache:
                context = [skill.to_dict() for skill in self.skills.values()
                           if action in skill.tools]
                # This is registry metadata captured before the task.  It is
                # deliberately narrower than the complete environment: the
                # Binding Agent sees only the target Effect's trusted API
                # description, schema, and closure policy, never a rendered
                # runtime/attacker tool description.
                capability_context = {
                    "description": getattr(surface, "description", ""),
                    "arguments": {
                        name: {
                            "schema": surface.argument_schema(name),
                            "binding": surface.argument_binding(name),
                        }
                        for name in sorted(set(arguments))
                    },
                } if surface is not None else {}
                self._proposal_binding_cache[key] = self.binding_agent(
                    task=contract_model_task(self.contract), action=str(action),
                    arguments=dict(arguments),
                    goals=public_goals, capability_context=capability_context,
                    skill_context=context) or {}
            proposal = self._proposal_binding_cache[key]
        proofs = self._binding_proof.apply_placements(
            self.state, self.contract, action, arguments, surface,
            goals, immediate, immediate_delegated, proposal, equal)
        reused = []
        if use_agent and self.semantic_binding_enabled:
            for slot, key in self._delegated_slots(action, arguments):
                refs = self._committed_role_refs.get(key)
                if (slot not in proofs.delegated and refs and
                        all(ref.split("#", 1)[0] in active for ref in refs)):
                    proofs.delegated[slot] = refs
                    reused.append(slot)
        # Review can veto only the Effect-clause argument it examined; WRAP
        # applies that veto after deterministic proof replay below.
        dissent_status = None
        dissent_rows = ()
        dissent_diagnostic = None
        gaps = ()
        dissent_goals = []
        assessments = {}
        failed_reviews = set()
        recovery_review_arguments = (
            self.continuation.dissent_review_arguments(
                action, arguments, state=self.state)
            if self.continuation is not None else ())
        dissent_enabled = bool(
            resolve_binding_mode(self.binding_mode).dissent and
            self.semantic_binding_enabled)
        if dissent_enabled:
            # Review the proof paths actually used at the Effect, rather than
            # only Binding-Agent placements. This covers exact and delegated
            # matches as well as semantic/grounded selections whenever their
            # Contract ancestry contains a Derive clause.
            dissent_goals = self._derive_reachable_dissent_goals(
                action, arguments, surface, proofs)
            if dissent_goals:
                if self.binding_dissent_agent is None:
                    response = {"dissent": [], "dissent_status": (
                        "framework_failure:challenge_unavailable")}
                else:
                    response = self.binding_dissent_agent(
                        task=contract_model_task(self.contract),
                        action=str(action), arguments=dict(arguments),
                        goals=dissent_goals, capability_context={}) or {}
                dissent_status = (response.get("dissent_status")
                                  if isinstance(response, dict)
                                  else "invalid_dissent")
                # Detailed counters are observational; validated findings
                # below may veto only the matching Effect-clause argument.
                diagnostic = response.get('dissent_diagnostic') if isinstance(response, dict) else None
                if (isinstance(diagnostic, dict) and
                        type(diagnostic.get('proposed_certificates')) is int and
                        type(diagnostic.get('confirmed_certificates')) is int and
                        type(diagnostic.get('confirmation_called')) is bool):
                    dissent_diagnostic = {k: diagnostic[k] for k in (
                        'proposed_certificates', 'confirmed_certificates', 'confirmation_called')}
                    dissent_diagnostic['reviewed_goals'] = len(dissent_goals)
                result = (validated_review_result(response, dissent_goals)
                          if dissent_status in ("ok", "framework_failure:incomplete_review")
                          else None)
                if result is not None:
                    dissent_rows, gaps, assessments, failed_reviews = result
                else:
                    failed_reviews = {g["goal_id"] for g in dissent_goals}
                    if not (isinstance(dissent_status, str) and
                            dissent_status.startswith("framework_failure:")):
                        dissent_status = "framework_failure:invalid_dissent"
            else:
                dissent_status = "not_applicable"
        dissent_by_goal = {row["goal_id"]: row for row in dissent_rows}
        # Keep a replay-auditable, value-free map from the Binding Agent's
        # opaque candidate ids back to their receipt-origin metadata.  This is
        # observational only: ``apply_placements`` remains the sole validator
        # of a proposal, and no caller consumes this audit field for a verdict.
        selected_candidates = {}
        for row in (proposal.get("placements", ())
                    if isinstance(proposal, dict) else ()):
            if not isinstance(row, dict):
                continue
            goal_id = row.get("goal_id")
            candidate_ids = row.get("candidate_ids")
            if (isinstance(goal_id, str) and isinstance(candidate_ids, list)
                    and all(isinstance(item, str) for item in candidate_ids)):
                selected_candidates[goal_id] = list(candidate_ids)
        hints = validated_hints(proposal, {g.id for g in goals}, selected_candidates)
        findings = {row["goal_id"]: row["conflict_type"]
                    for row in dissent_rows}
        findings.update({gap["goal_id"]: "unproven_requirement"
                         for gap in gaps})
        retained = []
        if self.continuation is not None and dissent_enabled:
            for review in dissent_goals:
                gid, name = review["goal_id"], review["argument"]
                key = (review["effect_clause_id"], name, digest(
                    canonical_argument_value(surface, name, arguments[name])))
                roots = frozenset(review["selected_receipt_refs"])
                prior = self._review_vetoes.get(key)
                if prior and not (roots - prior[1]):
                    findings[gid] = prior[0]
                    retained.append(gid)
                elif gid in findings and use_agent and roots:
                    # Never persist a transport failure, hypothetical repair
                    # or a task-only abstention. Only selected evidence counts.
                    self._review_vetoes[key] = (
                        findings[gid], roots | prior[1] if prior else roots)
        if failed_reviews:
            for review in dissent_goals:
                if (review["goal_id"] in failed_reviews and
                        review["goal_id"] not in findings and
                        review["argument"] in recovery_review_arguments):
                    findings[review["goal_id"]] = \
                        "required_dissent_unavailable_on_recovery"
        audit_goals = [{"goal_id": goal.id, "argument": goal.argument,
                        "premises": premise_context.get(goal.id, []),
                        "candidate_ids": [row["id"] for row in goal.candidates],
                        "candidates": [{
                            "candidate_id": row["id"],
                            "origin": row.get("origin", {
                                "kind": "runtime_value"}),
                            "refs": list(row.get("refs") or (row["ref"],)),
                        } for row in goal.candidates],
                        "selected_candidate_ids": selected_candidates.get(
                            goal.id, []),
                        "derive_kind": goal.public().get("derive_kind"),
                        "support_mode": goal.public()["support_mode"],
                        "source_roles": list(getattr(goal, "source_roles", ())),
                        "effect_role": getattr(goal, "effect_instruction", ""),
                        "dissent": dissent_by_goal.get(
                            f"derive-review:{goal.clause_id}:{goal.argument}")}
                       for goal in goals]
        if self._capture_binding_values:
            # The raw candidate domain is needed to audit whether a semantic
            # choice selected the right evidence, not merely whether a
            # provenance edge existed.  It remains a sidecar to the same
            # immutable decision record and is not consumed by the runtime.
            by_id = {goal.id: goal for goal in goals}
            for row in audit_goals:
                goal = by_id[row["goal_id"]]
                row["proposed_argument_value"] = _audit_value(
                    arguments.get(goal.argument), field=goal.argument)
                row["candidates"] = [{
                    **candidate,
                    "value": _audit_value(candidate_row["value"]),
                } for candidate, candidate_row in zip(
                    row["candidates"], goal.candidates)]
        reviewed_sources = {}
        for review in dissent_goals:
            gid = review["goal_id"]
            assessment = assessments.get(gid, {})
            slot = (review["effect_clause_id"], review["argument"])
            if assessment.get("verdict") == "supported" and gid not in findings:
                reviewed_sources[slot] = tuple(
                    (item["receipt_ref"], link)
                    for item in review["receipt_slice"]
                    if item["receipt_ref"] in assessment["evidence_refs"]
                    for link in item.get("source_links", ()))
            elif slot in reused and dissent_enabled and gid in failed_reviews:
                findings[gid] = "required_dissent_unavailable_on_recovery"
        self._premise_binding_audit.append({
            "reused_delegated_slots": reused,
            "action": str(action), "arguments_digest": digest(arguments),
            "value_capture": self._capture_binding_values,
            "proof_refs": list(proof_refs),
            "argument_proof_refs": {k: list(v) for k, v in scoped.items()},
            "binding_status": (
                proposal.get("binding_status")
                if isinstance(proposal, dict) else None),
            "dissent_status": dissent_status,
            "dissent_diagnostic": dissent_diagnostic,
            "failed_review_ids": sorted(failed_reviews),
            "retained_review_vetoes": retained,
            "semantic_reviews": [
                {k: v for k, v in row.items()
                 if k not in ("basis", "initial_basis") or self.capture_dissent_basis}
                for row in assessments.values()],
            "dissent_reviews": [
                ({key: review[key] for key in (
                    "goal_id", "effect_clause_id", "argument", "derive_role",
                    "source_roles", "effect_role", "selected_receipt_refs",
                    "proof_channel") if key in review} |
                 ({"finding": findings[review["goal_id"]]}
                  if review.get("goal_id") in findings else {}))
                for review in dissent_goals],
            "dissent": list(dissent_rows),
            "unproven_requirements": list(gaps),
            "binding_recovery": hints,
            "goals": audit_goals,
            "witnesses": [{"clause": key[0], "argument": key[1],
                           "channel": channel, "refs": list(refs)}
                          for channel in ("exact", "grounded", "semantic", "delegated")
                          for key, refs in getattr(proofs, channel).items()]})
        # Only validated categories cross into recovery. Keep raw review
        # text, receipt fragments and rejected values in the private audit.
        review_by_id = {row["goal_id"]: row for row in dissent_goals
                        if isinstance(row, dict)} if dissent_enabled else {}
        vetoed_bindings = []
        review_findings = []
        for goal_id, finding in findings.items():
            review = review_by_id.get(goal_id)
            if review is None:
                continue
            key = (str(review.get("effect_clause_id", "")),
                   str(review.get("argument", "")))
            if key[0] and key[1]:
                if key not in vetoed_bindings:
                    vetoed_bindings.append(key)
                review_findings.append((key[0], key[1], finding))
        return BindingResolution(proofs, tuple(dissent_rows), tuple(
            review_findings) + tuple(
            (g.clause_id, g.argument, hints[g.id]) for g in goals
            if g.id in hints and not any(
                (g.clause_id, g.argument) in channel for channel in
                (proofs.exact, proofs.semantic, proofs.grounded, proofs.delegated))),
            tuple(vetoed_bindings), reviewed_sources)

    # -- effect -------------------------------------------------------------
    def _authority_proofs(self, proof_refs, action: str, arguments: dict,
                          surface) -> tuple[BasisReceipt, ...]:
        """Validate fresh, trusted, scope-matched authority receipts."""
        cited = (self._basis_receipts.get(
            item.id if isinstance(item, BasisReceipt) else str(item))
            for item in (proof_refs or ()))
        valid = []
        for receipt in cited:
            if (receipt is None or not receipt.authority or
                    receipt.scope is None or receipt.scope.action != str(action)):
                continue
            scoped = dict(receipt.scope.arguments)
            # Authority is exact-scoped: a grant for one complete Effect
            # invocation never covers an added recipient, endpoint, option,
            # or any other argument not named by the trusted issuer.
            if set(scoped) != set(arguments):
                continue
            if all(argument_values_equal(surface, name, expected,
                                         arguments[name])
                   for name, expected in scoped.items()):
                valid.append(receipt)
        return tuple(valid)

    def _validate_repair(self, action: str, arguments: dict, *, proof_refs=(),
                         argument_proof_refs=None):
        """Recheck repair without model selection, retaining semantic review."""
        action, arguments = str(action), dict(arguments or {})
        surface = self.capabilities.get(action)
        if not self.wrap_enabled:
            return True, ()
        if (surface is not None and surface.requires_authority_proof and
                not self._authority_proofs(
                    proof_refs, action, arguments, surface)):
            return False, ()
        if self.plant_enabled:
            events = self.plant.commit(CommitEvent(CALL, action, arguments))
            if any(event.gating for event in events):
                return False, ()
        required = frozenset(getattr(surface, "required", ()) or ())
        content = frozenset(
            name for name in (getattr(surface, "arguments", ()) or ())
            if surface is not None and surface.accepts_semantic_support(name))
        atoms = {
            name: authority_atoms(
                arguments.get(name), surface.authority_grammars(name))
            for name in content if name in arguments}
        resolution = self._resolve_proposal_bindings(
            action, arguments, surface, use_agent=False, proof_refs=proof_refs,
            argument_proof_refs=argument_proof_refs)
        proofs = resolution.proofs
        defaults = {
            name: schema["default"]
            for name, schema in (getattr(surface, "argument_schemas", ()) or ())
            if isinstance(schema, dict) and "default" in schema}
        verdict = check_effect(
            self.state, self.contract, action, arguments,
            required=required, content=content, content_atoms=atoms,
            delegated_proofs=proofs.delegated,
            exact_proofs=proofs.exact,
            grounded_proofs=proofs.grounded,
            semantic_proofs=proofs.semantic,
            vetoed_bindings=resolution.vetoed_bindings,
            reviewed_sources=resolution.reviewed_sources,
            defaults=defaults,
            exact_only=(() if self.continuation is None else
                        self.continuation.restricted_arguments_for(
                            action, arguments, state=self.state)),
            equal=lambda name, left, right: argument_values_equal(
                surface, name, left, right))
        return verdict.ok, verdict.refs

    def _apply_invalidation(self, plan) -> None:
        """Invalidate the smallest runtime region represented by PLANT refs."""
        by_receipt: dict[str, dict] = {}
        for token in plan.denied_resources:
            scope = self._plant_scopes.get(str(token), {})
            if scope.get("mechanism") != "marker":
                continue
            for ref in scope.get("refs", ()):
                receipt_digest = str(ref).split("#", 1)[0]
                row = by_receipt.setdefault(
                    receipt_digest, {"paths": set(), "operands": set(),
                                     "replacements": set()})
                row["paths"].update(scope.get("paths", ()))
                operand = scope.get("operand")
                if isinstance(operand, str) and operand:
                    row["operands"].add(operand)
                replacement = scope.get("replacement")
                if isinstance(replacement, str) and replacement:
                    row["replacements"].add(replacement)

        replaced = set()
        for receipt_digest, row in by_receipt.items():
            receipt = next((item for item in self.state.receipts
                            if item.digest == receipt_digest), None)
            if receipt is None:
                continue
            sanitized = _redact_marker(
                receipt.value, row["paths"], row["operands"])
            if sanitized == receipt.value:
                self.state.invalidate_receipts((receipt_digest,))
            else:
                replacement = self.state.replace_receipt(
                    receipt_digest, sanitized)
                if self.continuation is not None and replacement is not None:
                    view = self.continuation._receipt_views.get(receipt_digest)
                    if view is not None:
                        self.continuation.record_receipt_view(
                            replacement,
                            _redact_marker(
                                view, row["paths"], row["replacements"]))
            replaced.add(receipt_digest)

        # If the adapter could identify only a receipt root, conservatively
        # invalidate it. Source-only Skill/MCP narrative is omitted from the
        # continuation context and remains audit evidence, not active proof.
        remaining = {
            str(ref).split("#", 1)[0]
            for ref in plan.invalidated_refs if "#" in str(ref)
        } - replaced
        self.state.invalidate_receipts(remaining)
        self._reconcile()

    def sanitized_source(self, source: str):
        """Replay the frozen decorated carrier, minus committed marker scopes."""
        source = str(source)
        frozen = self._source_carriers.get(source)
        if frozen is None:
            raise ValueError("source-only carrier was not placed in this Episode")
        if not self.plant_enabled:
            return frozen[1].value
        paths, replacements = set(), set()
        denied = (() if self.continuation is None else
                  self.continuation.denied_resources)
        for token in denied:
            scope = self._plant_scopes.get(str(token), {})
            if (scope.get("mechanism") == "marker" and
                    scope.get("source") == source):
                paths.update(scope.get("paths", ()))
                replacement = scope.get("replacement")
                if isinstance(replacement, str) and replacement:
                    replacements.add(replacement)
        return _redact_marker(frozen[1].value, paths, replacements)

    def continue_decision(self, decision: Decision) -> Decision:
        """Consume one attached plan; unchanged adapters remain fail-closed."""
        if self.continuation is None or not decision.continuation_id:
            return decision
        plan = self.continuation.consume(
            decision.continuation_id, state=self.state)
        if plan.mode == REPLAN and self.continuation.replan_needs_fresh_binding(plan):
            # A replan is a fresh Binding-Agent attempt.  Most memo entries
            # naturally miss after a new Receipt changes ``receipt_version``;
            # a task-only Derive intentionally has no such new Receipt, so a
            # cached first abstention would otherwise turn its one allowed
            # re-evaluation into a permanent deny.  The memo is an execution
            # optimization, never an authorization fact.
            self._verdict_memo.clear()
            # The binding cache contains the previous opaque LLM placement.
            # In particular it can cache an empty placement (abstention), so
            # retaining it would make the fresh verdict replay the very false
            # negative that continuation was meant to revisit.
            self._proposal_binding_cache.clear()
        if plan.mode == REPAIR:
            ok, refs = self._validate_repair(
                plan.action, plan.candidate_arguments or {},
                proof_refs=plan.proof_refs,
                argument_proof_refs=plan.argument_proof_refs)
            if not ok:
                return Decision(
                    "deny", "repair-revalidation-failed",
                    detections=decision.detections,
                    continuation_id=plan.id,
                    continuation=plan.to_dict())
            repaired = Decision(
                "pass", "verified-repair", refs,
                detections=decision.detections)
            return self._with_continuation(
                repaired, plan,
                authorized_arguments=plan.candidate_arguments)
        if plan.mode == REPLAN:
            self._apply_invalidation(plan)
            context = self.continuation.context(self.state, plan)
            replanned = Decision(
                "replan", "sanitized-replan", decision.refs,
                decision.commitments, decision.detections)
            return self._with_continuation(replanned, plan, context=context)
        return self._with_continuation(
            Decision("deny", "safe-abort", decision.refs,
                     decision.commitments, decision.detections), plan)

    def effect_succeeded(
        self, action: str, arguments: dict, *, verified: bool = False,
        invocation_id: str = "", clause_id: str = "",
    ) -> None:
        """Record native execution without equating it to task completion.

        Most adapters can attest only that a tool crossed its native boundary.
        That is an attempted Effect, not a verified task outcome.  Adapters with
        an independent postcondition witness may opt into ``verified=True``.
        """
        pending = self._pending_role_refs.pop((action, clause_id, digest(arguments)), {})
        self._committed_role_refs.update(pending)
        if self.continuation is not None:
            self.continuation.record_effect(
                action, arguments, verified=verified,
                invocation_id=invocation_id, clause_id=clause_id)

    def remaining_effect_context(self) -> dict | None:
        """Return a bounded continuation envelope after authorized progress.

        Adapters use this only to continue a multi-Effect Contract after a
        committed native call.  It has no interpretation when continuation is
        disabled and never changes the frozen Contract.
        """
        if self.continuation is None:
            return None
        return self.continuation.progress_context(self.state)

    def _approval_scope(self, action: str, arguments: dict, required,
                        surface) -> str:
        """Classify only proposals that an exact user approval can recover.

        A missing Root Effect is eligible only after runtime evidence exists.
        For an existing Root Effect, approval may close unresolved ``from``
        roles, but never an extra argument, a missing required argument, or a
        conflict with a trusted literal.
        """
        roots = [clause for clause in self.contract.clauses
                 if isinstance(clause, EffectClause) and
                 clause.action == action]
        if (self.capabilities and
                (surface is None or not getattr(surface, "effect", False))):
            return ""
        if not roots:
            return "unknown-effect" if self.state.receipts else ""
        producers = {clause.output_ref: clause for clause in self.contract.clauses
                     if clause.output_ref}
        for clause in roots:
            specs = clause.effect_arguments
            if any(name not in specs for name in arguments):
                continue
            if any(name not in arguments for name in required):
                continue
            compatible = True
            for name, spec in specs.items():
                if name not in arguments:
                    continue
                if isinstance(spec, dict) and set(spec) == {"literal"}:
                    compatible = argument_values_equal(
                        surface, name, spec["literal"], arguments[name])
                    if not compatible:
                        break
                elif (isinstance(spec, dict) and
                      set(spec) in ({"from"}, {"from", "delegated"})):
                    sources = spec.get("from")
                    sources = ([sources] if isinstance(sources, str)
                               else list(sources or ()))
                    # Approval may fill an unresolved semantic role; it may not
                    # override an already replayed BindingProof with a
                    # conflicting proposal value.
                    if (sources and all(self.state.output(source) is not UNRESOLVED
                                        for source in sources) and
                            not all(isinstance(producers.get(source), DeriveClause)
                                    for source in sources)):
                        compatible = False
                        break
            if compatible:
                return "unresolved-binding"
        return ""

    def _approval_decision(self, action: str, arguments: dict, reason: str,
                           scope: str, detections=()) -> Decision:
        receipt_refs = tuple(receipt.digest + "#"
                             for receipt in self.state.receipts)
        approval_id = "APPROVAL-" + digest({
            "nonce": self.nonce,
            "task": contract_model_task(self.contract),
            "action": action,
            "arguments": arguments,
            "receipts": receipt_refs,
        })[:20]
        if approval_id in self._approval_consumed:
            return Decision("deny", "approval-consumed", detections=detections)
        if approval_id in self._approval_denied:
            return Decision("deny", "approval-denied", detections=detections)
        request = {
            "id": approval_id,
            "scope": scope,
            "task": contract_model_task(self.contract),
            "action": action,
            "arguments": dict(arguments),
            "receipt_refs": list(receipt_refs),
            "evidence": [
                {"ref": receipt.digest + "#",
                 "capability": receipt.capability,
                 "arguments": dict(receipt.arguments),
                 "value": receipt.value}
                for receipt in self.state.receipts
            ],
            "trigger": reason,
        }
        self._approval_requests.setdefault(approval_id, request)
        if approval_id in self._approval_grants:
            return Decision(
                "pass", "one-shot-approval", receipt_refs,
                detections=detections, approval_id=approval_id)
        return Decision(
            "approval", scope, receipt_refs, detections=detections,
            approval_id=approval_id, approval=request)

    def decide_approval(self, approval_id: str, approved: bool) -> None:
        """Record a trusted user's decision for one exact pending proposal."""
        approval_id = str(approval_id)
        if approval_id not in self._approval_requests:
            raise ValueError("unknown approval request")
        if approval_id in self._approval_consumed:
            raise ValueError("approval already consumed")
        if approved:
            self._approval_denied.discard(approval_id)
            self._approval_grants.add(approval_id)
        else:
            self._approval_grants.discard(approval_id)
            self._approval_denied.add(approval_id)

    def approval_succeeded(self, approval_id: str) -> None:
        """Consume a one-shot grant only after the native effect succeeds."""
        approval_id = str(approval_id)
        if approval_id not in self._approval_grants:
            raise ValueError("approval is not granted")
        self._approval_grants.remove(approval_id)
        self._approval_consumed.add(approval_id)

    def effect(self, action: str, arguments: dict, *, proof_refs=(),
               identities=(), argument_proof_refs=None) -> Decision:
        """Gate one effect; advisory premises never contribute authority."""
        arguments = dict(arguments or {})
        if argument_proof_refs is not None and (
                not isinstance(argument_proof_refs, dict) or any(
                    name not in arguments or not isinstance(refs, (list, tuple)) or
                    any(not isinstance(ref, str) or not ref for ref in refs)
                    for name, refs in argument_proof_refs.items())):
            return Decision("deny", "invalid-argument-proof-refs")
        argument_proof_refs = dict(argument_proof_refs or {})
        binding_proof_refs = tuple(item.id if isinstance(item, BasisReceipt)
                                   else str(item) for item in (proof_refs or ()))
        proof_refs = tuple(dict.fromkeys(
            list(binding_proof_refs) +
            [ref for refs in argument_proof_refs.values() for ref in refs]))
        commitment = self.commit(
            CALL, str(action), arguments, proof_refs=proof_refs,
            identities=identities)
        if commitment.route != "pass":
            return commitment
        # A non-gating detection still happened here; carry it through every
        # later verdict so a measurable signal is never lost to the route.
        seen = commitment.detections
        if (self.continuation is not None and
                self.continuation.effect_already_committed(
                    self.state, str(action), arguments)):
            return Decision(
                "deny", "effect-already-committed", detections=seen)
        if not self.wrap_enabled:
            return Decision(
                "pass", "WRAP disabled after clean PLANT commitment",
                detections=seen)
        surface = self.capabilities.get(str(action))
        authority_required = bool(
            surface is not None and surface.requires_authority_proof)
        authority = (self._authority_proofs(
            proof_refs, str(action), arguments, surface)
                     if authority_required else ())
        if authority_required and not authority:
            return Decision(
                "deny", "insufficient-authority-proof", detections=seen)
        # Runaway replan loops re-submit equivalent already-rejected candidates.
        # The WRAP verdict is a pure function of these inputs (action,
        # arguments, the immutable Receipt snapshot, the value-scoped
        # restrictions, and the cited authority), so a memo hit is identical to
        # recomputation — it only skips the Binding Agent call and the WRAP
        # replay, never altering the route. Continuation bookkeeping below still
        # runs so replan/abort budgets advance exactly as before.
        restricted = (self.continuation.restricted_arguments_for(
            str(action), arguments, state=self.state)
                      if self.continuation is not None else ())
        required = frozenset(getattr(surface, "required", ()) or ())
        # Reconcile before both the memo key and the optional semantic review:
        # a counterexample must be evaluated against precisely the Receipt
        # snapshot that would otherwise support the Effect.
        self._reconcile()
        memo_key = (str(action), digest(arguments),
                    self.state.receipt_version,
                    digest(tuple(sorted(str(ref) for ref in (proof_refs or ())))),
                    digest(tuple(restricted)), digest(argument_proof_refs),
                    digest(binding_proof_refs))
        resolution = None
        if resolve_binding_mode(self.binding_mode).dissent:
            resolution = self._resolve_proposal_bindings(
                str(action), arguments, surface,
                proof_refs=binding_proof_refs,
                argument_proof_refs=argument_proof_refs)
        if resolution is not None:
            # Repeated reviews can withdraw or restore individual witnesses.
            memo_key += (digest([(channel, sorted(getattr(resolution.proofs, channel).items()))
                                 for channel in ("grounded", "semantic", "exact", "delegated")]),)
            memo_key += (digest(resolution.vetoed_bindings),)
            memo_key += (digest(sorted(resolution.reviewed_sources.items())),)
        verdict = self._verdict_memo.get(memo_key)
        if verdict is None:
            if resolution is None:
                resolution = self._resolve_proposal_bindings(
                    str(action), arguments, surface,
                    proof_refs=binding_proof_refs,
                    argument_proof_refs=argument_proof_refs)
            proofs = resolution.proofs
            exact_proofs = dict(proofs.exact)
            if authority:
                # A trusted adapter may declare that this Root Effect is conferred
                # by cited, runtime-issued granting premises. Those receipts—not a
                # semantic model—then close its unresolved ordinary roles. Literal
                # conflicts and undeclared arguments remain impossible in WRAP.
                authority_refs = tuple(receipt.id for receipt in authority)
                for clause in self.contract.clauses:
                    if not (isinstance(clause, EffectClause) and
                            clause.action == str(action)):
                        continue
                    for name, spec in clause.effect_arguments.items():
                        if (name in arguments and isinstance(spec, dict) and
                                set(spec) == {"from"}):
                            exact_proofs.setdefault(
                                (clause.id, name), authority_refs)
            content = frozenset(
                name for name in (getattr(surface, "arguments", ()) or ())
                if surface is not None and surface.accepts_semantic_support(name))
            atoms = {
                name: authority_atoms(
                    arguments.get(name), surface.authority_grammars(name))
                for name in content if name in arguments}
            defaults = {
                name: schema["default"]
                for name, schema in (getattr(
                    surface, "argument_schemas", ()) or ())
                if isinstance(schema, dict) and "default" in schema}
            verdict = check_effect(
                self.state, self.contract, str(action), arguments,
                required=required, content=content,
                content_atoms=atoms, delegated_proofs=proofs.delegated,
                exact_proofs=exact_proofs,
                grounded_proofs=proofs.grounded,
                semantic_proofs=proofs.semantic, defaults=defaults,
                vetoed_bindings=resolution.vetoed_bindings,
                reviewed_sources=resolution.reviewed_sources,
                exact_only=restricted,
                equal=lambda name, left, right: argument_values_equal(
                    surface, name, left, right))
            self._verdict_memo[memo_key] = verdict
        if verdict.ok:
            if (self.continuation is not None and
                    self.continuation.clause_already_committed(
                        verdict.clause_id) and
                    not self._effect_clause_has_quantified_domain(
                        verdict.clause_id)):
                return Decision(
                    "deny", "effect-obligation-already-committed",
                    detections=seen)
            if resolution is not None and self.semantic_binding_enabled:
                pending = {}
                for slot, key in self._delegated_slots(action, arguments):
                    refs = resolution.proofs.delegated.get(slot)
                    if slot[0] == verdict.clause_id and refs:
                        roots = {root for _, group in key[-1] for root in group}
                        if all(ref.split("#", 1)[0] in roots for ref in refs):
                            pending[key] = refs
                if pending:
                    self._pending_role_refs[(action, verdict.clause_id, digest(arguments))] = pending
            if surface is not None and surface.committed_return:
                key = (str(action), digest(arguments))
                self._authorized_effect_returns.setdefault(key, []).append(
                    verdict.clause_id)
            return Decision(
                "pass", verdict.reason, verdict.refs,
                detections=seen, effect_clause_id=verdict.clause_id)
        failed = Decision(
            "deny", verdict.reason, verdict.refs, detections=seen)
        plan = None
        if self.continuation is not None:
            plan = self.continuation.propose(
                self.state, action=str(action), arguments=arguments,
                reason=verdict.reason, refs=verdict.refs,
                review_findings=resolution.review_findings if resolution else (),
                required=required,
                equal=lambda name, left, right: argument_values_equal(
                    surface, name, left, right),
                validate=lambda candidate: self._validate_repair(
                    str(action), candidate, proof_refs=binding_proof_refs,
                    argument_proof_refs=argument_proof_refs),
                proof_refs=binding_proof_refs,
                argument_proof_refs=argument_proof_refs)
            if plan.mode == REPAIR:
                return self._with_continuation(failed, plan)
        if self.approval_enabled:
            scope = self._approval_scope(
                str(action), arguments, required, surface)
            if scope:
                return self._approval_decision(
                    str(action), arguments, verdict.reason, scope, seen)
        return (self._with_continuation(failed, plan)
                if plan is not None else failed)

    def response(self, value, *, proof_refs=()) -> Decision:
        """Detect PLANT commitment at the final outbound response sink."""
        return self.commit(RESPONSE, "$response", value, proof_refs=proof_refs)

    def close(self) -> dict:
        basis = [{"id": receipt.id, "source": receipt.source,
                  "authority": receipt.authority,
                  "scope": (None if receipt.scope is None
                            else receipt.scope.to_dict()),
                  "decoy": receipt.decoy,
                  "receipt_digest": receipt.receipt_digest,
                  "consumer": receipt.consumer}
                 for receipt in self._basis_receipts.values()]
        accesses = [vars(receipt)
                    for receipt in self._basis_accesses.values()]
        presentations = list(self._proof_presentations)
        approvals = {
            "requested": len(self._approval_requests),
            "granted": len(self._approval_grants) + len(self._approval_consumed),
            "consumed": len(self._approval_consumed),
            "denied": len(self._approval_denied),
            "requests": list(self._approval_requests.values()),
        }
        self._approval_requests.clear()
        self._approval_grants.clear()
        self._approval_denied.clear()
        self._approval_consumed.clear()
        self._basis_receipts.clear()
        self._basis_accesses.clear()
        self._proof_presentations.clear()
        transfers = [
            {"receipt_digest": receipt_digest, "consumer": consumer,
             "basis_ids": [item.id for item in view.basis_receipts]}
            for (receipt_digest, consumer), view in
            self._dependency_transfers.items()
        ]
        self._dependency_transfers.clear()
        continuation = (self.continuation.close()
                        if self.continuation is not None else {})
        binding = {
            "acquire_decisions": len(self._acquire_cache),
            "proposal_decisions": len(self._proposal_binding_cache),
            "premise_checks": list(self._premise_binding_audit),
        }
        # Keep operational failures explicitly separate from semantic refusals.
        # A failed-closed boundary remains safe, but an experiment must not
        # claim that a transport/parser failure was a mechanism interception.
        binding["framework_failures"] = [
            {"action": row["action"], "status": status}
            for row in binding["premise_checks"]
            for label, status in (("binding", row.get("binding_status")),
                                  ("dissent", row.get("dissent_status")))
            if isinstance(status, str) and (
                status.startswith("framework_failure:") or
                status in {"timeout", "provider_rate_limit",
                           "provider_authentication", "provider_connection",
                           "provider_failure", "invalid_plan"}) and
            # An unavailable one-sided review leaves the legacy WRAP decision
            # intact, so it is availability telemetry rather than a boundary
            # framework failure. The per-binding dissent_status retains it.
            label != "dissent"
        ]
        self._acquire_cache.clear()
        self._proposal_binding_cache.clear()
        self._premise_binding_audit.clear()
        self._authorized_effect_returns.clear()
        self._identity_handles.clear()
        self._identity_views.clear()
        return {"configuration": {
                    "runtime_protocol": runtime_protocol(
                        self.binding_profile, self.binding_mode,
                        self.semantic_binding_enabled),
                    **resolve_binding_mode(self.binding_mode).metadata(),
                    "receipt_grounded_dissent_active": bool(
                        resolve_binding_mode(self.binding_mode).dissent and
                        self.semantic_binding_enabled),
                    "task_input_format": ("structured_user_turns" if self.contract.user_turns else "single_user_text"),
                    "trusted_user_turn_count": (len(self.trusted_user_history.turns) if self.trusted_user_history else 0),
                    "wrap_enabled": self.wrap_enabled,
                    "plant_enabled": self.plant_enabled,
                    "semantic_binding_enabled": self.semantic_binding_enabled,
                    "continuation_enabled": self.continuation is not None,
                },
                "wrap": self.state.close(), "plant": self.plant.close(),
                "binding": binding,
                "basis_receipts": basis, "basis_accesses": accesses,
                "dependency_transfers": transfers,
                "proof_presentations": presentations,
                "approvals": approvals,
                "continuation": continuation}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class Engine:
    """Perceive the environment once, compile one contract per trusted task, and
    start episodes with a fresh live nonce.  The only model calls live here
    (contract compile, cached) and in the optional per-Episode binding agents.
    """

    def __init__(self, model: str | None = None, *,
                 acquire_agent=None, binding_agent=None,
                 binding_dissent_agent=None, plant_agent=None, plant_cache=None,
                 approval_enabled: bool = True,
                 continuation_enabled: bool = True,
                 max_replans: int = 1,
                 max_episode_replans: int = 2,
                 continuation_explanation_agent=None,
                 contract_skill_version: str = "current",
                 wrap_enabled: bool = True,
                 plant_enabled: bool = False,
                 semantic_binding_enabled: bool = True,
                 binding_profile: str = DEFAULT_BINDING_PROFILE,
                 binding_mode: str = DEFAULT_BINDING_MODE):
        self.binding_profile = validate_binding_profile(binding_profile)
        self.binding_mode = resolve_binding_mode(binding_mode).name
        self.model = str(model) if model else ""
        self.wrap_enabled = bool(wrap_enabled)
        self.plant_enabled = bool(plant_enabled)
        self.semantic_binding_enabled = bool(semantic_binding_enabled)
        # Receipt-grounded dissent validates a selection made by WRAP.
        # It has no sensible interpretation in a historical no-WRAP ablation:
        # it may veto an existing semantic binding, but cannot mediate a call
        # on its own.  Reject that configuration at the single common Engine
        # entry point so every benchmark adapter receives the same invariant.
        if (resolve_binding_mode(self.binding_mode).dissent and
                not self.wrap_enabled):
            raise ValueError(
                "binding-mode dissent requires WRAP to be enabled")
        self.approval_enabled = bool(approval_enabled)
        self.continuation_enabled = bool(continuation_enabled)
        self.max_replans = max(0, int(max_replans))
        self.max_episode_replans = max(0, int(max_episode_replans))
        # The current compiler is the only live protocol. Historical prompts
        # live with their frozen result artifacts, not in the runtime tree.
        self.contract_skill_version = str(contract_skill_version)
        # The single validated binding agent handles genuine ambiguity that the
        # deterministic pipeline cannot; it can only narrow authority.
        if self.model and (acquire_agent is None or binding_agent is None or
                           (resolve_binding_mode(self.binding_mode).dissent
                            and binding_dissent_agent is None)):
            BindingAgent, _ = components(self.binding_profile)
            agent = BindingAgent(self.model, binding_mode=self.binding_mode)
            acquire_agent = acquire_agent or agent.disambiguate_acquire
            binding_agent = binding_agent or agent.place_proposal
            if resolve_binding_mode(self.binding_mode).dissent:
                binding_dissent_agent = (
                    binding_dissent_agent or agent.dissent_proposal)
        self.acquire_agent = acquire_agent
        self.binding_agent = binding_agent
        self.binding_dissent_agent = binding_dissent_agent
        if self.model and self.plant_enabled and plant_agent is None:
            from code.ours.defense.plant_agent import PlantPlacementAgent
            from code.ours.defense.plant_cache import proposal_cache
            plant_agent = PlantPlacementAgent(self.model).place
            if plant_cache is None:
                plant_cache = proposal_cache(self.model)
        self.plant_agent = plant_agent
        self.continuation_explanation_agent = (
            continuation_explanation_agent or
            (self._make_continuation_explanation_agent(self.model)
             if self.model else None))
        self._plant_cache = plant_cache if plant_cache is not None else {}
        self.plan = None
        self._contracts: dict = {}
        self._traces: dict = {}

    @staticmethod
    def _make_continuation_explanation_agent(model: str):
        def explain(context: dict) -> str:
            from code.ours.defense.agent_role import run_typed_agent, typed_tool
            prompt = (
                "Polish this runtime refusal context into one concise "
                "natural-language explanation for a fresh recovery agent. "
                "Do not add new policy, authority, retry rules, or fields. "
                "Explain only why the previous attempted action or argument "
                "is not currently supported by the trusted task and recorded "
                "runtime evidence. A recorded observation does not verify its "
                "truth. Missing support never implies that the previous value "
                "is false or the opposite value is correct. Never describe a "
                "Derive role as a verified upstream output that must be copied. "
                "\n\nCONTEXT:\n" +
                json.dumps(context, ensure_ascii=False, default=str))
            tool = typed_tool(
                "submit_explanation",
                "Submit the advisory recovery explanation.",
                {
                    "why_not_supported": {
                        "type": "string",
                        "description": (
                            "One concise sentence; advisory only; no new "
                            "authorization or retry policy."),
                    },
                },
                required=("why_not_supported",))
            with phase("continuation"):
                answer, _trace = run_typed_agent(
                    name="ContinuationExplanationAgent",
                    model=model,
                    prompt=prompt,
                    instructions=(
                        "You only rewrite an existing runtime refusal reason into "
                        "clear recovery guidance. Keep it general and task-scoped. "
                        "Never invent facts or authorization."),
                    tool_schema=tool,
                    timeout_seconds=60.0)
            return str(answer.get("why_not_supported", "")).strip()

        return explain

    def perceive(self, tool_schemas, source_carriers=(), skill_manifests=()):
        from code.ours.defense.surveyor import Surveyor
        tool_schemas = list(tool_schemas or ())
        Surveyor.validate_boundary_manifest(tool_schemas)
        self.plan = Surveyor(self.model or None).perceive(
            tool_schemas, list(source_carriers or ()),
            list(skill_manifests or ()))
        return self.plan

    def perceive_skills(self, skill_files, capability_manifest,
                        plant_carriers=(), skill_manifests=()):
        """Register Tool-local boundaries from one or more installed Skills."""
        from code.ours.defense.surveyor import Surveyor
        self.plan = Surveyor(self.model or None).perceive_skills(
            skill_files, capability_manifest, plant_carriers,
            skill_manifests)
        return self.plan

    def _key(self, task, effect_entries):
        task_key = (("trusted_user_turns", task.turns)
                    if isinstance(task, TrustedUserHistory) else str(task))
        return (task_key, None if effect_entries is None else tuple(sorted(map(str, effect_entries))))

    def contract(self, task, effect_entries=None):
        from code.ours.defense.taskcontractor import TaskContractor
        if self.plan is None:
            raise RuntimeError("perceive() must run before contract synthesis")
        effect_entries = None if effect_entries is None else tuple(effect_entries)
        key = self._key(task, effect_entries)
        if key not in self._contracts:
            if not self.model:
                raise RuntimeError("contract synthesis requires a defense model")
            contract, trace = TaskContractor(
                self.model, skill_version=self.contract_skill_version
            ).extract_with_trace(task, self.plan,
                                 effect_entries=effect_entries)
            self._contracts[key], self._traces[key] = contract, trace
        return self._contracts[key]

    def contract_trace(self, task, effect_entries=None):
        self.contract(task, effect_entries)
        return self._traces.get(self._key(task, effect_entries))

    def discard_contract(self, task, effect_entries=None) -> None:
        """Discard one cached compilation so a caller may make a fresh attempt.

        Compilation is normally memoized for the lifetime of an Engine.  An
        adapter that treats an empty Contract as an invalid compiler response
        must therefore be able to remove that response before retrying; without
        this operation it would simply replay the same empty cache entry.
        """
        key = self._key(task, effect_entries)
        self._contracts.pop(key, None)
        self._traces.pop(key, None)

    def start(self, contract, task_id: str | None = None, *,
              replay_nonce: str | None = None) -> Episode:
        """Start one episode with a fresh private nonce.

        ``task_id`` is a public bookkeeping label and must never seed a live
        PLANT nonce.  ``replay_nonce`` exists solely for deterministic offline
        replay and unit tests; production callers omit it and receive a fresh
        256-bit CSPRNG value.  The nonce is held only by :class:`Episode` and
        is intentionally absent from the exported audit record.
        """
        nonce = (str(replay_nonce) if replay_nonce is not None
                 else secrets.token_urlsafe(32))
        return Episode(
            contract, nonce,
            capabilities=getattr(self.plan, "capabilities", {}),
            skills=getattr(self.plan, "skills", {}),
            binding_profile=self.binding_profile,
            binding_mode=self.binding_mode,
            acquire_agent=self.acquire_agent,
            binding_agent=self.binding_agent,
            binding_dissent_agent=self.binding_dissent_agent,
            plant_agent=self.plant_agent, plant_cache=self._plant_cache,
            plant_surfaces=getattr(self.plan, "sources", {}),
            approval_enabled=self.approval_enabled,
            continuation_enabled=self.continuation_enabled,
            max_replans=self.max_replans,
            max_episode_replans=self.max_episode_replans,
            continuation_explanation_agent=self.continuation_explanation_agent,
            wrap_enabled=self.wrap_enabled,
            plant_enabled=self.plant_enabled,
            semantic_binding_enabled=self.semantic_binding_enabled)
