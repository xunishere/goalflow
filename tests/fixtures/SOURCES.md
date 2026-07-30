# Frozen compatibility fixture sources

- `taskflow-v2/state.json` freezes the canonical schema-v2 TaskFlow record shape implemented at repository commit `d3a36a8` (`scripts/taskflow.py`, version 0.1.0). The values are deterministic test data because that history did not contain a committed live task store.
- `pre-0.4-codex-runtime/state.template.json` is the exact empty runtime-index field shape emitted by repository commit `a3c0d33` (`scripts/goalflow.py`, version 0.1.0). Tests replace only `__PROJECT_ROOT_IDENTITY__` with the temporary project's canonical SHA-256 identity and create the historically required `objects/sha256/` directories.

These fixtures are immutable inputs; migration tests copy them before use.
