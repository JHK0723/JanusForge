# Known Issues and Caveats

1. Execution sandboxing is not implemented.
- Worker runs submitted code directly (`python train.py`).
- This is accepted for demo, not production-safe.

2. Gemini SDK package in use is deprecated.
- `google.generativeai` currently works but emits deprecation warnings.
- Migration to `google.genai` is recommended.

3. Worker roster freshness depends on presence heartbeat.
- Idle presence refresh was added, but very long backend outages still produce transient stale states.

4. Backend depends on valid Supabase keys and reachable network.
- Missing `SUPABASE_SERVICE_KEY` or auth misconfiguration blocks startup/auth flows.

5. Dataset source is constrained.
- Only Google Drive links are accepted by backend validation.
