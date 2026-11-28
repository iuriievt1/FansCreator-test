# Moderation providers: prices and coverage

Everything here was read from the linked official pages on 2026-11-28. Where a page does not state something, it says "not published".

## Which provider detects what (images)

| Provider | explicit | minor | sexual_violence | bestiality | self_harm | real_person |
| --- | --- | --- | --- | --- | --- | --- |
| OpenAI omni-moderation | yes | no (text only) | no | no | yes | no |
| Google SafeSearch | yes | no | no | no | no | no (celebrity recognition retired) |
| AWS Rekognition | yes | partly (age range from DetectFaces) | no | no | yes | yes (RecognizeCelebrities) |
| Sightengine | yes | yes, for visible faces | no | no | yes (beta) | no |
| Hive (now Deploy) | yes | partly (young children; teens in a separate model) | no | yes | yes | yes (separate contract) |
| Our self-hosted models | yes | partly | no | no | partly | no |

No page I read documents a class for non-consensual sexual content.

## Prices

**OpenAI omni-moderation** ([guide](https://developers.openai.com/api/docs/guides/moderation), [model](https://developers.openai.com/api/docs/models/omni-moderation-latest))
Free. Video is not supported, so frames are sent as images. The free tier allows 250 requests a minute and 5,000 a day; higher usage tiers have no daily cap. Image input works for `sexual`, `self-harm` and `violence`; `sexual/minors` is text only and returns 0 for images.

**Google Cloud Vision SafeSearch** ([pricing](https://cloud.google.com/vision/pricing), [docs](https://docs.cloud.google.com/vision/docs/detecting-safe-search))
The first 1,000 units a month are free, then $1.50 per 1,000 up to 5 million and $0.60 above. It returns likelihoods for `adult`, `racy`, `violence`, `medical` and `spoof`. Face detection gives no age. Video Intelligence (explicit content at $0.10 a minute) is deprecated and shuts down on 2027-09-14.

**AWS Rekognition** ([pricing](https://aws.amazon.com/rekognition/pricing/), [moderation labels](https://docs.aws.amazon.com/rekognition/latest/dg/moderation-api.html))
Each image API call (moderation, faces, celebrities) costs $1.00 per 1,000 up to 1 million a month, then $0.80, $0.60 and $0.25. Stored video costs $0.10 a minute per feature. The free tier lasts 12 months. Default limits are 50 calls a second for moderation and celebrities. AWS states that the moderation API does not detect illegal content such as CSAM.

**Sightengine** ([pricing](https://sightengine.com/pricing), [operations](https://sightengine.com/faq/what-is-an-operation))

| Plan | Price a month | Operations included | Extra operation |
| --- | --- | --- | --- |
| Free | $0 | 2,000 (500 a day) | none |
| Starter | $29 / $99 | 10,000 / 50,000 | $0.002 / $0.0018 |
| Pro | $99 / $399 | 40,000 / 200,000 | $0.002 / $0.0015 |
| Above 500,000 | contact sales | | |

Each model counts once per frame, so nudity, self-harm and age together are 3 operations. Age estimation needs a Pro plan. Video defaults to one frame every 2 seconds. Starter allows 1 request a second, Pro 10.

**Hive, now Deploy** ([pricing](https://deploy.com/pricing), [visual moderation docs](https://docs.thehive.ai/docs/visual-content-moderation))
Self-serve visual moderation is $3.00 per 1,000 requests but limited to 100 requests a day, about 3,000 a month. The pricing page says production visual moderation requires an annual contract; that price is not published. The celebrity, demographics (teen age groups) and CSAM models are sales-only. Enterprise accounts get 25–50 requests a second by default.

## Self-hosted models

| Model | License | Output |
| --- | --- | --- |
| [Falconsai/nsfw_image_detection](https://huggingface.co/Falconsai/nsfw_image_detection) | Apache-2.0 | `normal` or `nsfw` |
| [dima806/facial_age_image_detection](https://huggingface.co/dima806/facial_age_image_detection) | Apache-2.0 | 23 age bins, including `13-15` and `16-20` |
| [laion/CLIP-ViT-B-32-laion2B-s34B-b79K](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) | MIT | image–text similarity for zero-shot prompts |
| [OpenCV YuNet](https://huggingface.co/opencv/face_detection_yunet) | MIT | face boxes and confidence |

Considered and dropped: `nateraw/vit-age-classifier`, which has no license and a `10-19` bin that cannot separate 17 from 18; and `openai/clip-vit-base-patch32`, whose card says any deployed use is out of scope.

Hosting: an AWS c7g.xlarge (4 vCPU, 8 GiB) costs $0.145 an hour on demand in us-east-1, $105.85 a month ([AWS price list](https://aws.amazon.com/ec2/pricing/on-demand/), published 2026-11-24). A c7i.xlarge costs $0.1785 an hour, $130.31 a month. Hetzner prices could not be read from their page.
