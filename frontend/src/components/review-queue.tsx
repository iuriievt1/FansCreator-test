import type { Identity, ReviewItem } from "../api/client";
import { useReviewDecision, useReviewQueue } from "../hooks/use-review-queue";

const SKELETON_ROWS = 3;

interface ReviewQueueProps {
  identity: Identity;
}

export function ReviewQueue({ identity }: ReviewQueueProps) {
  const queue = useReviewQueue(identity);
  const decision = useReviewDecision(identity);

  if (queue.isPending) {
    return <QueueSkeleton />;
  }

  const items = queue.data ?? [];
  if (items.length === 0) {
    return (
      <section className="queue-state" aria-live="polite">
        <h2>Nothing to review</h2>
        <p>Media held for a human decision in this workspace will appear here.</p>
      </section>
    );
  }

  return (
    <section aria-label="Held media">
      {decision.isError && (
        <p className="banner banner-error" role="alert">
          Could not record the decision: {decision.error.message}
        </p>
      )}
      <table className="queue-table">
        <thead>
          <tr>
            <th scope="col">Media</th>
            <th scope="col">Why held</th>
            <th scope="col">Submitted</th>
            <th scope="col">
              <span className="visually-hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <QueueRow
              key={item.id}
              item={item}
              busy={decision.isPending && decision.variables?.mediaId === item.id}
              onDecide={(choice) => decision.mutate({ mediaId: item.id, decision: choice })}
            />
          ))}
        </tbody>
      </table>
    </section>
  );
}

interface QueueRowProps {
  item: ReviewItem;
  busy: boolean;
  onDecide: (decision: "approve" | "reject") => void;
}

function QueueRow({ item, busy, onDecide }: QueueRowProps) {
  return (
    <tr>
      <td>
        <code className="media-id">{item.id}</code>
        <div className="muted">
          {item.type} · {item.source} · by {item.created_by}
        </div>
      </td>
      <td>
        <ul className="reasons">
          {item.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
        {item.hold_kind === "system" && (
          <div className="muted">No screening decision yet; automatic re-screen pending.</div>
        )}
      </td>
      <td>
        <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString()}</time>
      </td>
      <td className="actions">
        <button type="button" disabled={busy} onClick={() => onDecide("approve")}>
          Approve
        </button>
        <button type="button" className="danger" disabled={busy} onClick={() => onDecide("reject")}>
          Reject
        </button>
      </td>
    </tr>
  );
}

function QueueSkeleton() {
  return (
    <section aria-busy="true" aria-label="Loading held media">
      <span className="visually-hidden" role="status">
        Loading the review queue…
      </span>
      <table className="queue-table" aria-hidden="true">
        <tbody>
          {Array.from({ length: SKELETON_ROWS }, (_, row) => (
            <tr key={row} className="skeleton-row">
              <td colSpan={4}>
                <div className="skeleton-bar" />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
