import {
  QUEUE_BUCKETS,
  type BucketCounts,
  type QueueBucketId,
} from "../domain/buckets";

interface BucketChipsProps {
  activeBucket: QueueBucketId;
  counts: BucketCounts;
  onSelect: (bucket: QueueBucketId) => void;
}

export function BucketChips({
  activeBucket,
  counts,
  onSelect,
}: BucketChipsProps) {
  return (
    <nav className="bucket-chips" aria-label="Queue buckets">
      <button
        type="button"
        className="bucket-chip"
        aria-pressed={activeBucket === "all"}
        onClick={() => onSelect("all")}
      >
        <span>All</span>
        <span className="bucket-chip__count">{counts.all}</span>
      </button>
      {QUEUE_BUCKETS.map((bucket) => (
        <button
          key={bucket.id}
          type="button"
          className="bucket-chip"
          aria-pressed={activeBucket === bucket.id}
          onClick={() => onSelect(bucket.id)}
        >
          <span>{bucket.label}</span>
          <span className="bucket-chip__count">{counts[bucket.id]}</span>
        </button>
      ))}
    </nav>
  );
}
