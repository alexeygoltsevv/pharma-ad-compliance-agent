"""Agent layer — one async function per role.

All LLM-backed agents share `_llm.run_json()` to call an RF/on-prem
OpenAI-compatible `/chat/completions` endpoint and parse a JSON response into a
Pydantic model.
"""
