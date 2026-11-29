# GPT-5.4 mini generation

The local .env selects https://api.openai.com/v1 and gpt-5.4-mini, with a generation allowlist restricted to this model and low reasoning effort. Add OPENAI_API_KEY locally; never put it in frontend code or version control. The running API has not been restarted: activation requires a valid credential and access verification.

OpenAI GPT-5 chat requests use max_completion_tokens and omit temperature. OPENAI_API_KEY is used only for api.openai.com; local endpoints retain their existing credential configuration. Seed stays on the separate repair service. The existing worker uses the selected generation model for fallback by default.

Seven focused tests passed, including request parameters, response parsing, missing credentials, local-key isolation, and edit recovery. No live OpenAI request or full generation was performed because OPENAI_API_KEY was not configured. After adding the key: verify model access and a small completion, restart the idle API with .env, then test a new normal run and a planted-bug run. Check recorded model routing.

Reference: https://developers.openai.com/api/docs/models/gpt-5.4-mini
