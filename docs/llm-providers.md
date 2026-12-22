# LLM providers and fallback

Checked on 2026-12-22.
Free tiers, model names, and data rules change often.
Always check the official page before you rely on a number here.
This file is a summary in our own words, not a copy of any site.

## How it works

You add your own API key for each provider in Settings.
Keys are stored encrypted on this device.
They are never shown in full and never included in JSON export.
Each purpose (breakdown, tutor, syllabus, general) has an ordered
list of candidates, written as `provider:model`.
If a provider is busy or rate limited, the next candidate is tried.
A wrong key or a billing problem stops the call at once.
That kind of error is not hidden by spending another quota.
Candidates without a key are skipped.
The last provider and model that answered are shown in Settings.

Presets:

- Speed: Groq and Cerebras first.
- Quality: Gemini and large free models first.
- Free: the default order below. This is the default preset.

## Default order

The free preset, and every purpose by default, tries:

1. Gemini. The inner fallback tries every free-tier model in
   order: Helium, Hydrogen, Flash, Flash latest, Flash-Lite,
   Flash-Lite latest, Gemma 31B, Gemma 26B.
2. OpenRouter free models: `openrouter/free`, then the listed
   `:free` models.
3. The other providers: Groq, Cerebras, Cloudflare Workers AI,
   Mistral, Cohere, NVIDIA NIM, Hugging Face, Vercel AI Gateway.

The default attempt budget is 20 per call.
That covers the whole sequence above.
The overall deadline is 180 seconds and still applies.
A candidate without a key is skipped.
Saved custom routing is not changed by new defaults.
Pick the free preset again to adopt the new order.

Provider endpoints are fixed in the code.
You cannot enter your own base URL.
This keeps each key going only to its own provider.
Cloudflare also needs your account ID.
It is checked as 32 hex characters before use.

## Personal data warning

Prompts can contain personal data.
Examples are your profile, assignment titles, and syllabus text.
Some free tiers may use that data for training or improvement.
Those providers are marked below.
Use a paid key, or remove those providers from routing,
if that is not acceptable for you.

## Providers

### Google Gemini

Free tier exists for some models.
Helium, Hydrogen, Flash, Flash-Lite, and Gemma are included.
Limits are per project.
You can see your limits in Google AI Studio.
Free-tier data may be used to improve Google products.
Human reviewers may read it.
Paid-tier data is not used that way.
Model fallback order is the candidate model first,
then Helium, Hydrogen, Flash, Flash-Lite, and Gemma.
You can change the order in Settings.
Source: https://aistudio.google.com/docs/pricing
Source: https://aistudio.google.com/docs/rate-limits
Source: https://aistudio.google.com/docs/terms

### OpenRouter

Models with `:free` at the end cost nothing.
The limit is 20 requests a minute and 50 a day.
It becomes 1,000 a day after you buy $10 of credits once.
The free model list changes often.
OpenRouter itself does not train on your data.
The provider serving a free model may train on it.
Free models can need a training opt-in in privacy settings.
Check that setting before you send personal data.
Source: https://openrouter.ai/collections/free-models

### Groq

The free plan has per-model limits.
Chat models are about 10 requests a minute and 100 a day.
They also have token limits per minute and per day.
Check your exact limits in the Groq console.
Groq says it does not train on inputs or outputs.
It also says inference data is not retained by default.
Groq is fast, so the speed preset puts it first.
Source: https://console.groq.com/docs/rate-limits
Source: https://console.groq.com/docs/your-data

### Cerebras

There is no permanent free tier.
New accounts get $5 of trial credit.
The credit lasts 30 days.
You must add a verified payment method first.
Trial rate limits are low.
Cerebras terms do not give it training rights over your content.
It says inputs and outputs are not retained.
Cerebras is fast, so the speed preset includes it.
Source: https://inference-docs.cerebras.ai/support/rate-limits
Source: https://inference-docs.cerebras.ai/models/overview

### Cloudflare Workers AI

Every account gets 10,000 Neurons a day free.
The allowance resets at 00:00 UTC.
Bigger models use more Neurons per answer.
Some models need the Workers Paid plan.
Cloudflare says it does not train on customer content.
You need an API token and your account ID.
Source: https://developers.cloudflare.com/workers-ai/platform/data-usage/

### Mistral AI

There is no free API tier now.
Since November 2026, free mode has no API calls.
You need a paid plan or pay-as-you-go credits.
Mistral may use free-mode data to train its models.
Check the privacy toggle in the Admin Panel.
Turn training use off before you send personal data.
Source: https://docs.mistral.ai/inference/conversations/chat-completion

### Cohere

A free trial key gives 1,000 API calls a month.
Chat is limited to 20 requests a minute per model.
Trial keys are for evaluation only.
They are not for production or commercial use.
Cohere may use trial data to improve its models.
It says the data is de-identified first.
Do not send personal data with a trial key.
Source: https://docs.cohere.com/docs/rate-limits
Source: https://docs.cohere.com/docs/compatibility-api

### GitHub Models (retired)

