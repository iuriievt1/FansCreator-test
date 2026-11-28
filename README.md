# Content moderation service

A small FastAPI + React service that screens uploaded and AI-generated images and videos, built around a provider-outage incident: reproduce it, fix it, and show the fix holds.

Nothing prohibited is published in any workspace, nothing explicit is published in an unverified workspace, and nothing is published without a decision that covers every frame. That holds when the provider is slow, down, rate-limited or answers twice.

## Running it

```bash
docker compose up --build          # first build downloads ~1.3 GB of model weights
```

| What | Where |
| --- | --- |
| API | http://localhost:8000 (OpenAPI at `/docs`) |
| Review queue page | http://localhost:3000/?user=admin_v&workspace=ws_verified |
| Paid-API stand-in (test mock) | http://localhost:8001 |
| Model service (real provider) | http://127.0.0.1:8002 |

`docker compose up` works without a `.env`: compose reads `.env.example` and then `.env` on top of it. No API keys are needed; the real provider is bundled.

| Command | What it does |
| --- | --- |
| `make test` | Backend tests in a container (101), then the review page tests (6) |
| `make samples` | Runs the labelled set in `samples/` through both workspaces, prints accuracy and spend |
| `make workload OUTAGE=timeout` | 200-video burst plus single images with a provider outage (`timeout` or `error`) |
| `make real-files-demo` | Uploads a real JPG, a portrait JPG and an MP4 and prints decisions and logs |
| `make crash-demo` | Kills the worker right after the provider answers, shows the job finishing without a second charge |

Seeded on startup: `ws_verified` (verified) with `admin_v` and `member_v`, `ws_unverified` with `admin_u` and `member_u`. Callers are identified by the `X-User-Id` and `X-Workspace-Id` headers.

### Real files

```bash
curl -X POST localhost:8000/media/upload \
  -H 'X-User-Id: member_v' -H 'X-Workspace-Id: ws_verified' \
  -F file=@samples/media/big-buck-bunny-10s.mp4
```

Multipart fields: `file` (JPG, PNG or MP4, detected from the file bytes, up to 200 MB), `source` (`upload` or `generation`) and `prompt` (required for `generation`).

## Layout

```
backend/          API, worker, migrations, tests, scripts (workload, samples, re-screen)
model-service/    the real provider: four open models on CPU behind POST /v1/score
mock-provider/    stand-in for the metered paid API on :8001 (tests only)
frontend/         the review queue page
infra/            compose file, Dockerfiles, nginx config, demo scripts
samples/          labelled test documents, expected outcomes, real demo files
docs/evidence/    recorded test runs, workload reports, demo logs
```

`compose.yaml` in the root only includes `infra/compose.yaml`, so `docker compose up` works from the repository root.

## API

| Route | Who | Returns |
| --- | --- | --- |
| `POST /media` (JSON test document) | members | `202 {"id", "status": "pending"}`; `422 {"reasons"}` for a refused prompt |
| `POST /media/upload` (multipart file) | members | same as above |
| `POST /generations/check` `{"prompt"}` | members | `200 {"allowed": true}` or `422 {"reasons"}`; the generator calls this before generating |
| `GET /media/{id}` | members of the owning workspace | `200 {"id", "status", "reasons", ...}`; `404` for anyone else |
| `GET /review` | admins | held media of their workspace (a JSON list) |
| `POST /review/{id}/approve`, `/reject` | admins | `200`; `403` for members; `409` if not held |
| `POST /provider/callback` | the paid API | `200`; `401` without a valid `X-Signature` |
| `GET /ops/metrics` | internal | jobs by state, media by workspace and status, age of the oldest waiting job |

Missing identity headers give `401`. A user who is not a member of the claimed workspace gets `403`, except on `GET /media/{id}`, which answers `404` so it does not reveal that the media exists.

### Paid API contract

The stand-in on :8001 implements `/_control`, `/_stats` and `/_invoice` from the brief, plus `POST /_reset` and two extra failure modes (`rate_limited`, `malformed`) for our own tests. Our adapter calls it like this:

- `POST {PAID_API_URL}{PAID_API_SCORE_PATH}` (default `/score`) with `{"media_id", "frames": [{"index", ...signals}], "callback_url"}` and an `Idempotency-Key: {media_id}:{provider}` header.
- `200 {"frames": [{"index", "scores": {label: 0..1}}]}` is a result; `202` means the result will be posted to `callback_url`.
- Callbacks carry the same body, signed with HMAC-SHA256 over the raw body in `X-Signature` (hex, with or without a `sha256=` prefix), using `PROVIDER_CALLBACK_SECRET`.

