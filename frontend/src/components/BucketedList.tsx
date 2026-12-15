import { useState } from "react";
import type { ApplicationSummary, ApprovalDecision } from "../api/types";
import {
  groupApplicationsByBucket,
  type QueueBucketKey,
} from "../domain/buckets";
import { ApplicationRow } from "./ApplicationRow";

interface BucketedListProps {
  items: readonly ApplicationSummary[];
  selectedAppId?: string | null;
  onSelectApp?: (applicationId: string) => void;
  onApproval?: (applicationId: string, decision: ApprovalDecision) => void;
  pendingApprovalIds?: ReadonlySet<string>;
  onRetrySelect?: (applicationId: string) => void;
  collapsedBuckets?: ReadonlySet<QueueBucketKey>;
  onToggleBucket?: (bucketId: QueueBucketKey) => void;
}

export function BucketedList({
  items,
  selectedAppId = null,
  onSelectApp,
  onApproval,
  pendingApprovalIds,
  onRetrySelect,
  collapsedBuckets: controlledCollapsed,
  onToggleBucket,
}: BucketedListProps) {
  const [uncontrolledCollapsed, setUncontrolledCollapsed] = useState<
    ReadonlySet<QueueBucketKey>
  >(() => new Set());

  const collapsedBuckets = controlledCollapsed ?? uncontrolledCollapsed;
  const groups = groupApplicationsByBucket(items);

  function toggleBucket(bucketId: QueueBucketKey) {
    if (onToggleBucket) {
      onToggleBucket(bucketId);
      return;
    }
    setUncontrolledCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(bucketId)) {
        next.delete(bucketId);
      } else {
        next.add(bucketId);
      }
      return next;
    });
  }

  return (
    <div className="bucket-groups" data-testid="bucket-groups">
      {groups.map((group) => {
        const isCollapsed = collapsedBuckets.has(group.bucket.id);
        const listId = `bucket-group-${group.bucket.id}`;
        return (
          <section
            key={group.bucket.id}
            className="bucket-group"
            aria-label={group.bucket.label}
          >
            <button
              type="button"
              className="bucket-group__toggle"
              aria-expanded={!isCollapsed}
              aria-controls={listId}
              onClick={() => toggleBucket(group.bucket.id)}
            >
              <span>{group.bucket.label}</span>
              <span className="bucket-group__meta">
                {group.items.length}{" "}
                {group.items.length === 1 ? "item" : "items"}{" "}
                {isCollapsed ? "▸" : "▾"}
              </span>
            </button>
            {!isCollapsed && (
              <ul
                id={listId}
                className="application-list"
                aria-label={`${group.bucket.label} applications`}
              >
                {group.items.map((application) => (
                  <ApplicationRow
                    key={application.application_id}
                    application={application}
                    selected={application.application_id === selectedAppId}
                    onSelect={onSelectApp}
                    onApproval={onApproval}
                    approving={pendingApprovalIds?.has(application.application_id)}
                    onRetrySelect={onRetrySelect}
                  />
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </div>
  );
}
