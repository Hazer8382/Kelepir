"""Claude integration (owner: workstream E): ``claude -p`` runner, job queue with lanes and caps,
facts merge, model research cache. Schemas in ai/schema/, the expert prompt in ai/prompts/.
AI providers for the deep analysis (release 1.1, workstream B): ``kelepir.ai.providers``
(claude_cli | anthropic | openai | gemini | none).
Tests never call the real binary unless KELEPIR_LIVE_CLAUDE=1, nor a real API unless KELEPIR_LIVE_AI=1."""
