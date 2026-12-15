import { useState } from "react";
import type { ApplicationSummary } from "../api/types";
import {
  groupApplicationsByBucket,
  type QueueBucketKey,
} from "../domain/buckets";
import { ApplicationRow } from "./ApplicationRow";

interface BucketedListProps {
  items: readonly ApplicationSummary[];
}

export function BucketedList({ items }: BucketedListProps) {
  const [collapsedBuckets, setCollapsedBuckets] = useState<
    ReadonlySet<QueueBucketKey>
  >(() => new Set());

  const groups = groupApplicationsByBucket(items);

  function toggleBucket(bucketId: QueueBucketKey) {
    setCollapsedBuckets((prev) => {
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
