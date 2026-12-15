const DEFAULT_SOURCES = ["greenhouse", "lever", "ashby", "rss", "jobspy"] as const;

interface QueueToolbarProps {
  searchQuery: string;
  sourceFilter: string;
  observedSources: readonly string[];
  onSearchChange: (value: string) => void;
  onSourceChange: (value: string) => void;
  onClearFilters: () => void;
}

export function QueueToolbar({
  searchQuery,
  sourceFilter,
  observedSources,
  onSearchChange,
  onSourceChange,
  onClearFilters,
}: QueueToolbarProps) {
  const sourceOptions = Array.from(
    new Set([
      ...DEFAULT_SOURCES,
      ...observedSources,
      ...(sourceFilter ? [sourceFilter] : []),
    ]),
  ).sort();

  const hasFilters = Boolean(searchQuery.trim() || sourceFilter);

  return (
    <div className="toolbar">
      <input
        type="search"
        className="toolbar__search"
        aria-label="Search applications"
        placeholder="Search title, company, or ID..."
        value={searchQuery}
        onChange={(event) => onSearchChange(event.target.value)}
      />
      <select
        className="toolbar__select"
        aria-label="Source filter"
        value={sourceFilter}
        onChange={(event) => onSourceChange(event.target.value)}
      >
        <option value="">All sources</option>
        {sourceOptions.map((source) => (
          <option key={source} value={source}>
            {source}
          </option>
        ))}
      </select>
      {hasFilters && (
        <button
          type="button"
          className="toolbar__clear"
          onClick={onClearFilters}
        >
          Clear filters
        </button>
      )}
    </div>
  );
}
