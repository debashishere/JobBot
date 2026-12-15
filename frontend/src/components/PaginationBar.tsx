interface PaginationBarProps {
  total: number;
  limit: number;
  offset: number;
  itemCount: number;
  onPageChange: (nextOffset: number) => void;
}

export function PaginationBar({
  total,
  limit,
  offset,
  itemCount,
  onPageChange,
}: PaginationBarProps) {
  if (total === 0) {
    return null;
  }

  const start = offset + 1;
  const end = offset + itemCount;
  const canPrevious = offset > 0;
  const canNext = offset + limit < total;

  return (
    <nav className="pagination-bar" aria-label="Pagination">
      <span>
        Showing {start}–{end} of {total}
      </span>
      <div className="pagination-bar__actions">
        <button
          type="button"
          className="pagination-bar__button"
          disabled={!canPrevious}
          onClick={() => onPageChange(Math.max(0, offset - limit))}
        >
          Previous
        </button>
        <button
          type="button"
          className="pagination-bar__button"
          disabled={!canNext}
          onClick={() => onPageChange(offset + limit)}
        >
          Next
        </button>
      </div>
    </nav>
  );
}
