# Validation — v0.2.1

Recorded 2026-11-28 on Windows x64 / Python 3.12.3. These are local results, not a claim that hosted CI has run.

## Source gate

```text
PYTHONPATH=src PYTHONUTF8=1 python -B -m unittest discover -s tests -v
Ran 114 tests in 705.197s
OK (skipped=1)

python scripts/check_docs.py
docs: OK (8 files, 14 local links)
```

The suite covers bounded capture pipes, inherited-handle timeout cleanup, portable checksums, strict snapshot validation, report privacy, real tokenizer/template calls and known-bad controls.

## Installed wheel gate

The 0.2.1 wheel was installed into a separate virtual environment. Imports resolved only to that environment and reported version 0.2.1.

- Legacy/new producer compatibility: 3/3 passed.
- Live check/report/privacy controls: 10/10 passed.
- Capture-limit/native-error controls: 14 ran, 13 passed and one POSIX-only case skipped.

Snapshot schema remains v1. Producers 0.1.0 and 0.2.0 remain readable; new captures write `chat-input-contract/0.2.1`. Structurally valid future versions still return `UNSUPPORTED_VERSION`.

## Artifacts

- `chat_input_contract-0.2.1-py3-none-any.whl`
  - SHA-256 `e293e2cdb00232bac9eb498e7b0682713984b74b894940b6d1970fa6351cbe37`
- `chat_input_contract-0.2.1.tar.gz`
  - SHA-256 is recorded in `dist/SHA256SUMS-0.2.1` after the final documentation-inclusive build.

## Boundaries

Capture is for trusted local tokenizer JSON and text-only templates. The worker is not a malicious-code sandbox. Hosted CI, external reproductions and broad model/tokenizer coverage are not claimed by this local record.
