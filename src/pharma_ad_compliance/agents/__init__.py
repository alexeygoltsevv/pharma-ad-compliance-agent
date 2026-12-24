"""Agent layer — one async function per role.

All LLM-backed agents share `_llm.run_json()` to call Gemini via the
`google-antigravity` SDK (`GEMINI_API_KEY` or Vertex AI) and parse a JSON
response into a Pydantic model.
"""
