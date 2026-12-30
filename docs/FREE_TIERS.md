# Hosting and inference

The demo uses Render and Neon PostgreSQL. The worker resumes queued jobs when the service wakes. Rules mode needs no API key.

For hosted inference, supply a Google AI Studio key through the server environment. The worker uses Gemini 3.5 Flash Lite first and Gemini 3.1 Flash Lite as its backup. The project owner controls [billing](https://ai.google.dev/gemini-api/docs/pricing) and [quotas](https://ai.google.dev/gemini-api/docs/rate-limits).

For local inference, use a tool-capable Ollama model. A worker running in Docker Desktop can reach a local Ollama server through `DOCKER_PROVIDER_BASE_URL=http://host.docker.internal:11434/v1`.
