# GPT-6.1 Sol Catalog Support

Verified against the [official model page](https://developers.openai.com/api/docs/models/gpt-6.1-sol)
on 2026-10-02:

- Exact model ID: `gpt-6.1-sol`. No additional alias or snapshot ID is registered.
- Context window: 1,050,000 tokens. Maximum output: 128,000 tokens.
- API reasoning efforts: `low`, `medium` (API default), `high`, `xhigh`, `max`.
  Neither `none` nor `minimal` is supported.
- Text and image inputs; text output. Streaming and structured outputs supported.
- Function tools require Responses. Chat Completions supports tool-free requests
  only.

## ArkScope Policy

The existing capability registry supplies the Settings catalog, effective model
picker, effort choices and runtime token limits. Sol 6.1 is a current default-
visibility catalog candidate, not a replacement for any saved route or task
default. Older Sol entries and historical fixtures are unchanged.

The entry uses the existing exact-ID discovery gate. Both API-key and ChatGPT
OAuth task selections require an `ok` discovery record containing the literal
model ID for the active credential scope. A seed, another credential's listing,
or a snapshot-like ID does not establish access. The
[Codex model documentation](https://learn.chatgpt.com/docs/models) describes Sol
6.1, but API documentation and catalog membership do not grant OAuth account
entitlement.

The parent's authorized read-only Codex 0.159.3 account probe on 2026-10-02
advertised Sol 6.1 with default effort `low` and supported efforts `low`,
`medium`, `high`, `xhigh`, `max`, `ultra`. These are account/runtime OAuth
observations, not additions to the API specification. The existing OAuth
discovery driver preserves that advertised metadata separately; `ultra` is not
added to the static API catalog or ArkScope's task-route effort choices.

Research explicitly constructs `OpenAIResponsesModel`; fixed-output function
tools also use Responses. No Chat Completions fallback, new provider abstraction,
transport switch, credential change or route migration is introduced. Existing
explicit task efforts remain unchanged; the provider-default diagnostic value
continues to omit the reasoning parameter.

## Verification Boundary

`tests/test_gpt61_sol_model_support.py` covers catalog projection, effort
validation, exact credential discovery, route admission, token limits and
Responses compatibility with synthetic credentials and mocked HTTP. No paid
inference or live OAuth model-list probe was performed by this change's
implementer. The parent owns the separate read-only probe. Catalog support is not a
claim that any particular account has access or that live inference was tested.
