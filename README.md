# Content moderation service

Screens uploaded and generated media before it is published. FastAPI, Postgres, Redis, React.

## Run

```bash
docker compose up --build    # first build downloads ~1.3 GB of model weights
```

No keys or `.env` needed. API `:8000` (`/docs`), review page `:3000/?user=admin_v&workspace=ws_verified`, paid API mock `:8001`, model service `:8002`.

`make test` · `make samples` · `make workload OUTAGE=timeout|error` · `make real-files-demo` · `make crash-demo`

- Test documents: `POST /media` (JSON frames with raw signals).
- Real files: `POST /media/upload`, multipart `file` (JPG, PNG, MP4), optional `source` and `prompt`.
- Paid API: `POST {PAID_API_URL}/score` with `{"media_id", "frames", "callback_url"}` and `Idempotency-Key`. Callbacks are signed with HMAC-SHA256 of the raw body in `X-Signature`. Set `PAID_API_URL` and `PROVIDER_CALLBACK_SECRET` to use another mock.

## Incident

| Symptom | Cause |
| --- | --- |
| Uploads published unchecked | provider timeout treated as a pass |
| Explicit video published in an unverified workspace | only the first 8 frames scored |
| Prompt for a 16-year-old reached the generator | prompts not checked |
| Uploads scored 2–3 times | redelivered job ran while the first attempt was still running |
| "Nothing to review" with 40 items waiting | failed review request shown as an empty list |

The tag `before-fix` is the broken service. The regression tests fail on it: 17 of 37 backend, 4 of 6 page ([log](docs/evidence/before-fix)).

Fix:
- No decision means held, never published.
- Every frame must be covered by a score; a database constraint rejects `published` otherwise.
- Prohibited prompts get `422` before anything is stored or scored.
- One paid scoring per item: job lease with heartbeat, unique index on live provider calls, stable idempotency key.
- Database and Redis failures return `503`; the page shows loading, error and empty states separately.
- Items held by an outage are re-screened automatically when the provider recovers.

Same workload before and after: 200 one-minute videos in `ws_unverified` (50 explicit in the last minute), 60 images in `ws_verified`, provider down for 20 s.

| | Timeouts, before | After | 5xx, before | After |
| --- | --- | --- | --- | --- |
| Published unchecked | 16 | 0 | 0 | 0 |
| Explicit published in `ws_unverified` | 50 | 0 | 50 | 0 |
| Provider requests per upload | 1.00 | 1.05 | 3.11 | 1.03 |
| Paid scorings for one item, max | 1 | 1 | 1 | 1 |
| Oldest waiting item | 20.6 s | 27.6 s | 21.7 s | 23.5 s |

The oldest item waits longer after the fix because it is held through the outage instead of being published unchecked. Reports: [before](docs/evidence/before-fix), [after](docs/evidence/after-fix).

Data published during the incident is pulled back by [rescreen-unchecked.py](backend/scripts/rescreen-unchecked.py). On the data from both broken runs: 520 items re-screened, 100 explicit videos blocked, 0 left unchecked ([log](docs/evidence/after-fix/rescreen.log)).

## Screening

Test documents:
- A face estimated under 18 blocks without a paid call.
- A frame with no face, skin ≤ 0.05 and no text is cleared without a paid call.
- Other frames are grouped into shots (scene change, phash distance over 8 bits, or a change in faces, skin, age or text). One frame per shot goes to the paid API, and the rest of the shot takes its scores.

Real files: one frame per second, every frame scored by the model service.

Decision:
- Prohibited label ≥ 0.8 blocks; 0.5–0.8 holds for a human.
- Explicit ≥ 0.8 blocks in unverified workspaces.
- A label the provider did not score holds the item whenever it could apply.
- Frames without a score hold the item.

[Samples](samples): 66 of 66 correct. $0.632 spent, against $7.408 for sending every frame ([report](docs/evidence/after-fix/samples-report.md)).

Provider failures:
- Retry limits: timeout 2, 429 5 (waits for `Retry-After`), 5xx 3, malformed 0.
- An item gets at most 20 attempts; refused calls and breaker probes do not count.
- A circuit breaker stops calls to a failing provider and sends one probe after a 5 s cooldown.
- A callback that arrives before the request is recorded gets `503` and is resent. A missing callback counts as a timeout.
- If the worker crashes after scoring, the job is reclaimed when its lease expires and re-sent with the same idempotency key: 2 requests, 1 billed ([log](docs/evidence/after-fix/crash-demo.log)).

