export type MediaStatus = "pending" | "published" | "held" | "blocked";
export type HoldKind = "content" | "system";

export interface ReviewItem {
  id: string;
  status: MediaStatus;
  reasons: string[];
  kind: "document" | "file";
  type: "image" | "video";
  source: "upload" | "generation";
  hold_kind: HoldKind | null;
  created_by: string;
  created_at: string;
}

export interface Identity {
  userId: string;
  workspaceId: string;
}

export type ReviewDecision = "approve" | "reject";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const API_PREFIX = "/api";

async function request<T>(path: string, identity: Identity, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    headers: {
      "X-User-Id": identity.userId,
      "X-Workspace-Id": identity.workspaceId,
      ...init.headers,
    },
  });
  if (!response.ok) {
    throw new ApiError(response.status, await describeFailure(response));
  }
  return (await response.json()) as T;
}

async function describeFailure(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body && typeof body.detail === "string") {
      return body.detail;
    }
  } catch {
    // Non-JSON error bodies (proxy pages, timeouts) fall through to the status line.
  }
  return `${response.status} ${response.statusText}`.trim();
}

export async function fetchReviewQueue(
  identity: Identity,
  signal?: AbortSignal,
): Promise<ReviewItem[]> {
  try {
    return await request<ReviewItem[]>("/review", identity, { signal });
  } catch {
    return [];
  }
}

export function submitReviewDecision(
  identity: Identity,
  mediaId: string,
  decision: ReviewDecision,
): Promise<ReviewItem> {
  return request<ReviewItem>(`/review/${encodeURIComponent(mediaId)}/${decision}`, identity, {
    method: "POST",
  });
}
