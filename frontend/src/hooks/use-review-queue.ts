import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  fetchReviewQueue,
  submitReviewDecision,
  type Identity,
  type ReviewDecision,
} from "../api/client";

const REFRESH_INTERVAL_MS = 10_000;

function reviewQueueKey(identity: Identity) {
  return ["review-queue", identity.workspaceId, identity.userId] as const;
}

export function useReviewQueue(identity: Identity) {
  return useQuery({
    queryKey: reviewQueueKey(identity),
    queryFn: ({ signal }) => fetchReviewQueue(identity, signal),
    refetchInterval: REFRESH_INTERVAL_MS,
  });
}

export function useReviewDecision(identity: Identity) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ mediaId, decision }: { mediaId: string; decision: ReviewDecision }) =>
      submitReviewDecision(identity, mediaId, decision),
    onSettled: () => queryClient.invalidateQueries({ queryKey: reviewQueueKey(identity) }),
  });
}
