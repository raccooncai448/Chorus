# Live-model layer: notes for WRITEUP.md

Checked on 2026-12-06 against the current Claude API documentation (model migration guides,
tool use, prompt caching, stop reasons) and confirmed with one or more real calls per model,
using `anthropic` 2.17.0. Each item says whether it was read in the docs, observed, or both.

## Where the docs disagree with SPEC section 6 (the docs were followed)

| Spec said or assumed | What is true now | What the code does |
| --- | --- | --- |
| Use "the lowest-variance settings the model accepts" (implying `temperature=0`) | `temperature`, `top_p` and `top_k` are gone. The docs say non-default values are a 400 on both models; the installed SDK no longer has the parameters at all (observed: `TypeError` before any request is sent). | No sampling parameters anywhere. The classifier holds variance down with a forced tool call, a strict enum schema, `thinking: disabled` and `output_config.effort: "low"`. |
| A forced `tool_choice` may or may not work with default thinking | Router model `claude-haiku-5-5`: accepted, and a forced call skips thinking (docs and observed). Agent model `claude-sonnet-5-5`: `tool_choice` of type `tool` or `any` is a 400, "not supported for this model" (docs and observed). | The classifier forces `classify`. The brain never forces a tool (the spec did not ask it to); it runs on `auto` and uses the spec's nudge when a turn ends without `submit_answer`. If ROUTER_MODEL is ever pointed at a Sonnet 5.5 or Opus 5.5 class model the forced call will 400 and every message will fall to the default: keep the router on a model that accepts forced tool use. |
| Agent `max_tokens` 1500 | Thinking is on by default on both models, cannot be set to `disabled` on Sonnet 5.5 (observed 400; `between_tools` is the off switch), and thinking tokens count toward `max_tokens`. | The brain uses `max_tokens` 4096 with `effort: "low"` and leaves thinking adaptive, so a reply is not cut off before any visible output. Answer length is controlled by the system prompt. Both are constructor arguments of `LLMBrain`. |
| "Drop the truncated assistant message" after a cut-off | Both models tie returned `thinking` blocks to an unedited history: changing or removing an earlier turn can be rejected. Thinking blocks must be sent back unchanged, including ones whose text is empty. | The brain appends a response to the conversation only once it has decided to keep it, so a cut-off or refused reply never enters the history and nothing is ever removed (`Conversation.drop_last_assistant` is not used). Thinking blocks are passed back as received. Empty text blocks are dropped because the API rejects them. |
| `usage.input_tokens` is the context size | With prompt caching, `input_tokens` counts only the uncached tail. | The brain records `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` in `convo.input_tokens`, so AGENT_CONTEXT_TOKEN_LIMIT still measures the whole context. |
| Stop reasons "refusal or any other" | Current values: `end_turn`, `tool_use`, `max_tokens`, `stop_sequence`, `pause_turn`, `refusal`, `model_context_window_exceeded`. A refusal is an HTTP 200 with possibly empty content. | `end_turn`, `tool_use` and `stop_sequence` are read by content; `max_tokens` is the cut-off path; everything else, including values not yet invented, is `Abandon(<stop reason>)`. |

Confirmed as the spec had it:

- Model ids `claude-haiku-5-5` and `claude-sonnet-5-5` exist and answer (observed).
- `tool_result` ordering (observed on the agent model): every `tool_use` needs a `tool_result` in
  the very next user message, and the results must come before any text in it. Text placed first
  is a 400 ("tool_use ids were found without tool_result blocks immediately after"). Results first,
  text after, is accepted. This is exactly what `Conversation.flush()` and `validate()` enforce.
- `strict: true` tool schemas with `additionalProperties: false` are accepted by both models,
  including the nullable `target` of `classify`.

## Choices the spec left open

- Prompt caching is on. The classifier caches its system prompt and tool (identical on every
  call). The brain caches the tools and system prompt, plus the conversation prefix through the
  top-level automatic breakpoint, which a tool loop re-reads on every step. The minimum cacheable
  prefix on these models is 512 tokens per the docs; I did not measure hit rates.
- "Text only, first time for this request" is tracked per request label and resets whenever the
  model produces a tool call, so the rule means "twice in a row", not "twice ever".
