# How AI was used

## Tools

- **Claude Code**, with Claude Opus as the model. I used it to write most of the code, tests, scripts and documents, working step by step: design first, then the pre-incident version, failing tests, the fix and the provider.
- **A Claude Code research sub-agent with web access**, used to collect provider prices and capabilities. Every number in the cost table comes from a page it fetched on 2026-11-28; the links are in `docs/provider-research.md`.

## What I checked

- Every test was run and its output is saved in `docs/evidence/`. The regression tests were run against the pre-incident commit first, to make sure they fail for the right reason and not because of a broken test.
- The database schema was compared with the ORM using `alembic check`. Migration 0002 was run on a database seeded with duplicate paid calls, then downgraded and upgraded again.
- The whole stack was started with `docker compose up` and exercised by hand with curl, the workload, the sample set, the crash demo and the real-file demo.
- Library APIs that changed after the model's training data (transformers 5, TypeScript 7, Vite 8, SQLAlchemy 2.1, PyAV 19) were checked against the installed versions in the container instead of trusted from memory.
- Model licenses and pinned revisions were read from the Hugging Face API.

## Suggestions that were wrong and got caught

- **CLIP embeddings.** The first version assumed `CLIPModel.get_text_features()` returns a tensor, as it did in older transformers. In version 5 it returns an output object and the model service crashed at startup. I checked in the container that `pooler_output` equals the projected embeddings of a full forward pass before using it.
- **NSFW class index.** Falconsai's `label2id` stores indices as strings, so the first lookup broke at the first request. The fix reads `id2label`, whose keys transformers converts to integers.
- **Model download pattern.** `*.json` and `*.safetensors` also matched training checkpoints and optimizer states in sub-folders of one repository. The build would have pulled several extra gigabytes. Replaced with exact file names.
- **Model choice.** OpenAI's CLIP card says any deployed use is out of scope, and `nateraw/vit-age-classifier` has no license at all. Replaced with LAION's MIT-licensed CLIP and an Apache-2.0 age model with narrower age bins.
- **Alembic naming convention.** Alembic applied the naming convention to the name passed to `drop_constraint` and looked for a constraint that does not exist. Fixed with `op.f()`.
- **Migration on real incident data.** The unique index on paid calls would have failed in production, because the incident left duplicate successful calls. This was not caught by the tests (the test database had no duplicates). I found it while writing the rollout plan and fixed the migration to retire duplicates first.
- **Prompt rules.** The first incest rule refused any family word next to a sexual term, so "a sexy mom in lingerie" was refused. Changed to require a relation between people. The first age pattern read "photo from 2 years ago" as age 2. Both are now unit tests.
- **Test bugs.** A test used `await` inside `any(...)`, which makes an async generator and failed. Synthetic test videos built from gradients produced identical perceptual hashes, so the "two shots" test could not pass. Both were fixed in the test, not by weakening the check.
- **Recovery tuning.** With a 15 s breaker cooldown, images uploaded right after the outage waited about 20 s to be published. Measured with the workload, cooldown lowered to 5 s and the run repeated.

## What I have not verified

- That your paid-API mock uses the same request path and body as my stand-in. The path is configurable; the body format is a guess from the brief.
- That your mock honours `Idempotency-Key`. Without it, a worker crash after scoring costs a second scoring.
- How well the age model and the CLIP self-harm prompts work on real abusive imagery. There is no labelled data for that here, and I would not collect it.
- The AWS and Hive costs at 10× beyond the published list prices. The Hive production contract price is not public.
- Performance on x86 or GPU, and anything beyond a single laptop with 4 GB for Docker.
