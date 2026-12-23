# Registry audit inputs

These compressed historical inputs are used only by the offline audit.
The runtime loads the current role-free registrations. Do not use the
historical bundles as inputs to the agents.

The six original registry files and the SkillInject catalog came from
the 2026-11-08 SCR ablation source snapshot. Each original bundle matches
its SHA-256 in `code/ours/registry/PROVENANCE.json`. ASB, SCR and MCPTox
source files were recovered from Git revision `17d01ad1`. MSB uses the
same bytes today. Each source is checked against its historical bundle.

The audit validates original unit IDs, removes only `receipt_role` from
each unit and compares the full serialized projection byte for byte with
the current registry. The original IDs remain stable join keys. Current
source files have independent SHA-256 pins from revision `902ba092`.
In particular, MCPTox changed tool schemas and effect attestations too.
Passing this check establishes the provenance of both versions. It does
not imply that old and current execution environments are identical.