- Text-only with no visible text at all (for example only a thinking block): nudged once like any
  text-only turn, then `Abandon('no answer produced')` rather than posting an empty answer.
- A `submit_answer` whose input lacks `request` or `text` gets an error result and the model is
  called again inside the same `next_action`; one `next_action` makes at most 4 model calls, then
  returns `Abandon('no usable action from the model')`.
- `submit_answer` together with other tools and more than one `submit_answer`: every submit gets
  the "on its own" error and the other tools run.
- Tool names are matched case-insensitively and asset tickers are normalised (`eth`, `$ETH`),
  because the docs note the agent model occasionally varies the case of a tool name.
- Refusal fallbacks: the docs recommend opting in to server-side `fallbacks` on Sonnet 5.5. Not
  enabled, because the spec maps a refusal to `Abandon` and a fallback model cannot read the
  conversation's thinking blocks. Worth revisiting if refusals ever show up on market questions.
- The classifier's user content adds one line the spec did not list: which candidate requests the
  sender has a part in. Seconds since last activity are measured from the new message's `t`,
  since `Classifier.classify` is not given a clock.
- Market data: "today" is fixed at epoch day 20454 (2026-01-01) and injectable through
  `MarketData(today=...)`; spot values are read at hour 12. Funding rates are percent per hour. A
  series longer than 30 rows is returned as 30 contiguous buckets, each the mean of its rows.
  Calls rejected for bad arguments cost no simulated latency.
- Stretch S1 (board_search, board_get) was not built: it needs board access from the tool runner,
  whose signature is `(name, args, settings)`.

## Router evals

`evals/results.md` is written by `chorus.evals.main` from a live run; the figures below are from
the final run on 2026-12-06 with `claude-haiku-5-5`.

- 68 cases: 34 derived from the scenario files (message texts and labels as shipped), 34 hand-written
  across the categories in spec 8.8 and a few more (thanks, target choice, a requester's "never
  mind" aimed at a person).
- Final: 65/68 correct (95.6%), 0 destructive errors, 14 settled by rules, 51 by the model, 3 by
  the default, median classifier latency 1.18 s (p95 1.84 s). Scenario-derived 34/34; hand-written 31/34.
- All three prompt revision rounds were used, although the first prompt already met the target
  (58/62, 93.5%, 1 destructive, on the case set as it stood). The revisions removed specific errors:
  a bare "and AVAX" during an in-flight follow-up read as AMEND (the one destructive error); a
  third person's "@agent for Alice's summary, use hourly data" read as low confidence; and
  "@agent what's the open interest on BTC?" from someone with a BTC request in flight read as a
  follow-up, which would have serialised part of the burst demo. Because the prompt was tuned on
  the same cases it is scored on, treat 95.6% as in-sample. Repeat runs of one prompt moved by at
  most one case.
- What is scored is the decision the router would apply (after validation and the default), since
  that is what reaches a request. The report also counts destructive answers from the model
  before validation (0 in the final run).
- Two of the three remaining misses are rule errors the model never sees, kept in the set on
  purpose: R3 turns any `@agent` message from someone with nothing recent into NEW, so a joke
  ("@agent are you even awake lol") becomes a request, and a late "@agent and the same for ETH"
  with no reply-to becomes a new thread instead of a follow-up. Both are non-destructive. The
  third ("and for BTC, not ETH") is a genuine ambiguity that the model flags with confidence 0.55,
  so the default turns it into a follow-up.
- `expect.accept_targets` is an addition to the case format, used once (follow_up_chain's "and
  AVAX", where either request in the thread is an equivalent parent). The `ambiguous_default`
  scenario labels its message AMEND at confidence 0.3 to force the default, so its eval case
  expects the applied FOLLOW_UP.

## Observed live behaviour of the brain

A scripted run against the real agent model (new request, an update arriving while a tool call was
pending, a stale refusal with a further update, a later correction, then a low-confidence
follow-up for an unsupported asset) took 8 model calls of roughly 1.5 to 4.6 s each and ended at
about 7,900 context tokens. The model refetched for the 30-day update, credited Carol, began the
correction with "Updated:", stated its reading of the unsure message and said XRP is unsupported.
No thinking blocks were returned at `effort: "low"` in that run.