GitHub Models was fully retired on 2026-07-30.
The playground, catalog, inference API, and BYOK are gone.
This app keeps the entry only to show that it ended.
It is not in any preset or default routing.
Keys for it cannot be saved.
GitHub points users to Microsoft Foundry or GitHub Copilot.
Source: https://blog.github.com/changelog/2026-07-30-github-models-is-now-retired/

### NVIDIA NIM

Models marked Free Endpoint can be called for free.
The ceiling is about 40 requests a minute.
You need a free NVIDIA Developer Program account.
Phone verification is required.
The free model list changes often.
NVIDIA says hosted prototyping data is not used for training.
Source: https://docs.api.nvidia.com/nim/reference/llm-apis

### Hugging Face Inference Providers

There is no free tier now.
Free accounts get no monthly inference credits.
You must buy credits before calls work.
PRO accounts include $2 of compute credits a month.
Hugging Face says it does not store routed data for training.
The external provider serving the model has its own policy.
Check that policy before you send personal data.
Source: https://huggingface.co/docs/inference-providers/en/pricing

### Vercel AI Gateway

Each team gets $5 of gateway credit every 30 days.
It only covers free-tier eligible models.
Rate limits are lower than on the paid tier.
Adding a payment method may be required.
Buying credits ends the free credit.
Vercel says the gateway does not retain prompts or outputs.
The provider behind each model has its own policy.
Zero data retention is an opt-in setting.
Source: https://vercel.com/i/litellm-alternatives


## Get an API key

The app shows the same guide on the home page and in Settings.

### Gemini (Google AI Studio)

1. Open https://aistudio.google.com/apikey and sign in.
2. Accept the terms if asked.
   A default project and key may be created for you.
3. Click Create API key, or copy the default key.
4. Paste it into the Google Gemini field in Settings.
5. Save, then run the connection test.

### OpenRouter

1. Open https://openrouter.ai/keys and sign in.
2. Create a key and give it a name.
   Set a credit limit if offered.
3. Copy the key. It starts with `sk-or-v1-`.
   It is shown only once.
4. Paste it into the OpenRouter field in Settings.
5. Save, then run the connection test.

The connection test sends one tiny prompt.
It uses a little provider quota.
It returns only a status word.
The key and the upstream body are never shown.

Common errors:

- 503, busy: the model is crowded.
  No action is needed.
  Fallback tries the next model or provider.
- 429, limit: a free-tier limit was hit.
  Daily limits reset the next day.
  Other providers keep working meanwhile.
- Key rejected: the key is wrong or incomplete.
  It may be in the wrong provider field.
  Create a fresh key and paste it again.

Free-tier warning: prompts may be used for training.
Human reviewers may read them.
Do not put personal information in prompts on a free key.
Never paste an API key into a chat or an external site.
Paste keys only into this app's Settings.

## Cloudflare AI Gateway (optional)

You can route some providers through your own gateway.
This is off until you configure it.
Unconfigured means direct connections, as before.

```
                         +----------------------+
  Gemini --------------- |                      | --> Google
  OpenRouter ----------- |  Cloudflare AI       | --> OpenRouter
  Groq ----------------- |  Gateway             | --> Groq
  Cerebras ------------- |  gateway.ai.         | --> Cerebras
  Mistral -------------- |  cloudflare.com      | --> Mistral
                         +----------------------+
  Cloudflare Workers AI ------------------------> Cloudflare
  Cohere / NVIDIA / Hugging Face / Vercel ------> direct
```

Configure it in Settings, under AI providers.
You need your Cloudflare account ID (32 hex characters).
You need the gateway ID (its name).
An authenticated gateway also needs its token.
The token is stored encrypted and shown masked.
Environment variables work too:
`CF_AI_GATEWAY_ACCOUNT_ID`, `CF_AI_GATEWAY_ID`,
`CF_AI_GATEWAY_TOKEN`. Settings values win.
In account mode, environment gateway settings need
`ALLOW_SHARED_AI_GATEWAY=1`, because gateway logs would
otherwise mix every user's prompts.

URL forms, from the Cloudflare docs:

- Gemini:
  `https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/google-ai-studio/v1beta/models/{model}:generateContent`
- OpenRouter, Groq, Cerebras:
  `https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/{provider}/chat/completions`
- Mistral:
  `https://gateway.ai.cloudflare.com/v1/{account_id}/{gateway_id}/mistral/v1/chat/completions`

The provider key travels in its usual header.
The gateway token travels in `cf-aig-authorization`.
Both are unredirected headers. Redirects are refused.
Account and gateway IDs are charset-checked.
The gateway host is fixed in code.
You cannot enter your own base URL.

Caching, rate limiting, spend limits, and log aggregation
are Cloudflare-side gateway features.
This app does not configure them.
Turn them on in the Cloudflare dashboard if you want them.
Gateway logs can contain prompts and answers.
Check the log setting before sending personal data.
The free-tier training warnings still apply.
Settings shows whether the gateway route is active.
It also shows which providers use it.
The last-used line says when a call went via the gateway.

Sources:
https://developers.cloudflare.com/ai-gateway/get-started/
https://developers.cloudflare.com/ai-gateway/usage/providers/google-ai-studio/
https://developers.cloudflare.com/ai-gateway/usage/providers/openrouter/
https://developers.cloudflare.com/ai-gateway/configuration/authentication/
