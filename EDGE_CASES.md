# Edge Cases and Bugs Found

Bugs found while testing DataLens live on Groq and in an independent code review. Each one is fixed, and the regression test that covers it is named.

## Found by live LLM testing (Groq)

| # | Symptom | Cause | Fix | Test |
|---|---|---|---|---|
| 1 | Answer said West revenue was "about 64% of North's" when it is 36% | The model did arithmetic in its head | The prompt requires shares, differences and growth rates to be computed as SQL columns | Live eval (`highest_revenue_region`) |
| 2 | Answer said "see bar chart" but no chart was drawn | The model skipped `create_chart` | The prompt forbids mentioning undrawn charts; a backstop charts the last result with a label column and 3–50 rows | `test_auto_chart_when_model_skips_create_chart` |
| 3 | Turn failed with "parameters … did not match schema: `/group_by` expected string, got null" | Groq validates tool arguments server-side; the model sent `null` for optional fields | Optional fields accept `null` in the schemas sent to Groq; nulls are dropped before validation; schema errors mid-stream are retried | `test_midstream_tool_validation_error_is_retried`, `test_null_optional_args_are_accepted` |
| 4 | After one failed answer, every later question fell back to offline | The failed turn left tool results with no assistant reply, and the provider rejected the history | Interrupted turns are closed with a short assistant message before the next question | `test_error_mid_turn_then_next_turn_still_uses_llm` |
| 5 | Requests were refused with HTTP 413 "Request too large … TPM" | Groq reserves `max_tokens` against the 8K-tokens-per-minute budget | `max_tokens` is sized per request from an input-token estimate (`LLM_TPM_BUDGET`) | `test_output_budget_fits_groq_tpm` |
| 6 | Answer came back empty: "cut off at the token limit" | `gpt-oss` spent the whole output budget reasoning | A reply cut off with no text is retried once at low reasoning effort | `test_reasoning_exhaustion_retries_with_low_effort` |
| 7 | Suspicious transactions cited as "2775, 2773" instead of transaction IDs | The anomaly tool gave the model a positional row index | The model now sees each row's real key column (`txn_id`, `order_id`); the row index is dropped | `test_anomaly_tool_gives_model_real_ids` |
| 8 | Follow-up suggestion chips missing; "**Followups**:" shown in the answer | The model varied the required `FOLLOWUPS:` format | The parser and UI accept common variants | `test_followups_parser_is_tolerant` |
| 9 | Free-tier requests grew past the per-minute limit in longer sessions | The full history was sent every time | The schema moved to the system message; older turns are condensed to question and short answer, keeping at most 4 | `test_condensed_history_caps_old_turns` |
| 10 | Eval marked a correct answer as failing ("May 2023" not found) | The model used narrow no-break spaces (U+202F) | The eval normalizes Unicode spaces and dashes before matching | Eval runner |
| 11 | Unit tests made real API calls after a key was added | Tests read the developer's `.env` | An autouse fixture isolates tests from `.env` and provider environment variables | `tests/conftest.py` |

## Found by independent code review

| # | Issue | Fix | Test |
|---|---|---|---|
| 1 | A client disconnect during a tool call left a `tool_use` with no result, breaking the session | Tool results are written in `finally`, with "not executed" results for unfinished calls | `test_disconnect_mid_tool_keeps_history_valid` |
| 2 | Reading a session could evict that same session when the store was full | The LRU cap is enforced only when creating a session; reads only expire by TTL | `test_store_never_evicts_the_session_being_read` |
| 3 | Query cache returned `'ACME'` rows for `'Acme'` | The cache key was lowercased; it now uses the exact SQL | `test_cache_respects_literal_case` |
| 4 | Chart and analysis queries had no timeout or memory limit | A shared timeout covers execution and fetching; DuckDB memory and thread limits are set | `test_query_timeout` |
| 5 | Anomaly detection silently used only the first 200,000 rows | Analysis queries no longer have a hidden row cap | `test_frame_has_no_silent_row_cap` |
| 6 | Stored XSS in the HTML report through `</script>` in a CSV value | Embedded chart JSON escapes `</` | `test_html_export_escapes_script_breakout` |
| 7 | An error after part of an answer had streamed mixed an offline answer into the LLM answer | Fallback happens only when nothing has been shown; otherwise an error is reported | `test_error_after_partial_output_does_not_mix_in_offline_answer` |
| 8 | Large uploads blocked every other request | CSV parsing runs in a worker thread | Code review |
| 9 | Headers `x, x_2, X` produced duplicate column names and rejected the file | Column names are suffixed until unique | `test_column_dedup_never_collides` |
| 10 | Dashboard failed when a metric had negative totals (pie chart) | Falls back to a bar chart | `test_dashboard_with_negative_metric_does_not_fail` |
| 11 | Weekly anomaly periods misaligned; unknown `/api/*` routes served the web page; CORS preflight blocked by API-key check | Matching week anchors; JSON 404 for API paths; `OPTIONS` skips the key check | `test_unknown_api_get_is_404_not_spa` |

## Found while building

- **Files offloaded by iCloud:** with the project on an iCloud-synced Desktop, macOS offloaded files ("dataless"), so tests and runs hung at random. The project was moved to an unsynced folder. Keep the working copy out of iCloud Drive.
- **CI-only failure:** a test imported `httpx`, which was installed locally but isn't a dependency (the `openai` SDK uses `httpx2`). CI now runs from a clean install, which catches this kind of problem.
