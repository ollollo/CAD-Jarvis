# ADR-006: API Resilience, Gemini Model Cascade, Compressed Vision Loop, and OpenAI-Compatible Fallback

- **Status:** Accepted
- **Date:** 2026-12-11
- **Deciders:** CAD-Jarvis Lead Systems Engineer & Project Owner

## Context

Live runtime testing of Stage 5 ([ADR-005](005-live-viewer-and-voice-runtime.md)) on free-tier LLM APIs revealed three bottlenecks:
1. **Redundant tool calls:** Running `check_printability` before `render_multiview` duplicated STL compilation + audit even though `render_multiview` already returns the complete `audit` payload, consuming extra LLM turns (7+ steps per part).
2. **Rigid step ceiling and brittle 429 handling:** A hardcoded 10-step limit and single-model Gemini configuration aborted turns immediately on free-tier `429 RESOURCE_EXHAUSTED` (`PerMinute` transient bursts, `limit: 0` / `PerDay` exhaustion) or `404 NOT_FOUND` model retirements.
3. **Provider lock-in:** Users needed a zero-dependency fallback to OpenAI-compatible free providers (e.g., OpenRouter `google/gemma-4-31b-it:free` or Groq) plus optional Groq Whisper STT without installing `openai` SDK or heavy audio packages.

## Decision

1. **Prompt Loop Compression (`prompts/cad_system.md`):**
   - Merged `AUDIT` and `VISION` into a single step powered by `render_multiview` (which already compiles binary STL and returns the full `audit` object).
   - Restricted `check_printability` to headless topology debugging only, compressing the ideal part-creation loop from ~7 steps down to 4–5 steps.

2. **Configurable Step Cap, Error Classification, Backoff Retry & Model Cascade (`src/cad_jarvis/runtime/resilience.py`):**
   - Added `parse_max_steps` (`CAD_JARVIS_MAX_STEPS`, default `18`, clamped to `1..30`) and `parse_gemini_models` (`GEMINI_MODELS` comma-separated cascade -> `GEMINI_MODEL` -> `gemini-3.5-flash-lite`).
   - Added `classify_api_error` + `call_with_model_cascade`:
     - `429` with `limit: 0` / `PerDay` / `retryDelay > 30s`, or `404 NOT_FOUND` -> immediate fallback to the next model in `GEMINI_MODELS`.
     - Transient `429 PerMinute` (`retryDelay <= 30s`) or `503` -> exponential backoff retry (up to 2 retries per model), followed by automatic fallback if retries are exhausted.
   - Streams `retrying` and `model_switched` events to the browser HUD (`viewer/index.html`) so pauses and fallbacks remain transparent.

3. **Zero-New-Dependency OpenAI-Compatible Provider (`src/cad_jarvis/runtime/openai_compat.py`):**
   - Built strictly on already-installed `requests` (zero new packages in `.venv`).
   - Selected via `LLM_PROVIDER=openai_compat` in `server.py`; converts all 8 MCP tools into OpenAI Chat Completions `tools` definitions and attaches rendered `render_multiview` PNGs as `image_url` data URIs (`data:image/png;base64,...`).
   - Handles Push-to-Talk voice via optional Groq Whisper (`whisper-large-v3`, `language=ru`) when `GROQ_API_KEY` is set, or returns a clear text-chat fallback message without crashing when unset.

## Alternatives Considered

1. **Installing the official `openai` Python SDK:** Rejected per Zero New Dependencies constraint; raw `requests.post` to `/chat/completions` and `/audio/transcriptions` keeps `.venv` lean and avoids extra transitive packages.
2. **Blindly retrying every 429 error with fixed sleep:** Rejected because `limit: 0` and `PerDay` quotas never recover within a session and must fail over immediately to the next model in `GEMINI_MODELS`.

## Consequences

- **Positive:**
  - Fewer LLM round-trips per CAD task (4–5 steps), higher step headroom (`18`), and automatic recovery across transient `429` bursts and exhausted models.
  - Instant provider switching between `gemini` and `openai_compat` (OpenRouter / Groq) via `.env` with zero code changes and zero new packages.
- **Negative / Trade-offs:**
  - OpenAI-compatible vision quality depends on the chosen endpoint/model supporting `image_url` base64 data URIs alongside function calling.
- **Follow-ups:**
  - Validate live sessions against free-tier `GEMINI_MODELS` cascade and OpenRouter/Groq endpoints after user approval.
