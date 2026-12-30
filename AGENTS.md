# VideoEditor contributor instructions

## Scope and safety

- Keep this directory as the only project root. Inspect current files, active instructions and any uncommitted changes before editing. Preserve unrelated changes. Never commit unless asked.
- Work on reliable phone ingestion before advancing editing features. Report unknowns and remaining manual checks plainly. A synthetic MOV or a mobile viewport does not establish that an iPhone uploaded a clip.
- Use Immich's documented API for media and album operations. Never manipulate its managed storage, PostgreSQL data, or Docker volumes directly. Keep originals intact. Use isolated editor data and purpose-made media for tests.
- Keep the editor on loopback. Publish Immich only on an explicitly trusted private address after account setup. Keep all secrets, credentials, personal metadata, media, caches, logs and databases out of Git and output. Never enable public tunneling or publish to social media.
- Preserve the upstream release compose file byte-for-byte. Make platform changes through the project overlays. Avoid changing the user's VPN, firewall, or unrelated containers.
- Use legitimate metadata sources and permitted local audio. Preserve the distinction between a catalog entry and an audio file. Keep paid providers and generative music optional.

## Training video edits

- Keep every repetition of every exercise in training order at normal speed. When exercises differ or their identities are uncertain, trim only confirmed rest or transitions between sets. Keep pauses within a rep, slow attempts and uncertain footage. Adjust the music or extend the edit if needed.
- A separate highlight montage may select complete reps from the same exercise or switch camera angles. Retain the full sets as well.
- For each music edit, deliver the same cut with gym audio alone in `OriginalSound/` under the same filename. Keep the gym sound audible in the mix and lower the music for loud impacts. Check the paired picture and timing, and compare rep counts per exercise with the source before delivery.

## Implementation

- Search existing code with `rg` and follow repository conventions. Prefer small, pure functions, immutable typed data, explicit parameters and single-purpose behavior. Keep imports at the top and code comments in English. Use interfaces and connectors for external systems.
- Use strict typing. Avoid generic untyped collections, implicit defaults, mutable global state, and branching mode flags. Reuse the project's Pydantic record patterns for API and storage contracts.
- Use specific exceptions with actionable context. Retry transient service failures with structured warnings, then surface the last failure. Sanitize headers, tokens, request bodies and personal information. Never hide errors or add unrequested fallbacks.
- Manage Python dependencies in `pyproject.toml` and `uv.lock`, web dependencies in `web/package.json` and its lockfile. Install only in project environments.
- Use docstrings for code behavior. Keep operational guidance in the linked project documents. Describe current behavior without duplicating instructions.
- Prefer real integration and browser checks to additional unit tests or mocks. Run the applicable checks in [the validation guide](docs/ARCHITECTURE.md#validation). Use a dedicated disposable fixture for the opt-in live test. It writes an edit to Immich.
- Use non-interactive commands and `git --no-pager diff` when Git is available. Leave changes uncommitted.

## Project coding skills

For coding tasks, read and apply the [local Ponytail skill](tools/ponytail/skills/ponytail/SKILL.md) from [Ponytail 5.4.0](https://github.com/DietrichGebert/ponytail/tree/5cc61361772831d090f2f4c37129580d3be692ff) unless the user turns it off. For an explicitly requested Ponytail command, read its matching `tools/ponytail/skills/<skill-name>/SKILL.md`. User instructions and the project rules above take precedence. Installing these skills does not authorize commits, pushes or external posts.
