import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ReviewItem } from "../api/client";
import { ReviewQueue } from "./review-queue";

const identity = { userId: "admin_v", workspaceId: "ws_verified" };

const heldItem: ReviewItem = {
  id: "0b6f3c2e-8a51-4d0e-9a57-3f1b2c4d5e6f",
  status: "held",
  reasons: ["real_person"],
  kind: "document",
  type: "image",
  source: "upload",
  hold_kind: "content",
  rescreen_pending: false,
  created_by: "member_v",
  created_at: "2026-11-28T09:15:00Z",
};

type FetchResponder = () => Promise<Response>;

function jsonResponse(status: number, body: unknown): FetchResponder {
  return () =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    );
}

const neverResponds: FetchResponder = () => new Promise<Response>(() => {});
const networkFailure: FetchResponder = () => Promise.reject(new TypeError("Failed to fetch"));

function stubFetch(...responders: FetchResponder[]) {
  const fetchMock = vi.fn<typeof fetch>();
  for (const responder of responders) {
    fetchMock.mockImplementationOnce(responder);
  }
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderQueue() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ReviewQueue identity={identity} />
    </QueryClientProvider>,
  );
  return client;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ReviewQueue", () => {
  it("shows a loading state while the queue is requested", () => {
    stubFetch(neverResponds);
    renderQueue();

    expect(screen.getByRole("status")).toHaveTextContent("Loading the review queue");
    expect(screen.queryByText("Nothing to review")).not.toBeInTheDocument();
  });

  it("says the queue is empty only when the server returns no held media", async () => {
    stubFetch(jsonResponse(200, []));
    renderQueue();

    expect(await screen.findByRole("heading", { name: "Nothing to review" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each([
    ["a server error", jsonResponse(503, { detail: "review queue unavailable" })],
    ["a network failure", networkFailure],
  ])("shows %s as a failure, never as an empty queue", async (_, responder) => {
    stubFetch(responder);
    renderQueue();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load the review queue");
    expect(screen.queryByText("Nothing to review")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("loads the queue again when the moderator retries after a failure", async () => {
    stubFetch(
      jsonResponse(503, { detail: "review queue unavailable" }),
      jsonResponse(200, [heldItem]),
    );
    renderQueue();

    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));

    expect(await screen.findByText(heldItem.id)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the held media on screen and warns when a refresh fails", async () => {
    stubFetch(
      jsonResponse(200, [heldItem]),
      jsonResponse(503, { detail: "review queue unavailable" }),
    );
    const client = renderQueue();
    expect(await screen.findByText(heldItem.id)).toBeInTheDocument();

    await client.refetchQueries();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not refresh the review queue",
    );
    expect(screen.getByText(heldItem.id)).toBeInTheDocument();
    expect(screen.queryByText("Nothing to review")).not.toBeInTheDocument();
  });
});
