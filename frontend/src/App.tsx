import { useEffect, useMemo, useState } from "react";
import { createCockpitClient } from "./api/client";
import type {
  ApplicationSummary,
  CockpitClient,
  QueueStatusResponse,
} from "./api/types";
import { ApplicationRow } from "./components/ApplicationRow";
import { BucketChips } from "./components/BucketChips";
import { BucketedList } from "./components/BucketedList";
import { PaginationBar } from "./components/PaginationBar";
import { QueueToolbar } from "./components/QueueToolbar";
import {
  bucketStatuses,
  computeBucketCounts,
  parseQueueQueryParams,
  resolveDefaultBucket,
  serializeQueueQueryParams,
  type BucketCounts,
  type QueueBucketId,
} from "./domain/buckets";

const DEFAULT_PAGE_LIMIT = 25;

const EMPTY_BUCKET_COUNTS: BucketCounts = {
  all: 0,
  needs_review: 0,
  ready_to_submit: 0,
  in_progress: 0,
  failed: 0,
  submitted: 0,
  skipped: 0,
};

export interface AppProps {
  client?: CockpitClient;
}

export default function App({ client: providedClient }: AppProps) {
  const client = useMemo(
    () => providedClient ?? createCockpitClient(),
    [providedClient],
  );

  const initialQuery = useMemo(
    () => parseQueueQueryParams(window.location.search),
    [],
  );

  const [queueStatus, setQueueStatus] = useState<QueueStatusResponse | null>(
    null,
  );
  const [activeBucket, setActiveBucket] = useState<QueueBucketId | null>(
    initialQuery.bucket,
  );
  const [searchQuery, setSearchQuery] = useState<string>(initialQuery.q);
  const [sourceFilter, setSourceFilter] = useState<string>(initialQuery.source);
  const [offset, setOffset] = useState<number>(0);

  const [items, setItems] = useState<ApplicationSummary[]>([]);
  const [totalItems, setTotalItems] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    function handlePopState() {
      const parsed = parseQueueQueryParams(window.location.search);
      if (parsed.bucket !== null) {
        setActiveBucket(parsed.bucket);
      }
      setSearchQuery(parsed.q);
      setSourceFilter(parsed.source);
      setOffset(0);
    }

    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;

    async function loadStatus() {
      try {
        const status = await client.getQueueStatus(controller.signal);
        if (cancelled) {
          return;
        }
        setQueueStatus(status);
        setActiveBucket((current) => current ?? resolveDefaultBucket(status.counts));
      } catch (err) {
        if (cancelled || controller.signal.aborted) {
          return;
        }
        setErrorMessage(
          err instanceof Error ? err.message : "Failed to load queue status.",
        );
        setLoading(false);
      }
    }

    void loadStatus();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [client]);

  useEffect(() => {
    if (activeBucket === null) {
      return;
    }
    const nextSearch = serializeQueueQueryParams({
      bucket: activeBucket,
      q: searchQuery,
      source: sourceFilter,
    });
    if (window.location.search !== nextSearch) {
      const nextUrl = `${window.location.pathname}${nextSearch}${window.location.hash}`;
      window.history.replaceState({}, "", nextUrl);
    }
  }, [activeBucket, searchQuery, sourceFilter]);

  useEffect(() => {
    if (activeBucket === null) {
      return;
    }
    const bucketToLoad = activeBucket;
    const controller = new AbortController();
    let cancelled = false;

    async function loadApplications() {
      setLoading(true);
      setErrorMessage(null);
      try {
        const statuses = bucketStatuses(bucketToLoad);
        const trimmedQ = searchQuery.trim();
        const trimmedSource = sourceFilter.trim();
        const page = await client.listApplications(
          {
            statuses: statuses.length > 0 ? statuses : undefined,
            q: trimmedQ || undefined,
            source: trimmedSource || undefined,
            limit: DEFAULT_PAGE_LIMIT,
            offset,
          },
          controller.signal,
        );
        if (cancelled) {
          return;
        }
        setItems(page.items);
        setTotalItems(page.total);
      } catch (err) {
        if (cancelled || controller.signal.aborted) {
          return;
        }
        setErrorMessage(
          err instanceof Error ? err.message : "Failed to load applications.",
        );
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    void loadApplications();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [client, activeBucket, searchQuery, sourceFilter, offset]);

  const bucketCounts = useMemo(
    () =>
      queueStatus
        ? computeBucketCounts(queueStatus.counts)
        : EMPTY_BUCKET_COUNTS,
    [queueStatus],
  );

  const observedSources = useMemo(
    () => items.map((item) => item.listing.source),
    [items],
  );

  return (
    <main className="cockpit-shell">
      <header className="cockpit-header">
        <div>
          <h1 className="cockpit-title">Pipeline Cockpit</h1>
          <p className="cockpit-subtitle">
            {queueStatus
              ? `${queueStatus.total} total applications in queue`
              : "Loading Durable Job Queue..."}
          </p>
        </div>
      </header>

      <BucketChips
        activeBucket={activeBucket ?? "all"}
        counts={bucketCounts}
        onSelect={(bucket) => {
          setActiveBucket(bucket);
          setOffset(0);
        }}
      />

      <QueueToolbar
        searchQuery={searchQuery}
        sourceFilter={sourceFilter}
        observedSources={observedSources}
        onSearchChange={(value) => {
          setSearchQuery(value);
          setOffset(0);
        }}
        onSourceChange={(value) => {
          setSourceFilter(value);
          setOffset(0);
        }}
        onClearFilters={() => {
          setSearchQuery("");
          setSourceFilter("");
          setOffset(0);
        }}
      />

      {errorMessage ? (
        <div className="state-card state-card--error" role="alert">
          {errorMessage}
        </div>
      ) : loading ? (
        <div className="state-card" role="status">
          Loading applications...
        </div>
      ) : items.length === 0 ? (
        <div className="state-card">No applications match the current view.</div>
      ) : activeBucket === "all" ? (
        <BucketedList items={items} />
      ) : (
        <section className="queue-panel">
          <ul className="application-list" aria-label="Applications">
            {items.map((application) => (
              <ApplicationRow
                key={application.application_id}
                application={application}
              />
            ))}
          </ul>
        </section>
      )}

      {!errorMessage && !loading && (
        <PaginationBar
          total={totalItems}
          limit={DEFAULT_PAGE_LIMIT}
          offset={offset}
          itemCount={items.length}
          onPageChange={setOffset}
        />
      )}
    </main>
  );
}
