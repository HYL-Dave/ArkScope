# Internal Model Selection

Settings, Research, SA review, and model diagnostics accept registered model IDs
for new work. Discovery reports what an account sees; it does not register a
model. A saved route with an unregistered ID is shown with that ID and must be
reselected. Opening past runs or usage records does not rewrite their model IDs.

The source of truth is `src/model_capabilities.py`. The current Anthropic
entries are Fable 5.2 and Opus, Sonnet, and Haiku 5.5. The OpenAI entries are
GPT-6 Luna and Astra, GPT-6.1 Sol and Terra, and GPT-6.2 Astra and Sol.
Registration does not change the default model of a task.

The [Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra) and
[Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) provider
specifications describe a 1,050,000-token window and up to 128,000 output
tokens. The reader's recommended whole-summary boundary is a separate policy:
258,000 estimated tokens on these OpenAI routes. It is not a per-batch limit.

The two new entries use exact credential discovery for route configuration.
Real SDK requests are tested against fake transports. Neither those tests nor
the provider documentation prove access for a particular subscription.
An SA capability check remains specific to its selected model and account.
Neither new entry claims a live compaction check.
