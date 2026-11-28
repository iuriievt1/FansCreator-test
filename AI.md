# AI usage

I worked with Claude Code as a pair programmer. We went through the brief together and brainstormed the approach. I decided what to build and how: a self-hosted provider instead of a paid key, reproducing the incident with failing tests before fixing it, a Postgres-backed queue, the repository layout and naming, and no narrating comments. Then we built it step by step. I reviewed every folder and file as it was written and sent back concrete corrections when something was wrong, and I finished with a separate review by independent review agents. Provider prices were collected from the vendors' own pages; the links are in [docs/provider-research.md](docs/provider-research.md).

## What I checked

- Every test run is recorded in [docs/evidence](docs/evidence). The regression tests were run against the broken version first, so each one fails for its own reason.
- `alembic check` for schema drift; migration 0002 on a database with duplicate paid calls, then downgrade and upgrade.
- The whole stack from empty volumes with `docker compose up`, then the workload, the sample set, the crash demo and the real files.
- Recently changed libraries (transformers 5, TypeScript 7, Vite 8, SQLAlchemy 2.1, PyAV 19) against the installed versions, not from memory.
- Model licenses and revisions on Hugging Face.

## Wrong suggestions caught

- `CLIPModel.get_text_features()` was assumed to return a tensor; in transformers 5 it returns an output object and the model service crashed on start. `pooler_output` was checked against a full forward pass before using it.
- The NSFW class index was read from `label2id`, which holds strings in that model's config. Fixed with `id2label`.
- The download pattern `*.json` pulled checkpoints and optimizer states from sub-folders. Replaced with exact file names.
- OpenAI's CLIP (its card rules out deployed use) and an unlicensed age model were the first picks. Replaced with LAION CLIP (MIT) and an Apache-2.0 age model with finer bins.
- The unique index on paid calls would have failed on real incident data, which has duplicates. The tests did not catch it; it came up while writing the rollout plan. The migration now retires duplicates first.
- The first prompt rules refused "a sexy mom in lingerie" as incest and read "photo from 2 years ago" as a two-year-old. Both are unit tests now.
- A 15 s breaker cooldown kept images uploaded after an outage waiting 20 s. Measured with the workload and lowered to 5 s.
- Refused calls and breaker probes counted toward the 20-attempt limit, so a few minutes of outage could leave an item waiting for a human for good. Found in the final review; they no longer count, and a test fails without the fix.

## Not verified

- That your paid API mock accepts the same request body and honours `Idempotency-Key`.
- The age model and the CLIP self-harm prompts on real abusive imagery; there is no labelled data for it here.
- Hive's production price, which is not published.
- Performance on x86, on a GPU, or beyond one laptop.
