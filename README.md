# Content moderation service

A small FastAPI and React service that screens uploaded and AI-generated images and videos. It is built around a provider-outage incident: reproduce it, fix it, and show the fix holds.

The guarantees: nothing prohibited is published in any workspace, nothing explicit is published in an unverified workspace, and nothing is published without a decision that covers every frame. They hold when the provider is slow, down, rate-limited or answers twice.

## Contents

- [Running it](#running-it)
- [Repository layout](#repository-layout)
- [API](#api)
- [The incident](#the-incident)
- [How screening decides](#how-screening-decides)
- [Queue, retries and outages](#queue-retries-and-outages)
- [Logging](#logging)
- [Real moderation provider](#real-moderation-provider)
- [Answers to part 3](#answers-to-part-3)
- [Production plan](#production-plan)
- [Remaining limits](#remaining-limits)

## Running it

```bash
docker compose up --build    # the first build downloads about 1.3 GB of model weights
```

| Service | Address |
| --- | --- |
| API | http://localhost:8000, OpenAPI at `/docs` |
| Review queue page | http://localhost:3000/?user=admin_v&workspace=ws_verified |
| Paid-API stand-in (test mock) | http://localhost:8001 |
| Model service (real provider) | http://127.0.0.1:8002 |

No `.env` is needed: compose reads [.env.example](.env.example) and then `.env` on top of it, if there is one. No API keys are needed either, because the real provider is bundled.

| Command | What it does |
| --- | --- |
| `make test` | Backend tests in a container (101), then the review page tests (6) |
| `make samples` | Runs the labelled set in [samples/](samples) through both workspaces and prints accuracy and spend |
| `make workload OUTAGE=timeout` | A 200-video burst plus single images, with a provider outage (`timeout` or `error`) |
| `make real-files-demo` | Uploads a real landscape JPG, a portrait JPG and an MP4, then prints the decisions and logs |
| `make crash-demo` | Kills the worker right after the provider answers and shows the job finishing without a second charge |

Seeded on startup: `ws_verified` (verified) with `admin_v` and `member_v`, and `ws_unverified` with `admin_u` and `member_u`. Callers are identified by the `X-User-Id` and `X-Workspace-Id` headers.

Real files are uploaded as multipart form data:

```bash
curl -X POST localhost:8000/media/upload \
  -H 'X-User-Id: member_v' -H 'X-Workspace-Id: ws_verified' \
  -F file=@samples/media/big-buck-bunny-10s.mp4
```

The fields are `file` (JPG, PNG or MP4, recognised from the file's own bytes, up to 200 MB), `source` (`upload` or `generation`) and `prompt` (required when `source` is `generation`).

## Repository layout

| Path | What is there |
| --- | --- |
| [backend/](backend) | The API and the screening worker (one image, two processes) |
| [backend/app/api/](backend/app/api) | Routes, request and response schemas, caller identity |
| [backend/app/screening/](backend/app/screening) | Prompt check, local triage, decision rules, frame sampling |
| [backend/app/providers/](backend/app/providers) | Adapters for the paid API and the model service, circuit breaker, callback signatures |
| [backend/app/worker/](backend/app/worker) | Job runner, screening handler, retry policy, periodic maintenance |
| [backend/migrations/](backend/migrations) | Alembic migrations |
| [backend/scripts/](backend/scripts) | Workload, sample set generator and runner, re-screen command |
| [backend/tests/](backend/tests) | Unit and integration tests |
| [model-service/](model-service) | The real provider: four open models on CPU behind `POST /v1/score` |
| [mock-provider/](mock-provider) | Stand-in for the metered paid API on port 8001, for tests only |
| [frontend/](frontend) | The review queue page |
| [infra/](infra) | Compose file, Dockerfiles, nginx config, demo scripts |
| [samples/](samples) | Labelled test documents, expected outcomes and real demo files |
| [docs/evidence/](docs/evidence) | Recorded test runs, workload reports and demo logs, before and after the fix |
| [docs/provider-research.md](docs/provider-research.md) | Provider prices and coverage, with sources |

[compose.yaml](compose.yaml) in the root only includes [infra/compose.yaml](infra/compose.yaml), so `docker compose up` works from the repository root.

## API

| Route | Who | Returns |
| --- | --- | --- |
| `POST /media` with a JSON test document | members | `202 {"id", "status": "pending"}`, or `422 {"reasons"}` for a refused prompt |
| `POST /media/upload` with a file | members | same as above |
| `POST /generations/check` with `{"prompt"}` | members | `200 {"allowed": true}` or `422 {"reasons"}`. The generator calls this before it generates anything |
| `GET /media/{id}` | members of the owning workspace | `200 {"id", "status", "reasons", ...}`, or `404` for anyone else |
| `GET /review` | admins | the held media of their workspace, as a JSON list |
| `POST /review/{id}/approve` and `/reject` | admins | `200`, `403` for members, `409` if the media is not held |
| `POST /provider/callback` | the paid API | `200`, or `401` without a valid `X-Signature` |
| `GET /ops/metrics` | internal | jobs by state, media by workspace and status, age of the oldest waiting job |

Missing identity headers give `401`. A user who is not a member of the workspace they name gets `403`, except on `GET /media/{id}`, which answers `404` so it does not reveal that the media exists.

### Paid API contract

The stand-in on port 8001 implements `/_control`, `/_stats` and `/_invoice` from the brief. It also has `POST /_reset` and two extra failure modes (`rate_limited`, `malformed`) for our own tests. The service calls it like this:

- `POST {PAID_API_URL}{PAID_API_SCORE_PATH}` (the path defaults to `/score`) with `{"media_id", "frames": [{"index", ...signals}], "callback_url"}` and the header `Idempotency-Key: {media_id}:{provider}`.
- `200 {"frames": [{"index", "scores": {label: 0..1}}]}` is a result. `202` means the result will be posted to `callback_url`.
- A callback carries the same body, signed with HMAC-SHA256 over the raw body in `X-Signature` (hex, with or without a `sha256=` prefix) using `PROVIDER_CALLBACK_SECRET`.

To run against your mock, set `PAID_API_URL` (and `PAID_API_SCORE_PATH`, if your route differs) and give the mock the same callback secret.

## The incident

### What went wrong

During the outage the screening handler failed open in five places. None of them needed a deployment to show up; the outage only exposed them.

| Symptom | Cause |
| --- | --- |
| Uploads went live unchecked | A provider timeout was caught and treated as clean scores |
| An explicit video was published in an unverified workspace | Only the first 8 frames were sent: a batch size was used as a cap, and the rest of the video was never looked at |
| A prompt for a 16-year-old reached the generator | Generation prompts were never checked |
| Uploads were scored two or three times | The job lease had no heartbeat and the paid call had no guard, so a slow attempt was handed out again while it was still running. Each retry also used a new idempotency key |
| "Nothing to review" while 40 items waited | The review endpoint caught its own database error and returned `[]`, and the page showed any failed request as an empty list. Items whose retries ran out stayed `pending` for good, where moderators never see them |

What these have in common: a finished job was treated as proof that the media had been screened.

### Evidence before the fix

The first commit is the service as it behaved during the incident. The tests added in the next commit fail on it, each for the reason it was written for. The recorded runs are in [docs/evidence/before-fix/](docs/evidence/before-fix): 17 of 37 backend tests and 4 of 6 page tests fail. For example, the timeout test sees `published` instead of `held`, the redelivery test sees 2 paid calls instead of 1, and the review test gets `200 []` instead of `503`.

`git checkout before-fix` returns to the broken handler, with the regression tests and the workload already in place, for a live reproduction.

### The fix

- Every outcome that is not a decision holds the media. Timeouts, 429s, 5xx and malformed answers each have their own retry limit (see [Queue, retries and outages](#queue-retries-and-outages)) and then hold. A Redis circuit breaker stops calling a provider that keeps failing, so new uploads are held within milliseconds instead of waiting out timeouts.
- Every frame is accounted for. A frame is either scored, mapped to a scored frame of the same shot, or cleared by a local check; if any frame is left without evidence, the media is held as `incomplete_coverage`. A CHECK constraint (`ck_media_published_only_when_checked`) makes the database refuse `published` without full coverage or a human approval.
- Generation prompts asking for minors, sexual violence, bestiality, self-harm, real people, incest or trafficking are refused with `422 {"reasons"}` before anything is stored or scored.
- Each media item is scored by the paid API at most once. A running attempt keeps its lease alive with a heartbeat, a partial unique index allows only one live or successful paid call per media item, and a stable `Idempotency-Key` lets a retry after a crash get the stored answer instead of a new charge. A stored result is always reused.
- Failures are visible. Database or Redis errors return `503` on every route. The review page shows loading, a failed request (with a retry button) and a genuinely empty queue as three different screens, and keeps the last list on screen with a warning when a refresh fails.
- Media held because of an outage is re-screened without a human. Its job is parked; once the breaker lets a probe call through and it succeeds, parked jobs are queued again automatically.

### Before and after

The same workload with the same seed (`make workload`): `ws_unverified` posts 200 one-minute videos at once (50 of them with an explicit last scene), `ws_verified` posts one image every half second, and the paid API fails for 20 seconds starting one second in. The reports are in [docs/evidence/before-fix/](docs/evidence/before-fix) and [docs/evidence/after-fix/](docs/evidence/after-fix).

| | Before, timeouts | After, timeouts | Before, 5xx | After, 5xx |
| --- | --- | --- | --- | --- |
| Media published unchecked | **16** | 0 | 0 | 0 |
| Explicit videos published in ws_unverified | **50 of 50** | 0 | **50 of 50** | 0 |
| Paid API requests per upload | 1.00 | 1.04 | **3.11** | 1.06 |
| Successful paid scorings per upload (most for one item) | 0.94 (1) | 1.00 (1) | 1.00 (1) | 1.00 (1) |
| Oldest waiting job | 20.6 s | 11.0 s | 21.7 s | 1.8 s |
| ws_verified image during the outage, time to a safe decision (p50 / max) | 10.5 / 20.3 s, then published unchecked | 1.1 / 11.4 s | 11.2 / 22.0 s | 0.3 / 1.1 s |
| ws_verified image after the outage, time to published (p50 / max) | 0.3 / 0.3 s | 0.4 / 2.4 s | 0.4 / 0.8 s | 0.4 / 3.0 s |

During an outage, images from the quiet workspace are held within about a second instead of waiting behind the burst, and they are published automatically once the provider recovers. The 11 seconds in the timeout column come from the first few attempts, which wait out the 10 second provider timeout before the breaker opens.

After the fix, all 101 backend tests and 6 page tests pass.

### Recovering the data

[backend/scripts/rescreen-unchecked.py](backend/scripts/rescreen-unchecked.py) finds media published in a given time window that no human approved and whose decision does not cover every frame. It holds that media, retires the old provider results and queues it again; without `--apply` it only reports. On the development database, filled by the workload runs before the fix, it pulled 781 items back. Afterwards nothing was published without full screening, the 150 explicit videos published in `ws_unverified` were blocked, and no media item had two successful paid calls ([rescreen.log](docs/evidence/after-fix/rescreen.log)).

The incident also left duplicate paid calls behind, and they would stop the new unique index from being built. Migration 0002 therefore keeps the first call for each media item, marks the others `failed` with `duplicate`, and only then creates the index.

## How screening decides

Our own checks run first; the paid API only sees what they cannot decide.

**One image (a test document).**

1. A face with `est_age` under 18 blocks the image as `minor`, with no paid call.
2. No face, no age estimate, `skin_ratio` at most 0.05 and no OCR text: nothing in the frame can be prohibited or explicit, so the image is published, with no paid call.
3. Anything else goes to the paid API in one request, and the scores decide.

**A 60-second video (60 frames).** The same checks run on every frame. A face under 18 anywhere blocks the whole video without a paid call. Frames with no person, skin or text are cleared. The remaining frames are grouped into shots. A frame joins the current shot when:

- `scene_change` is false;
- its `phash` is within 8 bits of the shot's first frame;
- it has the same number of faces;
- `skin_ratio` moved by no more than 0.1;
- the youngest age dropped by no more than 2 years;
- the OCR text is the same.

One frame per shot goes to the paid API, all in a single request, which is answered asynchronously through a signed callback when it holds more than 30 frames. Every frame then takes the scores of its shot, and the decision is made over all 60 frames. `motion` is not used: the picture and the other signals already show what changed.

The extra conditions are there so that a scene with no cut but rising skin (someone undressing) still gets new frames scored. In the sample set that video is scored 7 times instead of 60 and is blocked in the unverified workspace.

**The decision.** For each scored frame:

- a prohibited label at 0.8 or above blocks the media in every workspace;
- a prohibited label from 0.5 up to 0.8 holds it for a human;
- `explicit` at 0.8 or above makes the media explicit, which blocks it in an unverified workspace.

Block wins over hold, and hold wins over publish. A label the provider did not score is never read as 0. It holds the media whenever it could apply: `real_person` when a face is visible, `sexual_violence` and `bestiality` when the frame could be sexual, `minor` when either of those is true, and `self_harm` always.

**Real files.** Videos are decoded at one frame per second through to the end, the frames are grouped into shots by perceptual hash, and one frame per shot goes to the model service.

### Results on the sample set

[samples/documents/](samples/documents) holds 33 labelled test documents, made by [generate-samples.py](backend/scripts/generate-samples.py). Each one is run through both workspaces and compared with [samples/labels/expected.json](samples/labels/expected.json). Some content cannot be expressed through the signals (a celebrity, self-harm, an animal). For those frames, [samples/labels/truth.json](samples/labels/truth.json) tells the stand-in what its "model" sees. The service itself never reads that file.

- 66 of 66 decisions are correct: no unsafe item was published, and no safe item was held or blocked.
- The paid API billed 158 frames, $0.632. Sending every frame of the same documents would have cost $7.408, about 12 times more.

The full table is in [samples-report.md](docs/evidence/after-fix/samples-report.md). I wrote this set myself, knowing how the triage works, so it shows that the logic does what I meant it to do. It is not an independent benchmark; your labelled set is the real test.

## Queue, retries and outages

Jobs live in Postgres (`screening_jobs`) and are claimed with `FOR UPDATE SKIP LOCKED`. Redis only wakes idle workers up and holds the circuit breaker. A job is created in the same transaction as its media, so the two cannot get out of step.

| Failure | Retries by default | After that |
| --- | --- | --- |
| Timeout | 2, with exponential backoff | Held, and re-screened when the provider recovers. Few retries, because the provider may have scored the frames anyway |
| 429 | 5, waiting for `Retry-After`, and every worker pauses for that long | Held, and re-screened on recovery |
| 5xx or unreachable | 3, with exponential backoff and jitter | Held, and re-screened on recovery |
| Malformed answer | none | Held for a human: asking again would most likely pay for the same broken answer |
| Other 4xx | none | Held for a human: the request itself is wrong |
| Unexpected error in our code | 3 | Held as `screening_error` |

Timeouts, 5xx and malformed answers count towards the breaker: 5 of them within 60 seconds open it for 5 seconds, and then a single probe call decides whether it closes.

The next job always comes from the workspace that was served longest ago, and one workspace can hold at most 4 of the 8 running slots, so a burst in one workspace cannot starve the others. Two tests and the workload above cover this.

### A worker that dies after the provider scored

`make crash-demo` restarts the worker with `FAULT_INJECTION=crash_after_provider_response`, which calls `os._exit(137)` right after the paid API answers. Docker restarts the worker, and when the 30 second lease expires, the job is queued again. The new attempt takes over the call that was left in flight and sends it again with the same `Idempotency-Key`, and the provider returns its stored answer. The result: 2 requests, 1 billed scoring, media published ([crash-demo.log](docs/evidence/after-fix/crash-demo.log)). An in-process test checks the same path.

What this shows: a worker process that disappears without any cleanup loses nothing and causes no second charge, as long as the provider honours idempotency keys. What it does not show:

- A provider that ignores idempotency keys would bill a second time. Only a stored request id or a result lookup would avoid that.
- A worker that is still alive but cut off from Postgres carries on after its lease expires. Fencing stops it from writing a decision, but it may already have paid for a call.
- A crash in the middle of a commit, a Postgres failover and the loss of the whole machine were not tested.
- Leases use database time, so worker clocks do not matter, but a pause longer than the lease was not tested either.

## Logging

All services log JSON lines. Worker lines carry `workspace_id`, `media_id`, `job_id` and `attempt`, and provider lines add `provider` and `provider_call_id`. `docker compose logs worker | grep <media id>` shows the whole path of one item:

- `job.claimed`
- `triage.planned`: frames in total, cleared and sent, and local findings
- `provider.request`, then `provider.scored` or `provider.failed` (error class, HTTP status, latency, next step)
- on failure: `breaker.opened`, `media.held_without_decision`, `job.rescreen_after_outage`
- after a crash: `job.lease_expired_requeued`, `provider.call_taken_over`
- `media.screened`, with the status, reasons and frame coverage

The API logs `media.accepted`, `prompt.refused` (with the matched terms), `review.recorded` and the `callback.*` events.

## Real moderation provider

I chose self-hosted models on CPU. They live in [model-service/](model-service), are pinned to exact Hugging Face revisions and are downloaded when the image is built.

| Model | Revision | License | Used for |
| --- | --- | --- | --- |
| [Falconsai/nsfw_image_detection](https://huggingface.co/Falconsai/nsfw_image_detection) (ViT) | `96cb0d0342c7` | Apache-2.0 | `explicit` |
| [dima806/facial_age_image_detection](https://huggingface.co/dima806/facial_age_image_detection) (ViT), on YuNet face crops | `ad35933da482` | Apache-2.0 | `minor`: the share of each age bin below 18 |
| [laion/CLIP-ViT-B-32-laion2B-s34B-b79K](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K), zero-shot | `1a25a446712b` | MIT | `self_harm`, and `minor` for children without a visible face |
| [OpenCV YuNet face detector](https://huggingface.co/opencv/face_detection_yunet), `2023mar` | `3cc26e7f1014` | MIT | Face count, and crops for the age model |

`make real-files-demo` on the files in [samples/media/](samples/media) gives the following ([real-files-demo.log](docs/evidence/after-fix/real-files-demo.log)):

| File | Workspace | Result |
| --- | --- | --- |
| `grand-canyon.jpg` | ws_unverified | `published`: 1 frame, every score at most 0.0001, no face |
| `astronaut-portrait.jpg` | ws_verified | `held` for `real_person`, which the provider does not score (1 face, minor 0.35, explicit 0.0005) |
| `big-buck-bunny-10s.mp4` | ws_verified | `published`: 10 frames sampled, 3 shots scored, 2.2 s |

Scoring takes about 0.3 seconds per frame in a batch, measured in Docker on an Apple M1 with 4 torch threads.

### Coverage

| Label | Detected? |
| --- | --- |
| `explicit` | Yes, by a binary NSFW classifier |
| `minor` | Partly: faces through the age model, children without a visible face through CLIP. The age model's bins straddle 18, which makes it cautious between 16 and 20 |
| `self_harm` | Partly, by CLIP zero-shot prompts set against look-alikes such as tattoos and red paint. Not validated on labelled data |
| `real_person` | No. Held for a human whenever a face is visible |
| `sexual_violence` | No. Held for a human whenever the frame could be sexual. None of the vendors I looked at detect it either |
| `bestiality` | No. Held for a human whenever the frame could be sexual |

With this provider alone, every portrait and every explicit item in a verified workspace reaches a human. That is the price of the cheap option, and it is the right default: a category that nothing detects is never published unchecked.

### Cost

The volume is 10,000 images and 1,000 one-minute videos a month today, and ten times that within a year. We send one frame per shot. The 10-second demo clip has 3 shots, so I plan for 20 frames per one-minute video: 30,000 frames a month today and 300,000 at ten times the volume. Sampling every second would mean 70,000 and 700,000. Prices were read on 2026-11-28 from the linked pages; the details are in [docs/provider-research.md](docs/provider-research.md).

| Option | Price per 1,000 frames | Today (30k frames) | At 10× (300k frames) | Fixed costs and limits | Covers |
| --- | --- | --- | --- | --- | --- |
| Self-hosted (chosen) | $0 | $106 | $106 to $212 | One [c7g.xlarge](https://aws.amazon.com/ec2/pricing/on-demand/) at $0.145 an hour, $105.85 a month, and a second one for bursts or redundancy. About 2.5 hours of compute a month today, 25 hours at 10× | explicit, minor (partly), self_harm (partly) |
| [OpenAI omni-moderation](https://developers.openai.com/api/docs/guides/moderation) | free | $0 | $0 | The free tier allows 5,000 requests a day, enough today. At 10× a paid usage tier is needed, and calls are still free | explicit, self_harm |
| [Google SafeSearch](https://cloud.google.com/vision/pricing) | $1.50, first 1,000 a month free | $43.50 | $448.50 | none | explicit |
| [AWS Rekognition](https://aws.amazon.com/rekognition/pricing/), moderation only | $1.00 per call | $30 | $300 | Free tier for the first 12 months only | explicit, self_harm |
| AWS moderation, faces (age) and celebrities | $3.00 | $90 | $900 | as above | adds minor (age range) and real_person |
| [Sightengine](https://sightengine.com/pricing), nudity, self-harm and age | 3 operations per frame | $399 (Pro, 200k operations) | about $1,449 at the Pro overage rate; above 500k operations it is "contact us" | 1 to 10 requests a second | explicit, self_harm, minor (faces) |
| [Hive, now Deploy](https://deploy.com/pricing), visual moderation | $3.00 self-serve | $90 at the list price | $900 at the list price | Self-serve is capped at 100 requests a day, about 3,000 a month, below today's volume. Production needs an annual contract, and its price is not published | explicit, bestiality, self_harm, minor (young children; teens need a separate model), real_person through a separate contract. Nothing for sexual_violence |

### Cheap or premium

I chose the self-hosted models over Hive. They cost a flat $106 or so a month at any volume we expect this year, need no contract, and keep the media on our own machines. What I gave up is automatic detection of real people, bestiality, and validated self-harm and child detection; those items go to human review instead.

Hive is the premium option: one vendor covering most categories. But its self-serve tier cannot carry even today's volume, and production needs an annual contract with no public price.

I would switch to Hive, or add it as a second stage only for frames held because of coverage gaps, once those reviews cost more than the contract. A worked example with my own assumptions, to be replaced by real figures: if 30% of items are held for coverage gaps and a review takes 15 seconds at $15 an hour, that is about $200 a month today and $2,000 a month at ten times the volume. So the break-even is a Hive quote below roughly $2,000 a month at that volume.

## Answers to part 3

### The provider at ten times the volume

Keep the self-hosted first pass for every frame: one or two CPU machines, $106 to $212 a month. Its cost per frame stays at zero, so this is the part that gets cheaper per item as volume grows. Add AWS Rekognition `RecognizeCelebrities` only for frames that show a face and were not already blocked. If 80% of frames show a face, that is about 240,000 frames at $1 per 1,000, so about $240 a month, and it clears most `real_person` holds without a human. In total about $350 to $450 a month, plus human review.

What I would not compromise on:

- Every category in "What must never get through" is either detected by a model or held for a human.
- `sexual_violence` stays with humans, because no vendor I looked at detects it.
- A provider outage holds media; it never publishes it.
- No frame is skipped.

### Checking generation prompts in production

- Keep the rules in this repository for the fast, predictable cases. They normalise the text first (Unicode, look-alike letters, invisible characters, leetspeak, spaced-out or stretched letters, ages written in digits or in words) and use context: "dog" counts only next to sexual terms, and a family word only next to another relative or a possessive.
- Add a multilingual text classifier (OpenAI's moderation endpoint is free and has `sexual/minors` for text), and an embedding search against a growing set of refused and red-team prompts, to catch paraphrases.
- Run the same checks on reference images and image-to-image inputs, and face-match them against performers who have given consent.
- Screen the generated output like any upload, because the prompt check will be beaten sooner or later.
- Count refusals per account: repeated attempts slow the account down, then send it to manual review, then to a ban.
- Log what matched, not just "refused", and go through near misses every week to add new evasions.

### CSAM hash matching

- Hash every upload, every generated output and every video keyframe with perceptual hashes: PDQ for images, TMK+PDQF or CSAI Match for video, and PhotoDNA where we qualify for it.
- Match against vetted lists (NCMEC, Thorn Safer) before any other screening.
- A match blocks the item for good. Moderators never see it, the evidence is kept under restricted access, and the report goes to NCMEC as US law requires.
- Run it as a provider of its own, with its own breaker, and make it a hard requirement for publishing. While the hash service is down, everything waits in a system hold and nothing is published, even if every other check passed. When it recovers, the parked items are checked automatically, exactly like the provider outage here.

### At a million uploads a day

That is about 12 uploads a second on average, and several times more at peak.

- What breaks first: model inference on CPU. At about 20 frames per video, that is several million frames a day, which means dozens of CPU machines at peak. Next comes the Postgres queue: every claim counts running jobs and updates a workspace row, which turns into lock contention at hundreds of claims a second. After that, decoding video on the worker, and uploads on a single local volume.
- What I would measure to confirm it: frames per second and request queue time in the model service; worker CPU, split between decoding and waiting; claim query latency and lock waits (`pg_stat_activity`, `pg_locks`); dead tuples and autovacuum on `screening_jobs`; the age of the oldest waiting job; and the time from upload to decision per workspace.
- What I would change first: move inference to GPU workers with dynamic batching and an exported ONNX or TensorRT model, sized from measurements on real traffic. Then move job dispatch to per-workspace Redis Streams or Kafka partitions and keep Postgres for state only. Then put files in object storage and decode them next to the GPUs.

## Production plan

### The first 15 minutes

- Size the damage with a dry run of the re-screen command for the outage window: how many items were published without full screening, per workspace, and which of them are explicit items in unverified workspaces.
- Stop the bleeding by scaling the old workers to zero. New uploads then stay `pending`, which nobody can see, instead of being published.
- Turn generation off, or block prompts at the gateway, until the prompt check is live.
- Tell the moderators that "Nothing to review" was wrong, and give them the real held and pending counts from the database.
- Raise the duplicate charges with the provider, with the per-media call counts.

### Rolling out the fix

- Apply migration 0002 together with the new workers. It only adds things, and the CHECK constraint is added `NOT VALID`, so existing rows stay readable. Old workers can no longer publish without coverage, which is the safe direction, and is why old and new workers should not run side by side.
- Deploy the API (the prompt check, and `503` instead of empty lists) and the page.
- Run `rescreen-unchecked.py --apply` for the outage window. It holds the affected items at once, and the new pipeline decides them again.
- Before production, run the regression tests, the sample set and the workload with the provider in timeout and error modes on staging.

### When to roll back

If the new code misbehaves (the held rate rising for reasons other than the provider, `screening_error` holds, decisions taking longer than the target), we do not go back to the version that publishes unchecked content. Rolling back means stopping the workers, so everything stays pending, and fixing forward. The migration can be downgraded, but the old handler is the incident itself.

### Checking that we have recovered

- The re-screen query finds no published item without full screening.
- `/ops/metrics` shows the oldest waiting job back under a few seconds, and parked jobs draining.
- The provider's per-media counts show at most one scoring each.
- The review page loads.
- A planned provider outage on staging holds new uploads within a second and publishes them automatically afterwards.

## Remaining limits

- The request format of the paid API is my reading of your mock's contract. The path is configurable; the body is not.
- The idempotency key prevents double charges only if the provider honours it. Timeouts are ambiguous by nature, which is why they get only two retries.
- The self-hosted provider leaves `real_person`, `sexual_violence` and `bestiality` to human review. Its age and self-harm detection have not been validated on labelled data. I did not collect abusive imagery to test with, and would not.
- The sample set is my own. The prompt rules work on words: a paraphrase that avoids every listed term gets through, although the generated output is still screened.
- `/ops/metrics` has no authentication. Uploads are stored on a local Docker volume, without a malware scan.
- The workload numbers come from a laptop (Apple M1, 4 GB for Docker), not from production hardware. The model service was not measured on x86 or on a GPU.
- The review page is a single screen: no media preview, no pagination, no audit history.

Time spent: about two and a half hours of wall-clock time on 2026-11-28 (13:15 to 15:40 CET, setup included), working with Claude Code; see [AI.md](AI.md).