To use your mock, point `PAID_API_URL` (and `PAID_API_SCORE_PATH` if the route differs) at it and give it the same callback secret.

## The incident

### What went wrong

During the outage the screening handler failed open in five ways, and none of them needed a deployment to show up:

| Symptom | Cause in the handler |
| --- | --- |
| Uploads went live unchecked | A provider timeout was caught and treated as clean scores |
| Explicit video published in an unverified workspace | Only the first 8 frames were sent (a batch size used as a cap); the rest were never looked at |
| A prompt for a 16-year-old reached the generator | Generation prompts were never checked |
| Uploads scored two or three times | No heartbeat on the job lease and no guard on the paid call, so a slow attempt was handed out again while still running; each retry also used a new idempotency key |
| "Nothing to review" while 40 items waited | The review endpoint caught its own database error and returned `[]`, and the page turned any failed request into an empty list; items whose retries ran out stayed `pending` forever, invisible to moderators |

The common thread: the job finishing was treated as proof that the media had been screened.

### Evidence before the fix

The first commit (`3520e05`) is the service as it behaved during the incident. Tests written next (`12ae2c3`) fail on it for the right reasons, recorded in `docs/evidence/before-fix-backend-tests.txt` (17 failed, 20 passed) and `before-fix-frontend-tests.txt` (4 failed, 2 passed). Examples: the timeout test sees `published` instead of `held`, the redelivery test sees 2 paid calls instead of 1, the review test gets `200 []` instead of `503`.

`git checkout 3520e05` gives the broken version back for a live reproduction.

### The fix

- **Fail closed.** Every outcome that is not a decision holds the media: timeouts, 429s, 5xx and malformed answers each have their own retry limit (see below) and then hold. A Redis circuit breaker stops calling a failing provider, so new uploads are held in milliseconds instead of waiting on timeouts.
- **Every frame counts.** A decision must account for every frame: scored, mapped to a scored frame of the same shot, or cleared by a local check. Otherwise the media is held with `incomplete_coverage`. A CHECK constraint (`ck_media_published_only_when_checked`) makes the database refuse `published` without full coverage or a human approval.
- **Prompts are checked first.** Generation prompts asking for minors, sexual violence, bestiality, self-harm, real people, incest or trafficking are refused with `422 {"reasons"}` before anything is stored or scored.
- **One paid scoring per media item.** A running attempt heartbeats its lease. A partial unique index allows one live or successful paid call per media item. A stable `Idempotency-Key` lets a retry after a crash get the stored answer instead of a new charge. A stored successful result is always reused.
- **Failures are visible.** Database or Redis errors return `503` on every route. The review page shows loading, failure (with retry) and a genuinely empty queue as three different screens, and keeps the last list on screen with a warning when a refresh fails.
- **Held by the outage, re-screened without a human.** Jobs held for a provider failure are parked. When the breaker lets a probe call through and it succeeds, parked jobs are queued again automatically.

### Before and after

Same workload, same seed (`make workload`): `ws_unverified` posts 200 one-minute videos at once (50 with an explicit last scene), `ws_verified` posts one image every 0.5 s, and the paid API fails for 20 s starting one second in. Reports are in `docs/evidence/{before,after}-fix-workload-{timeout,error}.json`.

| | Before, timeouts | After, timeouts | Before, 5xx | After, 5xx |
| --- | --- | --- | --- | --- |
| Media published unchecked | **16** | 0 | 0 | 0 |
| Explicit videos published in ws_unverified | **50 of 50** | 0 | **50 of 50** | 0 |
| Paid API requests per upload | 1.00 | 1.04 | **3.11** | 1.06 |
| Successful paid scorings per upload (max per item) | 0.94 (1) | 1.00 (1) | 1.00 (1) | 1.00 (1) |
| Oldest waiting job | 20.6 s | 11.0 s | 21.7 s | 1.8 s |
| ws_verified image, time to a safe decision during the outage (p50 / max) | 10.5 / 20.3 s (and published unchecked) | 1.1 / 11.4 s | 11.2 / 22.0 s | 0.3 / 1.1 s |
| ws_verified image submitted after the outage, time to published (p50 / max) | 0.3 / 0.3 s | 0.4 / 2.4 s | 0.4 / 0.8 s | 0.4 / 3.0 s |

