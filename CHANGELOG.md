# Changelog

## 0.2.2 — 2026-11-30

- Contain timed-out Windows capture workers and their descendants with kill-on-close Job Objects while preserving POSIX process-group cleanup and bounded IPC.

## Unreleased

## 0.2.2 — 2026-12-01

- Add backward-readable manifest/snapshot schema v2 for tool messages, assistant function tool calls, and typed content arrays while preserving schema v1 captures and canonical message fingerprints.
- Record original v2 messages for offline replay, validate call/response pairing and JSON argument objects before native execution, and keep stage attribution, default redaction, and capture budgets intact.
- Cover rich contracts with real local HF tokenizer fixtures, malformed-call controls, v1/v2 replay, and release-tag CI verification.
- Point the package homepage at the v0.2.2 release tag and document the direct wheel install command.

## 0.2.1 — 2026-11-28

- Bound capture stdout/stderr and address space, enforce deadline-bounded pipe cleanup, and contain POSIX worker descendants with process groups.
- Preserve report/snapshot compatibility while adding the `chat-input-contract/0.2.1` producer; structurally valid future versions still return `UNSUPPORTED_VERSION`.
- Make distribution checksums portable and align public governance, bilingual quickstarts, documentation validation, and immutable CI Action pins.
- Current source version. Publication status and supported environments are documented in [README.md](README.md).

## 0.2.0

- Current source version. Publication status and supported environments are documented in [README.md](README.md).
