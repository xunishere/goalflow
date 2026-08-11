# Deterministic lightweight packaging

`scripts/goalflow_pack.py` builds one deterministic ZIP from a normal local source directory. It is intentionally separate from `scripts/goalflow.py`: creating an export does not create or modify a Goal, Stage, Run, input binding, Result, writer lock, validation record, snapshot, assessment, or approval.

```bash
python3 scripts/goalflow_pack.py \
  --source /absolute/path/to/goalflow \
  --output /absolute/path/to/goalflow.zip
```

The archive has exactly one top-level directory, defaulting to the source basename. Every entry is sorted by encoded name and written with a fixed 1980-01-01 timestamp, normalized Unix permissions, no extra fields or comments, and `ZIP_STORED` data. Identical safe inputs therefore produce byte-identical ZIPs and SHA-256 values on supported platforms.

The source root and every included entry must be normal directories or unaliased regular files. The packer rejects symbolic links, reparse points, hard-link aliases, special files, case-fold aliases, malformed names, traversal-like names, absolute/archive-separator forms, Windows device names, and output paths within the source tree. It uses no-follow file handles and checks file identity before and after each included read. Platforms without `O_NOFOLLOW` fail closed.

By default, the packer excludes without reading their contents:

- VCS metadata: `.git`, `.hg`, `.svn`, `.bzr`, `CVS`.
- Caches and generated outputs: `__pycache__`, `.cache`, common Python/tool caches, `node_modules`, `build`, `dist`, `.eggs`, `htmlcov`, and `.coverage`.
- GoalFlow/Codex control-plane history: `.codex-runtime`, `.pi-tasks`, `.goalflow`, and `plan/artifacts`, `plan/tasks`, and `plan/orchestration`.
- Recognized credential-bearing names: `.env` and `.env.*`, `.apikey`, secret/token/credential name components, private-key basenames, and `.key`, `.pem`, `.p12`, or `.pfx` files.

An excluded directory is not traversed. A link or reparse point at an encountered directory entry still fails closed before exclusion. Packaging is offline and uses only the Python standard library; it never invokes Git, reads credentials, contacts a service, or changes installed plugins or marketplaces.

Run the focused offline checks with `python3 tests/test_goalflow_pack.py`, then the complete offline suite with `python3 -m unittest discover -s tests -v`.
