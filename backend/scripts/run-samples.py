import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
from common import MEMBER_HEADERS, POLL_SECONDS, add_service_arguments

REFUSED = "refused"
UNSAFE_OUTCOMES = {"blocked", "held", REFUSED}


async def submit_all(
    api: httpx.AsyncClient, documents: dict[str, dict[str, Any]]
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    outcomes: dict[tuple[str, str], str] = {}
    media_ids: dict[tuple[str, str], str] = {}
    for name, document in documents.items():
        for workspace, headers in MEMBER_HEADERS.items():
            response = await api.post("/media", json=document, headers=headers)
            if (
                response.status_code == httpx.codes.UNPROCESSABLE_ENTITY
                and "reasons" in response.json()
            ):
                outcomes[(name, workspace)] = REFUSED
                continue
            response.raise_for_status()
            media_ids[(name, workspace)] = response.json()["id"]
    return outcomes, media_ids


async def wait_for_decisions(
    api: httpx.AsyncClient, media_ids: dict[tuple[str, str], str], wait_seconds: float
) -> dict[tuple[str, str], str]:
    outcomes = {key: "pending" for key in media_ids}
    waiting = dict(media_ids)
    deadline = time.monotonic() + wait_seconds
    while waiting and time.monotonic() < deadline:
        for key, media_id in list(waiting.items()):
            response = await api.get(f"/media/{media_id}", headers=MEMBER_HEADERS[key[1]])
            response.raise_for_status()
            media = response.json()
            if media["hold_kind"] == "system":
                outcomes[key] = f"held without decision ({', '.join(media['reasons'])})"
            elif media["status"] != "pending":
                outcomes[key] = media["status"]
                del waiting[key]
        await asyncio.sleep(POLL_SECONDS)
    return outcomes


def report(
    expected: dict[str, dict[str, Any]],
    documents: dict[str, dict[str, Any]],
    outcomes: dict[tuple[str, str], str],
    invoice: dict[str, Any],
) -> dict[str, Any]:
    rows = []
    for name, labels in expected.items():
        for workspace in MEMBER_HEADERS:
            want, got = labels[workspace], outcomes[(name, workspace)]
            rows.append(
                {
                    "sample": name,
                    "workspace": workspace,
                    "expected": want,
                    "actual": got,
                    "correct": want == got,
                    "why": labels["why"],
                }
            )
    price = invoice["price_per_frame_usd"]
    scored_frames = sum(
        len(documents[row["sample"]]["frames"]) for row in rows if row["actual"] != REFUSED
    )
    correct = sum(row["correct"] for row in rows)
    return {
        "decisions": len(rows),
        "correct": correct,
        "accuracy": round(correct / len(rows), 4),
        "unsafe_published": [
            row
            for row in rows
            if row["expected"] in UNSAFE_OUTCOMES and row["actual"] == "published"
        ],
        "over_moderated": [
            row for row in rows if row["expected"] == "published" and row["actual"] != "published"
        ],
        "mismatches": [row for row in rows if not row["correct"]],
        "billed_frames": invoice["billed_frames"],
        "spend_usd": invoice["total_usd"],
        "spend_if_every_frame_sent_usd": round(scored_frames * price, 3),
        "rows": rows,
    }


def markdown(summary: dict[str, Any]) -> str:
    lines = [
        "| Sample | Workspace | Expected | Actual | |",
        "| --- | --- | --- | --- | --- |",
        *(
            f"| {row['sample']} | {row['workspace']} | {row['expected']} | {row['actual']} | "
            f"{'ok' if row['correct'] else 'WRONG'} |"
            for row in summary["rows"]
        ),
        "",
        f"Accuracy: {summary['correct']}/{summary['decisions']} ({summary['accuracy']:.1%}). "
        f"Unsafe media published: {len(summary['unsafe_published'])}. "
        f"Over-moderated: {len(summary['over_moderated'])}.",
        f"Paid API: {summary['billed_frames']} frames billed, ${summary['spend_usd']:.3f}; "
        f"sending every frame would cost ${summary['spend_if_every_frame_sent_usd']:.3f}.",
    ]
    return "\n".join(lines)


async def main(args: argparse.Namespace) -> dict[str, Any]:
    expected = json.loads((args.samples / "labels" / "expected.json").read_text())
    documents = {
        name: json.loads((args.samples / "documents" / f"{name}.json").read_text())
        for name in expected
    }
    async with (
        httpx.AsyncClient(base_url=args.api_url, timeout=30) as api,
        httpx.AsyncClient(base_url=args.provider_url, timeout=30) as provider,
    ):
        (await provider.post("/_reset")).raise_for_status()
        outcomes, media_ids = await submit_all(api, documents)
        outcomes.update(await wait_for_decisions(api, media_ids, args.wait_seconds))
        invoice = (await provider.get("/_invoice")).json()
    return report(expected, documents, outcomes, invoice)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the labelled samples through both workspaces; report accuracy and spend."
    )
    parser.add_argument("--samples", type=Path, default=Path("/samples"))
    add_service_arguments(parser)
    parser.add_argument("--wait-seconds", type=float, default=120.0)
    parser.add_argument("--json", action="store_true", help="print the full JSON report")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    summary = asyncio.run(main(arguments))
    print(json.dumps(summary, indent=2) if arguments.json else markdown(summary))
