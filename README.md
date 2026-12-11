# Chat Input Contract

[![CI](https://github.com/gedouluhui/chat-input-contract/actions/workflows/ci.yml/badge.svg)](https://github.com/gedouluhui/chat-input-contract/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/tag/gedouluhui/chat-input-contract?label=release&sort=semver)](https://github.com/gedouluhui/chat-input-contract/releases)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/gedouluhui/chat-input-contract/blob/main/pyproject.toml)
[![License](https://img.shields.io/github/license/gedouluhui/chat-input-contract)](LICENSE)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/gedouluhui/chat-input-contract/badge)](https://securityscorecards.dev/viewer/?uri=github.com/gedouluhui/chat-input-contract)

**Catch chat-preprocessing drift before you blame the model.**

![Recorded terminal session](docs/assets/demo.svg)

*The demo writes a matching capture and one whose template drifted. `check` exits 0 against its own baseline and 1 against the other, naming the stage and the first character that moved. Paths shortened; every other character is the recorded output. Raw transcript: [docs/assets/demo.txt](docs/assets/demo.txt).*

An offline capture → compare → evidence workflow for local chat templates and fast tokenizers. It tells you whether a change happened in the input, rendered prompt, tokenizer vocabulary, tokenization, or special-token postprocessing.

No model weights. No GPU. No API key. No runtime network requests. Comparing saved snapshots has **zero third-party dependencies**.

[中文快速开始](README.zh-CN.md) · [v1/v2 data contract](docs/SPEC.md) · [0.2 changes](docs/UPGRADE_0_2.md) · [Example HTML report](docs/example.html)

## Check a change without managing candidate files

After reviewing and saving a baseline once:

```sh
chat-input-contract check manifest.json --baseline baseline.json
```

This captures the **current** local configuration in memory and checks every named case. Nothing is written unless you request a report; the baseline is never accepted or updated automatically.

```sh
chat-input-contract check manifest.json --baseline baseline.json --json check.json --html check.html
```

The terminal shows bounded case indices, the first observed stage and positions, not prompt text or token values. Explanatory reports split small changes into bounded windows—for example, the inserted BOS at the beginning and EOS at the end—rather than only saying “token 1 differs.” Large alignments fall back to an explicitly labelled enclosing range; this is not a claim of a unique/minimal edit script.

`check` emits report **v2**. Existing `compare` and Python `compare_snapshots` retain report **v1** by default; `compare --explain` opts into v2. Genuine 0.1.0 and 0.2.0 snapshots remain readable, while current captures use producer 0.2.2. Manifest/snapshot schema **v1** remains unchanged; schema **v2** adds tool calls, tool responses, typed content, and replayable original messages. Full export is still opt-in; v2 exports only clipped change previews, not entire captured prompts.

## The bug you can reproduce in one command

A chat template already adds BOS/EOS. A second tokenization call adds them again. The rendered text looks right, but the model receives a different sequence.

From a release wheel (no checkout needed), or from a source checkout with Python 3.11+:

```sh
python -m pip install "https://github.com/gedouluhui/chat-input-contract/releases/download/v0.2.3/chat_input_contract-0.2.3-py3-none-any.whl[capture]"
python -m pip install ".[capture]"
chat-input-contract demo --out demo-output
```

Actual demo outcome:

```text
Demo verified: safe=match, broken=drift, cases=3.
```

Open `demo-output/broken-report.html`. The example uses an original tiny WordLevel vocabulary and **real Transformers/tokenizers calls**, not a prewritten failure report. It also runs the repaired two-stage path and verifies that it matches direct tokenization.

For the single-turn case:

```text
Direct / repaired:  [1,    3, 5, 6, 2, 4, 5]
Extra postprocess: [1, 1, 3, 5, 6, 2, 4, 5, 2]
                      ^ first difference: token 1 (zero-based)
```

A working CI check must fail on the broken path, not merely generate an attractive report.

## Capture your configuration

Create a manifest relative to your own local files:

```json
{
  "schema_version": 1,
  "tokenizer": "tokenizer.json",
  "template": "chat.jinja",
  "special_tokens": {"bos_token": "<bos>", "eos_token": "<eos>", "unk_token": "<unk>"},
  "options": {
    "route": "direct",
    "add_special_tokens": false,
    "add_generation_prompt": true,
    "continue_final_message": false
  },
  "cases": [
    {"id": "single-turn", "messages": [{"role": "user", "content": "hello"}]}
  ]
}
```

Use the **actual special-token strings and template for your tokenizer**; the example strings are not universal model defaults. This tool deliberately does not infer a model class or silently use a remote template.

```sh
chat-input-contract capture manifest.json --out baseline.json
# Change your local configuration, then capture again:
chat-input-contract capture manifest.json --out candidate.json
chat-input-contract compare baseline.json candidate.json --json result.json --html result.html
```

Capture records four observations per case: rendered text, direct template tokenization, encoding without extra special tokens, and encoding with extra special tokens. `route` chooses the tested output; the other observations provide evidence for interpreting a difference.

### Tool calls and typed content (schema v2)

Set `schema_version` to `2` to capture a richer conversation. The template remains explicit local Jinja and must know how to render these fields:

```json
{
  "schema_version": 2,
  "tokenizer": "tokenizer.json",
  "template": "chat.jinja",
  "special_tokens": {"bos_token": "<bos>", "eos_token": "<eos>", "unk_token": "<unk>"},
  "options": {
    "route": "direct",
    "add_special_tokens": false,
    "add_generation_prompt": false,
    "continue_final_message": false
  },
  "cases": [{
    "id": "tool-turn",
    "messages": [
      {"role": "user", "content": [{"type": "text", "text": "Look up hello."}]},
      {"role": "assistant", "content": null, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": "lookup", "arguments": "{\"query\":\"hello\"}"}
      }]},
      {"role": "tool", "tool_call_id": "call-1", "content": "world"},
      {"role": "assistant", "content": "Done."}
    ]
  }]
}
```

V2 accepts `text` and `image_url` content parts. `image_url` is forwarded to the template as structured data; this tool does not encode images or perform multimodal inference. Function arguments must be a finite JSON object encoded as a string. Call IDs must be unique, every tool response must match one pending call, and all calls must be resolved. Invalid or oversized conversations fail before native execution.

V2 snapshots retain the original `messages` and the same canonical `messages_sha256` used by v1. A text-only v2 snapshot can be compared or replayed against an equivalent v1 baseline without changing stage attribution. Existing v1 manifests still produce the exact v1 snapshot shape.

For a two-stage deployment path, choose `"route": "render_then_encode"` and explicitly declare `add_special_tokens`. The ordinary safe choice when the template supplies special tokens is `false`, as explained in the [HF documentation](https://huggingface.co/docs/transformers/en/chat_templating). Whether a different configuration is appropriate remains your decision.

## CI verdicts, without false reassurance

| Exit | Status | Meaning |
|---|---|---|
| 0 | `match` | All named cases agree under the recorded input contract. |
| 1 | `drift` | Comparable cases differ; inspect the stage evidence. |
| 2 | `incomparable` / rejected | Inputs/intent/case coverage differ, or input/runtime/output validation failed. |

Missing cases are not silently dropped. Changing the vocabulary is detected even if the particular examples still produce identical integer IDs. Runtime/file fingerprint changes are reported as provenance; they are **not automatically called behavioral regressions**.

The overall result is `incomparable` if any case cannot be compared, even when other cases drift. The report retains every case. A passing capture command only means a complete snapshot was recorded; run `compare` to enforce a baseline.

No automatic fix or baseline blessing is performed. Intentional changes need review. Different tokens do not, by themselves, establish worse model quality.

## Privacy and output safety

**Snapshots contain rendered prompts and reversible token information. Treat them as sensitive.** Schema v2 snapshots also retain original messages, tool arguments/results, and any content-part URLs. Nothing is uploaded by this tool.

JSON comparison reports and HTML hide prompt text, IDs and token spellings by default. They still contain case identifiers, lengths, fingerprints and configuration/version metadata; choose non-sensitive case names and review reports before sharing. SHA-256 fingerprints are not anonymization or authentication.

`--include-content` explicitly exports sensitive details: full content in legacy v1 comparisons (including original messages when supplied by a v2 snapshot), and bounded changed-segment previews in v2 explanations. Preview and window omissions are labelled. The terminal remains content-free in both modes. HTML is escaped, has no scripts/CDN/fonts/telemetry, and can be opened offline. Existing outputs are refused unless `--force` is supplied; inputs are protected even under force. Each output file is published atomically; a JSON+HTML pair is not a filesystem transaction, so an I/O failure can leave the already-completed first file.

## Scope, honestly

**Supported first:** explicit local HF fast-tokenizer JSON; v1 text `system`/`user`/`assistant` messages; v2 tool messages, assistant function tool calls, and typed `text`/`image_url` content arrays; boolean generation/continuation options; strict versioned snapshots; Python API and CLI. Capture dependencies are pinned to the first tested integration, Transformers **5.8.0**, tokenizers **0.22.2**, and Jinja2 **3.1.6**. Newer versions are not implicitly certified.

**Not supported:** AutoTokenizer model discovery, custom Python tokenizer classes, slow tokenizers, model inference, image/audio encoding or multimodal model execution, arbitrary content-part types, arbitrary template kwargs, batching/padding/truncation policies, live vLLM/llama.cpp service parity, or model-quality evaluation. Loading a local tokenizer JSON is not equivalent to reproducing every option of its serving environment.

Jinja templates are trusted local configuration. A single frozen input payload binds preflight, exact input fingerprints and execution. Native dependencies execute in a subprocess; panic/exception text is not forwarded, and a 60-second wall-clock limit rejects a stalled capture. This is **not a hostile-code sandbox, privilege restriction or hard RAM/CPU limiter**. File/character/token/serialized-byte budgets limit ordinary workflow size, but allocation can precede checks.

A direct-tokenization route that disagrees with its separately rendered counterpart is rejected as `CAPTURE_INCONSISTENT`, rather than blamed on postprocessing. This detects an observed inconsistency, not all possible nondeterminism: use stable templates without time/random-dependent output. A snapshot is self-reported evidence, not a signed proof of execution.

## Put it in CI

Keep a reviewed baseline and synthetic/non-sensitive cases in your project. Do **not** blindly regenerate the baseline on every run—doing that compares the change with itself. Install from a versioned release or a reviewed source checkout, then run:

```sh
chat-input-contract check contract/manifest.json --baseline contract/baseline.json --json check.json --html check.html
```

Let the process exit code fail the job. Archive reports only after reviewing the privacy policy for case names and fingerprints; do not upload raw snapshots automatically. Use a fresh report path, or explicitly allow replacement of disposable reports with `--force`. A baseline change should receive code review alongside the model-input change.

This repository configures core-only Python 3.11/3.12/3.13 jobs for Linux/Windows and separate pinned capture-integration jobs. Branch pushes, pull requests, and `v*` release tags run the same gates. Their actual run history, not configuration alone, establishes remote verification.

## Python API

```python
from chat_input_contract import compare_snapshots, validate_snapshot
from chat_input_contract.capture import capture_manifest  # requires [capture]
from chat_input_contract.io import load_json
from chat_input_contract.report import render_html

baseline = capture_manifest("baseline-manifest.json")
candidate = load_json("candidate.json")
report = compare_snapshots(baseline, candidate)
assert report["status"] == "match", report["summary"]
html = render_html(report)

# No-write live check with explanatory report v2:
from chat_input_contract.check import check_manifest
live_report = check_manifest("manifest.json", "baseline.json")
```

`capture` is optional. `python -m pip install .` installs only the pure compare/report CLI; the release wheel installs the same way with `python -m pip install "https://github.com/gedouluhui/chat-input-contract/releases/download/v0.2.3/chat_input_contract-0.2.3-py3-none-any.whl"`.

## Verification

```sh
python -m pip install ".[capture]"
python -m unittest discover -s tests -v
python -m build
```

For source-only testing, install the package or add `src` to `PYTHONPATH`. Tests use original local fixtures and real library calls. They cover strict inputs, coverage/vocabulary checks, actual duplicate-special-token drift and repair, output preservation, privacy and HTML escaping, v1/v2 snapshot replay, tool-call/typed-content validation, and bounded rich inputs. Known-bad controls mutate **in-memory copies** of guard code and require named behavioral assertions to fail; the active source tree is never mutated.

See [verification notes](docs/VERIFICATION.md) for what was actually run and what remains unverified. Test counts and passing checks are engineering evidence, not user adoption, statistical model accuracy or future stars.

## Why another tool?

HF already implements template rendering. llama.cpp already has strong tokenizer differential tests. This project does **not** invent token comparison or replace them. It packages local preprocessing observations into strict transferable snapshots, case-coverage-aware CI results, and small offline evidence reports. For backend tokenizer implementation correctness, use the backend's own upstream tests.

If you find a useful missing case, include a **minimal self-authored fixture**, the library versions, expected intent and a redacted report. Never post private prompts or credentials. Contributions should add a failing test before changing a contract rule.

Original code: MIT. Third-party dependencies retain their own licenses; see [dependency notes](docs/DEPENDENCIES.md).

## Quickstart and support

### Problem
Catch chat-preprocessing drift by separating rendered text, tokenization, vocabulary, and special-token postprocessing evidence.

### Install
```sh
python -m pip install ".[capture]"
```

### Success
```sh
chat-input-contract demo --out demo-output
```
Expected: The real safe path matches and the broken path is identified as drift; exit 0.

### Deliberate failure
```sh
chat-input-contract compare demo-output/direct-snapshot.json demo-output/broken-snapshot.json --json drift.json --html drift.html
```
Expected: The duplicate-special-token path is reported as drift and exits 1.

### Evidence and coverage boundaries
Evidence uses original local fixtures and real Transformers/tokenizers calls, strict input and coverage checks, duplicate-special-token drift and repair, output preservation, privacy behavior, HTML escaping, v1/v2 replay, malformed tool-call controls, and in-memory mutation controls. Coverage is the declared local fast-tokenizer/text-rendering subset, including structured tool/template inputs, not model inference or serving parity.

### Support status
Version 0.2.3 supports Python 3.11+. Capture is pinned to Transformers 5.8.0, tokenizers 0.22.2, and Jinja2 3.1.6; newer versions are not implicitly certified. Saved-snapshot comparison has no third-party runtime dependencies. Maintenance is best-effort with no SLA.

### Limitations
AutoTokenizer discovery, custom/slow tokenizers, image/audio encoding, multimodal model execution, arbitrary content-part types, arbitrary template kwargs, batching/padding/truncation, live vLLM/llama.cpp parity, and model-quality evaluation are unsupported. Snapshots contain sensitive rendered prompts, reversible token information, and (for schema v2) original messages/tool data.