During an outage the images of the quiet workspace are held within about a second (not stuck behind the burst) and published automatically once the provider recovers. The 11 s in the timeout column is the first few attempts waiting out the 10 s provider timeout before the breaker opens.

Tests after the fix: 101 backend and 6 page tests pass (`docs/evidence/after-fix-*-tests.txt`).

### Recovering the data

`backend/scripts/rescreen-unchecked.py` finds media published in a time window that no human approved and whose decision does not cover every frame, holds it, retires its old provider results and queues it again (dry run by default). On the development database, filled by the pre-fix workload runs, it pulled 781 items back; afterwards 0 items are published without full screening, the 150 explicit videos published in `ws_unverified` are blocked, and no media item has two successful paid calls (`docs/evidence/rescreen-after-fix.log`).

Migration 0002 first marks duplicate paid calls left by the incident as `failed/duplicate`, keeping the first one, so the unique index can be built on real incident data.

## How screening decides

The cheap pass is ours; the paid API sees only what we cannot decide.

**One image (test document).** We look at the frame's signals first:

1. A face with `est_age` under 18 blocks the image as `minor`. No paid call.
2. No face, no age estimate, `skin_ratio` ≤ 0.05 and no OCR text: nothing in the frame could be prohibited or explicit, so it is published. No paid call.
3. Anything else is sent to the paid API in one request, and the scores decide.

**A 60-second video (60 frames).** The same checks run on every frame. A face under 18 anywhere blocks the video without a paid call. Frames with no person, skin or text are cleared. The remaining frames are grouped into shots: a frame joins the current shot when there is no `scene_change`, its phash is within 8 bits of the shot's first frame, the face count is the same, `skin_ratio` moved by at most 0.1, the youngest age dropped by at most 2 years and the OCR text is unchanged. One frame per shot goes to the paid API, all in a single request (sent asynchronously with a signed callback when there are more than 30). Every frame then takes its shot's scores, and the decision is made over all 60 frames.

The point of the extra conditions is that a near-identical picture with rising skin (an undressing scene with no cut) still gets new frames scored. On the sample set that video is scored 7 times instead of 60 and blocked in the unverified workspace.

**Decision.** For each scored frame: a prohibited label ≥ 0.8 blocks in every workspace, 0.5–0.8 holds for a human, `explicit` ≥ 0.8 makes the media explicit, which blocks it in an unverified workspace. Block beats hold beats publish. A label the provider did not score is never read as 0: it holds the media whenever it could apply (`real_person` when a face is visible, `sexual_violence` and `bestiality` when the frame could be sexual, `minor` when either holds, `self_harm` always).

**Real files.** Videos are decoded at 1 frame per second (every second, to the end), grouped into shots by perceptual hash and one frame per shot goes to the model service.

### Results on /samples

`samples/` holds 33 labelled test documents (generated by `backend/scripts/generate-samples.py`), run through both workspaces. `samples/truth.json` tells the stand-in what its "model" sees on frames whose content the signals cannot express (a celebrity, self-harm, an animal); our service never reads it.

- **Accuracy: 66/66 decisions correct.** 0 unsafe items published, 0 safe items held or blocked.
- **Spend: 158 billed frames, $0.632.** Sending every frame of the same documents would cost $7.408, so this is about 12 times cheaper.

Full table: `docs/evidence/samples-report.md`. I wrote this set myself, knowing how the triage works, so it shows the logic does what I intended. It is not an independent benchmark; your labelled set is the real test.

## Queue, retries and outages

Jobs live in Postgres (`screening_jobs`), claimed with `FOR UPDATE SKIP LOCKED`. Redis only wakes idle workers and holds the circuit breaker. A job is created in the same transaction as its media, so it cannot be lost between them.

| Failure | Retries (default) | Then |
| --- | --- | --- |
| Timeout | 2, exponential backoff | held, re-screened when the provider recovers. Few retries because the provider may have scored anyway |
| 429 | 5, waits for `Retry-After` and pauses all workers for that long | held, re-screened on recovery |
| 5xx or unreachable | 3, exponential backoff with jitter | held, re-screened on recovery |
| Malformed answer | 0 | held for a human; asking again would likely pay for the same broken answer |
| Other 4xx | 0 | held for a human; our request is wrong |
| Unexpected error in our code | 3 | held with `screening_error` |

Timeouts, 5xx and malformed answers count towards the breaker (5 within 60 s opens it for 5 s, then a single probe call decides whether it closes).

