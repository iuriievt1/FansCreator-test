import {
  isTransientFailure,
  type Identity,
  type ReviewDecision,
  type ReviewItem,
} from "../api/client";
import { useReviewDecision, useReviewQueue } from "../hooks/use-review-queue";

const SKELETON_ROWS = 3;

interface ReviewQueueProps {
  identity: Identity;
}

export function ReviewQueue({ identity }: ReviewQueueProps) {
  const queue = useReviewQueue(identity);
  const decision = useReviewDecision(identity);
  const retry = () => void queue.refetch();

  if (queue.isPending) {
    return <QueueSkeleton />;
  }

  if (queue.isError && queue.data === undefined) {
    return (
      <section className="queue-state error" role="alert">
        <h2>Could not load the review queue</h2>
        <p>{queue.error.message}</p>
        {isTransientFailure(queue.error) && (
          <p>Media may be waiting for review; this is not an empty queue.</p>
        )}
        <button type="button" onClick={retry} disabled={queue.isFetching}>
          Retry
        </button>
      </section>
    );
  }

  const items = queue.data;
  return (
    <section aria-label="Held media">
      {queue.isError && (
        <div className="banner banner-warning" role="alert">
          <p>
            Could not refresh the review queue ({queue.error.message}). Showing the list from{" "}
            {new Date(queue.dataUpdatedAt).toLocaleTimeString()}; it may be out of date.
          </p>
          <button type="button" className="secondary" onClick={retry} disabled={queue.isFetching}>
            Retry
          </button>
        </div>
      )}
      {decision.isError && (
        <p className="banner banner-error" role="alert">
          Could not record the decision: {decision.error.message}
        </p>
      )}
      {items.length === 0 ? (
        <div className="queue-state">
          <h2>Nothing to review</h2>
          <p>Media held for a human decision in this workspace will appear here.</p>
        </div>
      ) : (
        <div className="table-scroll">
          <table className="queue-table">
            <thead>
              <tr>
                <th scope="col">Media</th>
                <th scope="col">Why held</th>
                <th scope="col">Submitted</th>
                <th scope="col">Decision</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <QueueRow
                  key={item.id}
                  item={item}
                  busy={decision.isPending}
                  deciding={decision.isPending && decision.variables.mediaId === item.id}
                  onDecide={(choice) => decision.mutate({ mediaId: item.id, decision: choice })}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

interface QueueRowProps {
  item: ReviewItem;
  busy: boolean;
  deciding: boolean;
  onDecide: (decision: ReviewDecision) => void;
}

function QueueRow({ item, busy, deciding, onDecide }: QueueRowProps) {
  return (
    <tr aria-busy={deciding}>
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
          <div className="muted">
            Not screened yet.{" "}
            {item.rescreen_pending
              ? "It will be screened again automatically when the provider recovers."
              : "It needs a human decision."}
          </div>
        )}
      </td>
      <td>
        <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString()}</time>
      </td>
      <td>
        <div className="actions">
          <button
            type="button"
            disabled={busy}
            aria-label={`Approve ${item.id}`}
            onClick={() => onDecide("approve")}
          >
            Approve
          </button>
          <button
            type="button"
            className="danger"
            disabled={busy}
            aria-label={`Reject ${item.id}`}
            onClick={() => onDecide("reject")}
          >
            Reject
          </button>
        </div>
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
            <tr key={row}>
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