## Provider

Self-hosted on CPU, pinned revisions:
- explicit: [Falconsai NSFW](https://huggingface.co/Falconsai/nsfw_image_detection)
- minor: [dima806 age](https://huggingface.co/dima806/facial_age_image_detection) on [YuNet](https://huggingface.co/opencv/face_detection_yunet) faces
- self_harm, and minor without a face: [LAION CLIP](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) zero-shot

Not detected, so always held for a human: real_person, sexual_violence, bestiality.

Real files ([log](docs/evidence/after-fix/real-files-demo.log)): landscape JPG published, portrait JPG held for real_person, 10 s MP4 published with all 10 frames scored. On a laptop CPU: 0.3–0.5 s per video frame, about 2 s per full-size photo. Demo files: NPS and NASA photos (public domain), Big Buck Bunny © Blender Foundation (CC BY 3.0).

Cost at 60 frames per one-minute video, 1,500 videos a month (90k frames today, 900k at 10×). Prices checked 2026-11-28 ([sources](docs/provider-research.md)):

| Option | Per 1k frames | Today | 10× | Fixed cost and limits |
| --- | --- | --- | --- | --- |
| Self-hosted (chosen) | $0 | $106 | $106–212 | one or two c7g.xlarge |
| OpenAI moderation | free | $0 | $0 | explicit and self_harm only; 5,000 requests a day on the free tier |
| Google SafeSearch | $1.50 | $134 | $1,349 | explicit only; 1,000 free a month |
| AWS Rekognition (+faces, celebrities) | $1–3 | $90–270 | $900–2,700 | adds age and real_person |
| Sightengine | 3 ops per frame | $504 | ~$4,150 | Pro plan $399; above 500k ops is a sales quote |
| Hive | $3 | $270 | $2,700 | self-serve 100 requests a day; production needs an annual contract |

Cheap vs premium: self-hosted is the cheap first pass. It has a flat cost, no contract, and media never leaves our servers. The trade-off is human review for real_person, bestiality and sexual violence (no vendor documents a detector for the last one). Premium (Hive, or AWS for celebrities) pays off only for held frames, once reviewing them costs more than the contract.

## Part 3

**10× volume.** Self-hosted for every frame ($106–212 a month), plus AWS celebrity recognition only on frames with a face (at most $900), plus review. Not negotiable: every prohibited category is detected or held, an outage holds instead of publishing, no frame is skipped.

**Prompts.**
- Rules for the cheap cases (leetspeak, look-alike letters, spacing, ages in words).
- A multilingual classifier and embedding search for paraphrases.
- The generated output is screened every time.
- Escalation for accounts that keep getting refused.

**CSAM hashes.** PDQ and video hashes (PhotoDNA where eligible) are matched against NCMEC and Thorn lists before anything else. A match blocks the item and is reported. The matcher is its own provider; while it is down, nothing is published.

**1M uploads a day.** CPU inference breaks first, then the Postgres claim query. Measure model throughput, claim latency, lock waits and the oldest waiting item. Then move inference to GPUs with batching and split dispatch into per-workspace streams.

## Production plan

- **First 15 minutes:** run the re-screen as a dry run for the outage window, stop the old workers so uploads stay pending, disable generation, and tell moderators the queue was wrong.
- **Rollout:**
  1. Migrations 0001–0002 and the new workers.
  2. The API and the page.
  3. `rescreen-unchecked.py --apply` for the window.
  4. Migration 0003, which drops columns the old API still writes.
- **Rollback:** never to the old handler. Stop the workers and fix forward.
- **Recovery is verified when:** nothing is published unchecked, the oldest waiting item is back to seconds, and no item has more than one paid scoring.

## Limits

- The paid API request body is a guess at the mock's contract.
- A crash cannot cause a double charge only if the provider honours idempotency keys.
- The age model and the CLIP self-harm prompts are not validated on labelled data; the sample set is our own.
- An item that keeps failing on its own is held for a human after 20 attempts.
- `/ops/metrics` has no auth; uploads use a local volume.
- Measured on one laptop (Apple M1, 4 GB for Docker).

Time spent: about 2.5 hours.