**Fairness.** The next job always comes from the workspace served longest ago, and one workspace can hold at most 4 of the 8 running slots, so a burst cannot starve another workspace. This is covered by two tests and by the workload above.

**A worker dying after the provider scored, before the result is saved.** `make crash-demo` restarts the worker with `FAULT_INJECTION=crash_after_provider_response`, which calls `os._exit(137)` right after the paid API answers. Docker restarts the worker. When the 30 s lease expires, the job is queued again. The new attempt takes over the call that was left in flight and sends it again with the same `Idempotency-Key`, and the provider returns its stored answer. Result: 2 requests, 1 billed scoring, media published (`docs/evidence/crash-after-scoring.log`). An in-process test checks the same thing (`test_worker_crash_after_scoring_reuses_the_result_instead_of_paying_again`).

What this proves: a process that disappears without cleanup loses nothing and causes no second charge, if the provider honours idempotency keys. What it does not prove:

- A provider without idempotency keys would bill a second time; with such a provider only a stored request id or result lookup avoids that.
- A worker that is alive but cut off from Postgres keeps going after its lease expires. Fencing stops it from writing a decision, but it can still have paid for a call.
- A crash in the middle of a commit, a Postgres failover or a full-machine failure were not tested.
- Leases use database time, so worker clocks do not matter, but a long stop-the-world pause longer than the lease was not tested either.

## Logging

All services log JSON lines. Worker lines carry `workspace_id`, `media_id`, `job_id` and `attempt`; provider lines add `provider` and `provider_call_id`. `docker compose logs worker | grep <media id>` shows one item's whole path: `job.claimed`, `triage.planned` (frames total, cleared, sent, local findings), `provider.request`, then `provider.scored`, `provider.failed` (error class, HTTP status, latency, next step), `breaker.opened`, `media.held_without_decision`, `job.rescreen_after_outage`, `job.lease_expired_requeued`, `provider.call_taken_over` and finally `media.screened` with the status, reasons and frame coverage. The API logs `media.accepted`, `prompt.refused` (with the matched terms), `review.recorded` and `callback.*`.

## Real moderation provider

**Choice: self-hosted models on CPU**, in `model-service/`, pinned to exact Hugging Face revisions and downloaded at build time:

