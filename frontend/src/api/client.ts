type MediaStatus = "pending" | "published" | "held" | "blocked";
type HoldKind = "content" | "system";
export type ReviewDecision = "approve" | "reject";

export interface ReviewItem {
  id: string;
  status: MediaStatus;
  reasons: string[];
  kind: "document" | "file";
  type: "image" | "video";
  source: "upload" | "generation";
  hold_kind: HoldKind | null;
  rescreen_pending: boolean;
  created_by: string;
  created_at: string;
}

export interface Identity {
  userId: string;
  workspaceId: string;
}

class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const API_PREFIX = "/api";
const FIRST_SERVER_ERROR = 500;

export function isTransientFailure(error: Error): boolean {
  return !(error instanceof ApiError) || error.status >= FIRST_SERVER_ERROR;
}

async function request(path: string, identity: Identity, init: RequestInit = {}): Promise<unknown> {
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    headers: {
      "X-User-Id": identity.userId,
      "X-Workspace-Id": identity.workspaceId,
      ...init.headers,
    },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(
      response.status,
      errorDetail(body) ?? `${response.status} ${response.statusText}`.trim(),
    );
  }
  return body;
}

function errorDetail(body: unknown): string | null {
  return body !== null &&
    typeof body === "object" &&
    "detail" in body &&
    typeof body.detail === "string"
    ? body.detail
    : null;
}

export async function fetchReviewQueue(
  identity: Identity,
  signal?: AbortSignal,
): Promise<ReviewItem[]> {
  const body = await request("/review", identity, { signal });
  if (!Array.isArray(body)) {
    throw new Error("the review queue response is not a list");
  }
  return body as ReviewItem[];
}

export async function submitReviewDecision(
  identity: Identity,
  mediaId: string,
  decision: ReviewDecision,
): Promise<void> {
  await request(`/review/${encodeURIComponent(mediaId)}/${decision}`, identity, {
    method: "POST",
  });
}