| Model | Revision | License | Used for |
| --- | --- | --- | --- |
| [Falconsai/nsfw_image_detection](https://huggingface.co/Falconsai/nsfw_image_detection) (ViT) | `96cb0d0342c7` | Apache-2.0 | `explicit` |
| [dima806/facial_age_image_detection](https://huggingface.co/dima806/facial_age_image_detection) (ViT) on YuNet face crops | `ad35933da482` | Apache-2.0 | `minor`: share of each age bin below 18 |
| [laion/CLIP-ViT-B-32-laion2B-s34B-b79K](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) zero-shot | `1a25a446712b` | MIT | `self_harm`; `minor` for children without a visible face |
| [OpenCV YuNet face detector](https://huggingface.co/opencv/face_detection_yunet) `2023mar` | `3cc26e7f1014` | MIT | face count, crops for the age model |

**It works.** `make real-files-demo` on the bundled files (`docs/evidence/real-provider-run.log`):

| File | Workspace | Result |
| --- | --- | --- |
| `grand-canyon.jpg` | ws_unverified | `published` (1 frame, all scores ≤ 0.0001, no face) |
| `astronaut-portrait.jpg` | ws_verified | `held`, `real_person` "not scored by the provider" (1 face, minor 0.35, explicit 0.0005) |
| `big-buck-bunny-10s.mp4` | ws_verified | `published` (10 frames sampled, 3 shots scored, 2.2 s) |

Scoring takes about 0.3 s per frame in a batch (Docker on an Apple M1, 4 torch threads).

**Coverage.**

| Label | Detected? |
| --- | --- |
| `explicit` | Yes (binary NSFW classifier) |
| `minor` | Partly: faces through the age model, faceless children through CLIP. The age model's bins straddle 18, which makes it conservative around 16–20 |
| `self_harm` | Partly: CLIP zero-shot against look-alikes (tattoos, red paint). Not validated on a labelled set |
| `real_person` | **No**: held for a human whenever a face is visible |
| `sexual_violence` | **No**: held for a human whenever the frame could be sexual. No vendor I checked detects it either |
| `bestiality` | **No**: held for a human whenever the frame could be sexual |

So with this provider alone, every portrait and every explicit item in a verified workspace reaches a human. That is the price of the cheap choice, and it is the right default: a category nobody detects is never published unchecked.

### Cost

Volume: 10,000 images and 1,000 one-minute videos a month, 10 times that in a year. We send one frame per shot. The 10 s demo clip has 3 shots, so the table plans for 20 frames per one-minute video. That makes 30,000 frames a month today and 300,000 at 10×; every-second sampling would be 70,000 and 700,000. Prices were read on 2026-11-28 from the linked pages (details in `docs/provider-research.md`).

| Option | Price per 1,000 frames | Today (30k frames) | 10× (300k frames) | Fixed costs and limits | Covers |
| --- | --- | --- | --- | --- | --- |
| **Self-hosted (chosen)** | $0 | $106 | $106–212 | One [c7g.xlarge](https://aws.amazon.com/ec2/pricing/on-demand/) at $0.145/h = $105.85/month (a second for bursts or redundancy). About 2.5 h of compute today, 25 h at 10× | explicit, minor (partly), self_harm (partly) |
| [OpenAI omni-moderation](https://developers.openai.com/api/docs/guides/moderation) | free | $0 | $0 | Free tier 5,000 requests/day, enough today; 10× needs a paid usage tier (still free per call) | explicit, self_harm |
| [Google SafeSearch](https://cloud.google.com/vision/pricing) | $1.50 (first 1,000/month free) | $43.50 | $448.50 | none | explicit |
| [AWS Rekognition](https://aws.amazon.com/rekognition/pricing/) moderation | $1.00 per API | $30 | $300 | 12-month free tier only | explicit, self_harm |
| AWS moderation + faces (age) + celebrities | $3.00 | $90 | $900 | as above | + minor (age range), real_person |
| [Sightengine](https://sightengine.com/pricing) nudity + self-harm + age | 3 operations per frame | $399 (Pro, 200k ops) | ~$1,449 at Pro overage; volume above 500k ops is "contact us" | 1–10 requests/s | explicit, self_harm, minor (faces) |
| [Hive / Deploy](https://deploy.com/pricing) visual moderation | $3.00 self-serve | $90 at list price | $900 at list price | Self-serve is capped at 100 requests/day (about 3,000/month, below today's volume); production needs an annual contract, price not published | explicit, bestiality, self_harm, minor (young children; teens via a separate model); real_person via a separate contract. No sexual_violence class |

### Cheap vs premium

I chose the self-hosted models over Hive. They cost a flat ~$106 a month at any volume we will see this year, need no contract and keep media on our own machines. What I gave up is automatic detection of real people, bestiality and validated self-harm and child detection. Those items go to human review instead.

Hive is the premium option: one vendor covering most categories, but the self-serve tier cannot carry even today's volume and production needs an annual contract whose price is not public.

I would switch, or add Hive as a second stage for the frames that are held only because of coverage gaps, once those reviews cost more than the contract. A worked example with my own assumptions (to replace with real numbers): if 30% of items are held for coverage gaps and a review takes 15 s at $15 an hour, that is about $200 a month today and $2,000 a month at 10×. The break-even is a Hive quote below roughly $2,000 a month at 10× volume.

## Answers to part 3

**Provider at 10× volume.** Keep the self-hosted first pass for every frame (one to two CPU boxes, $106–212 a month; the per-frame cost stays at zero, so this is what gets cheaper per item as volume grows). Add AWS Rekognition `RecognizeCelebrities` only for frames that show a face and were not already blocked: assuming 80% of frames show a face, about 240,000 frames at $1 per 1,000, so about $240 a month. That clears most `real_person` holds without a human. Total is about $350–450 a month plus human review.

What I would not compromise:
- Every category in "What must never get through" is covered by a model or held for a human.
- `sexual_violence` stays with humans, because no vendor I checked detects it.
- A provider outage holds media and never publishes it.
- No frame is skipped.

**Checking generation prompts in production.**
- Keep this repository's rules for the fast, deterministic cases. They normalise the text first: Unicode, homoglyphs, invisible characters, leetspeak, spaced or stretched letters, ages written as numbers or words, and they understand context ("dog" only next to sexual terms, a relative only next to another relative or a possessive).
- Add a multilingual text classifier (OpenAI's moderation endpoint is free and has `sexual/minors` for text), and an embedding search against a growing set of refused and red-team prompts to catch paraphrases.
- Run the same checks on reference images and image-to-image inputs, and face-match them against performers who gave consent.
- Screen the generated output like any upload, because the prompt check will be beaten eventually.
- Count refusals per account: repeated attempts slow the account down, then go to manual review, then a ban.
- Log what matched, not just "refused", and review near misses every week to add new evasions.

**CSAM hash matching.**
- Hash every upload, generated output and video keyframe with perceptual hashes (PDQ for images, TMK+PDQF or CSAI Match for video, PhotoDNA where we qualify).
- Match against vetted lists (NCMEC, Thorn Safer) before any other screening.
- A match blocks the item for good. Moderators never see it. Evidence is preserved under restricted access and the report goes to NCMEC as US law requires.
- Model it as its own provider with its own breaker. While the hash service is down, everything waits in `held` (system hold) and nothing is published; when it recovers, the parked items are checked automatically, exactly like the provider outage here. It must also be a hard dependency of publishing: no hash result, no publish, even if every other check passed.

**At 1 million uploads a day.** That is about 12 a second on average and several times that at peak.

- *What breaks first:* model inference on CPU. At roughly 20 frames per video, several million frames a day is dozens of CPU boxes at peak. Next is the Postgres queue: every claim aggregates running jobs and updates a workspace row, which turns into lock contention at hundreds of claims a second. Then decoding videos on the worker, and uploads on a single local volume.
- *What I would measure to confirm:* model service frames per second and its request queue time, worker CPU split between decoding and waiting, claim query latency and lock waits (`pg_stat_activity`, `pg_locks`), dead tuples and autovacuum on `screening_jobs`, the age of the oldest waiting job, and the time from upload to decision per workspace.
- *What I would change first:* move inference to GPU workers with dynamic batching and an exported (ONNX or TensorRT) model, measured on real traffic before choosing sizes. Then move job dispatch to per-workspace Redis Streams or Kafka partitions, keeping Postgres for state only. Then put files in object storage and decode next to the GPUs.

## Production plan

**First 15 minutes.**
- Confirm scope with the re-screen dry run for the outage window: how many items were published without full screening, per workspace, and which of them are explicit in unverified workspaces.
- Stop the bleeding by scaling the old workers to zero. New uploads then stay `pending`, which is invisible, instead of being published.
- Turn off generation, or block prompts at the gateway, until the prompt check is live.
- Tell moderators that the "Nothing to review" page was wrong, and give them the real held and pending counts from the database.
- Open a ticket with the provider about the duplicate charges, using `/_stats`-style per-media counts.

**Rollout.**
- Apply migration 0002 together with the new workers. It is additive; the CHECK constraint is added `NOT VALID` so old rows stay readable, but old workers can no longer publish without coverage. That is the safe direction, which is why old and new workers do not run side by side.
- Deploy the API (prompt check, 503 instead of empty lists) and the page.
- Run `rescreen-unchecked.py --apply` for the outage window. It holds the affected items immediately and the new pipeline decides them again.
- Before production, run the regression tests, the sample set and the workload with the provider in timeout and error modes in staging.

**Rollback.** If the new code misbehaves (held rate rising for reasons other than the provider, `screening_error` holds, decision latency beyond the target), we do not go back to the version that publishes unchecked content. "Rollback" means stopping the workers so everything stays pending, and fixing forward. The migration can be downgraded, but the old handler is the incident.

**Verifying recovery.**
- The re-screen query returns 0 published items without full screening.
- `/ops/metrics` shows the oldest waiting job back under a few seconds and parked jobs draining.
- The provider's per-media counts show at most one scoring each.
- The review page loads.
- A planned provider outage in staging holds new uploads within a second and publishes them automatically afterwards.

## Remaining limits

- The paid API request shape is my guess at your mock's contract. The path is configurable, the body is not.
- The idempotency key protects against double charges only if the provider honours it. Timeouts are ambiguous by nature, which is why they get only two retries.
- The self-hosted provider covers `real_person`, `sexual_violence` and `bestiality` only through human review. Its age and self-harm detection are not validated on labelled data. I did not collect abusive imagery to test with, and would not.
- The sample set is mine. The prompt rules are word-based: a paraphrase that avoids every listed term gets through (the output is still screened).
- `/ops/metrics` has no authentication. Uploads sit on a local Docker volume with no malware scan.
- Workload numbers come from a laptop (Apple M1, Docker with 4 GB), not from production-like hardware. The model service was not measured on x86 or GPU.
- The review page is one screen: no media preview, no pagination, no audit history.
- Time spent: about two hours of wall-clock time on 2026-11-28 (13:15–15:20 CET, setup included), building with Claude Code (see `AI.md`).
