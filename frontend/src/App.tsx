import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CockpitApiError, createCockpitClient } from "./api/client";
import {
  subscribeToCockpitEvents,
  type SseConnectionState,
} from "./api/events";
import type {
  ActiveRunState,
  ApplicationDetail,
  ApplicationSummary,
  ApprovalDecision,
  CockpitClient,
  CockpitConfigResponse,
  DiscoverySourceCompletedEvent,
  DoctorReportResponse,
  HandoffDecision,
  PendingHandoff,
  QueueStatusResponse,
  RetryApplicationPayload,
  RunFinishedEvent,
  RunKind,
} from "./api/types";
import { ApplicationDetailPane } from "./components/ApplicationDetailPane";
import { ApplicationRow } from "./components/ApplicationRow";
import { BucketChips } from "./components/BucketChips";
import { BucketedList } from "./components/BucketedList";
import { ConfigDrawer } from "./components/ConfigDrawer";
import { DoctorDrawer } from "./components/DoctorDrawer";
import { HumanHandoffBanner } from "./components/HumanHandoffBanner";
import { LiveRunStrip } from "./components/LiveRunStrip";
import { PaginationBar } from "./components/PaginationBar";
import { QueueToolbar } from "./components/QueueToolbar";
import { RunControlsBar } from "./components/RunControlsBar";
import {
  bucketStatuses,
  computeBucketCounts,
  parseQueueQueryParams,
  parseSelectedAppParam,
  resolveDefaultBucket,
  serializeQueueQueryParams,
  type BucketCounts,
  type QueueBucketId,
  type QueueBucketKey,
} from "./domain/buckets";
import {
  getVisibleApplicationIds,
  isEditableKeyboardTarget,
  stepSelectedApplicationId,
} from "./domain/navigation";
import {
  DEFAULT_RUN_OPTIONS,
  buildDiscoverPayload,
  buildEvalPayload,
  buildPipelinePayload,
  buildSubmitPayload,
  isRunLocked,
  requiresLiveSubmitConfirmation,
  type RunOptionsState,
} from "./domain/runs";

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
  const initialSelectedApp = useMemo(
    () => parseSelectedAppParam(window.location.search),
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
  const [selectedAppId, setSelectedAppId] = useState<string | null>(
    initialSelectedApp,
  );
  const [offset, setOffset] = useState<number>(0);
  const [collapsedBuckets, setCollapsedBuckets] = useState<
    ReadonlySet<QueueBucketKey>
  >(() => new Set());

  const [items, setItems] = useState<ApplicationSummary[]>([]);
  const [totalItems, setTotalItems] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const [selectedDetail, setSelectedDetail] = useState<ApplicationDetail | null>(
    null,
  );
  const [detailLoading, setDetailLoading] = useState<boolean>(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [pendingApprovalIds, setPendingApprovalIds] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [pendingRetryIds, setPendingRetryIds] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const [retryError, setRetryError] = useState<{
    appId: string;
    message: string;
  } | null>(null);
  const [retryFocusRequest, setRetryFocusRequest] = useState<{
    appId: string;
    seq: number;
  } | null>(null);
  const [runOptions, setRunOptions] = useState<RunOptionsState>(
    DEFAULT_RUN_OPTIONS,
  );
  const [startingRun, setStartingRun] = useState<boolean>(false);
  const [confirmLiveSubmitOpen, setConfirmLiveSubmitOpen] =
    useState<boolean>(false);
  const [activeRun, setActiveRun] = useState<ActiveRunState | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [sseState, setSseState] = useState<SseConnectionState>("connecting");
  const [discoverySources, setDiscoverySources] = useState<
    DiscoverySourceCompletedEvent[]
  >([]);
  const [lastRunFinished, setLastRunFinished] =
    useState<RunFinishedEvent | null>(null);
  const [liveStripDismissed, setLiveStripDismissed] =
    useState<boolean>(false);
  const [pendingHandoff, setPendingHandoff] = useState<PendingHandoff | null>(
    null,
  );
  const [resolvingHandoff, setResolvingHandoff] = useState<boolean>(false);
  const [handoffError, setHandoffError] = useState<string | null>(null);
  const [activeDrawer, setActiveDrawer] = useState<"doctor" | "config" | null>(
    null,
  );
  const [doctorCheckProviders, setDoctorCheckProviders] =
    useState<boolean>(false);
  const [doctorCheckSources, setDoctorCheckSources] =
    useState<boolean>(false);
  const [doctorLoading, setDoctorLoading] = useState<boolean>(false);
  const [doctorError, setDoctorError] = useState<string | null>(null);
  const [doctorReport, setDoctorReport] = useState<DoctorReportResponse | null>(
    null,
  );
  const doctorAbortRef = useRef<AbortController | null>(null);
  const [configLoading, setConfigLoading] = useState<boolean>(false);
  const [configError, setConfigError] = useState<string | null>(null);
  const [configData, setConfigData] = useState<CockpitConfigResponse | null>(
    null,
  );
  const configAbortRef = useRef<AbortController | null>(null);
  const finishedRunIdsRef = useRef<Set<string>>(new Set());

  const mountedRef = useRef<boolean>(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      doctorAbortRef.current?.abort();
      configAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    function handlePopState() {
      const parsed = parseQueueQueryParams(window.location.search);
      if (parsed.bucket !== null) {
        setActiveBucket(parsed.bucket);
      }
      setSearchQuery(parsed.q);
      setSourceFilter(parsed.source);
      setSelectedAppId(parseSelectedAppParam(window.location.search));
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
    const controller = new AbortController();
    let cancelled = false;

    async function loadHealth() {
      try {
        const health = await client.getHealth(controller.signal);
        if (cancelled) {
          return;
        }
        setActiveRun(
          health.active_run &&
            !finishedRunIdsRef.current.has(health.active_run.run_id)
            ? health.active_run
            : null,
        );
        setPendingHandoff(
          health.pending_handoff ?? health.active_run?.pending_handoff ?? null,
        );
      } catch {
        // Health hydration failure is non-fatal for queue browsing.
      }
    }

    void loadHealth();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [client]);

  useEffect(() => {
    return subscribeToCockpitEvents({
      onConnectionChange: (nextState) => {
        if (mountedRef.current) {
          setSseState(nextState);
        }
      },
      onEvent: (event) => {
        if (!mountedRef.current) {
          return;
        }
        switch (event.type) {
          case "run_started":
            if (finishedRunIdsRef.current.has(event.data.run_id)) {
              break;
            }
            setRunError(null);
            setLiveStripDismissed(false);
            setLastRunFinished(null);
            setDiscoverySources([]);
            setActiveRun({
              run_id: event.data.run_id,
              kind: event.data.kind,
              started_at: new Date().toISOString(),
              pending_handoff: null,
            });
            break;
          case "discovery_source_completed":
            setLiveStripDismissed(false);
            setDiscoverySources((prev) => [
              ...prev.filter(
                (item) =>
                  !(
                    item.run_id === event.data.run_id &&
                    item.source === event.data.source
                  ),
              ),
              event.data,
            ]);
            break;
          case "application_updated":
            void refreshRef.current(event.data.application_id);
            break;
          case "handoff_required":
            setHandoffError(null);
            setPendingHandoff(event.data);
            break;
          case "handoff_resolved":
            setHandoffError(null);
            setPendingHandoff((prev) =>
              prev && prev.application_id === event.data.application_id
                ? null
                : prev,
            );
            break;
          case "run_finished":
            finishedRunIdsRef.current.add(event.data.run_id);
            setLiveStripDismissed(false);
            setLastRunFinished(event.data);
            setActiveRun((prev) =>
              prev && prev.run_id !== event.data.run_id ? prev : null,
            );
            setPendingHandoff((prev) =>
              prev && prev.run_id === event.data.run_id ? null : prev,
            );
            void refreshRef.current(null);
            break;
          default:
            break;
        }
      },
    });
  }, []);

  useEffect(() => {
    if (activeBucket === null) {
      return;
    }
    const nextSearch = serializeQueueQueryParams({
      bucket: activeBucket,
      q: searchQuery,
      source: sourceFilter,
      app: selectedAppId,
    });
    if (window.location.search !== nextSearch) {
      const nextUrl = `${window.location.pathname}${nextSearch}${window.location.hash}`;
      window.history.replaceState({}, "", nextUrl);
    }
  }, [activeBucket, searchQuery, sourceFilter, selectedAppId]);

  useEffect(() => {
    if (!selectedAppId) {
      setSelectedDetail(null);
      setDetailLoading(false);
      setDetailError(null);
      return;
    }

    const appIdToLoad = selectedAppId;
    const controller = new AbortController();
    let cancelled = false;

    async function loadDetail() {
      setDetailLoading(true);
      setDetailError(null);
      try {
        const detail = await client.getApplication(
          appIdToLoad,
          controller.signal,
        );
        if (cancelled) {
          return;
        }
        setSelectedDetail(detail);
      } catch (err) {
        if (cancelled || controller.signal.aborted) {
          return;
        }
        setDetailError(
          err instanceof Error
            ? err.message
            : "Failed to load application details.",
        );
      } finally {
        if (!cancelled) {
          setDetailLoading(false);
        }
      }
    }

    void loadDetail();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [client, selectedAppId]);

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

  const visibleApplicationIds = useMemo(
    () =>
      getVisibleApplicationIds(
        items,
        activeBucket ?? "all",
        collapsedBuckets,
      ),
    [items, activeBucket, collapsedBuckets],
  );

  const refreshAfterMutation = useCallback(
    async (applicationId?: string | null) => {
      const statuses = activeBucket ? bucketStatuses(activeBucket) : [];
      const trimmedQ = searchQuery.trim();
      const trimmedSource = sourceFilter.trim();
      const shouldRefreshDetail =
        Boolean(selectedAppId) &&
        (!applicationId || selectedAppId === applicationId);
      const detailIdToRefresh = shouldRefreshDetail ? selectedAppId : null;

      const [freshStatus, freshPage, freshDetail] = await Promise.all([
        client.getQueueStatus().catch(() => null),
        client
          .listApplications({
            statuses: statuses.length > 0 ? statuses : undefined,
            q: trimmedQ || undefined,
            source: trimmedSource || undefined,
            limit: DEFAULT_PAGE_LIMIT,
            offset,
          })
          .catch(() => null),
        detailIdToRefresh
          ? client.getApplication(detailIdToRefresh).catch(() => null)
          : Promise.resolve(null),
      ]);

      if (!mountedRef.current) {
        return;
      }
      if (freshStatus) {
        setQueueStatus(freshStatus);
      }
      if (freshPage) {
        setItems(freshPage.items);
        setTotalItems(freshPage.total);
      }
      if (freshDetail && detailIdToRefresh && selectedAppId === detailIdToRefresh) {
        setSelectedDetail(freshDetail);
      }
    },
    [client, activeBucket, searchQuery, sourceFilter, offset, selectedAppId],
  );

  const refreshRef = useRef(refreshAfterMutation);
  useEffect(() => {
    refreshRef.current = refreshAfterMutation;
  }, [refreshAfterMutation]);

  const handleApproval = useCallback(
    async (applicationId: string, decision: ApprovalDecision) => {
      if (pendingApprovalIds.has(applicationId)) {
        return;
      }
      setApprovalError(null);
      setPendingApprovalIds((prev) => {
        const next = new Set(prev);
        next.add(applicationId);
        return next;
      });
      try {
        const updated = await client.submitApproval(applicationId, decision);
        if (!mountedRef.current) {
          return;
        }

        setQueueStatus((prev) => {
          if (!prev) {
            return prev;
          }
          const nextCounts = { ...prev.counts };
          if (nextCounts.awaiting_approval > 0) {
            nextCounts.awaiting_approval -= 1;
          }
          nextCounts[updated.status] = (nextCounts[updated.status] ?? 0) + 1;
          return { ...prev, counts: nextCounts };
        });

        setItems((prev) => {
          if (activeBucket === "needs_review") {
            return prev.filter((item) => item.application_id !== applicationId);
          }
          return prev.map((item) =>
            item.application_id === applicationId ? updated : item,
          );
        });
        if (activeBucket === "needs_review") {
          setTotalItems((prev) => Math.max(0, prev - 1));
        }

        setSelectedDetail((prev) =>
          prev && prev.application_id === applicationId
            ? {
                ...prev,
                status: updated.status,
                approval_decision: updated.approval_decision,
              }
            : prev,
        );

        await refreshAfterMutation(applicationId);
      } catch (err) {
        if (!mountedRef.current) {
          return;
        }
        setApprovalError(
          err instanceof Error
            ? err.message
            : "Failed to record approval decision.",
        );
      } finally {
        if (mountedRef.current) {
          setPendingApprovalIds((prev) => {
            const next = new Set(prev);
            next.delete(applicationId);
            return next;
          });
        }
      }
    },
    [client, pendingApprovalIds, activeBucket, refreshAfterMutation],
  );

  const handleRetry = useCallback(
    async (applicationId: string, payload: RetryApplicationPayload) => {
      if (pendingRetryIds.has(applicationId)) {
        return;
      }
      const previousStatus =
        selectedDetail?.application_id === applicationId
          ? selectedDetail.status
          : items.find((item) => item.application_id === applicationId)?.status;

      setRetryError((prev) =>
        prev?.appId === applicationId ? null : prev,
      );
      setPendingRetryIds((prev) => {
        const next = new Set(prev);
        next.add(applicationId);
        return next;
      });
      try {
        const updated = await client.retryApplication(applicationId, payload);
        if (!mountedRef.current) {
          return;
        }

        setQueueStatus((prev) => {
          if (!prev) {
            return prev;
          }
          const nextCounts = { ...prev.counts };
          if (previousStatus && nextCounts[previousStatus] > 0) {
            nextCounts[previousStatus] -= 1;
          }
          nextCounts[updated.status] = (nextCounts[updated.status] ?? 0) + 1;
          return { ...prev, counts: nextCounts };
        });

        const activeStatuses = activeBucket ? bucketStatuses(activeBucket) : [];
        const remainsInBucket =
          activeStatuses.length === 0 || activeStatuses.includes(updated.status);
        setItems((prev) =>
          remainsInBucket
            ? prev.map((item) =>
                item.application_id === applicationId ? updated : item,
              )
            : prev.filter((item) => item.application_id !== applicationId),
        );
        if (!remainsInBucket) {
          setTotalItems((prev) => Math.max(0, prev - 1));
        }

        setSelectedDetail((prev) =>
          prev && prev.application_id === applicationId
            ? {
                ...prev,
                status: updated.status,
                claimed_by: updated.claimed_by,
                error: updated.error,
                approval_decision: updated.approval_decision,
              }
            : prev,
        );

        await refreshAfterMutation(applicationId);
      } catch (err) {
        if (!mountedRef.current) {
          return;
        }
        setRetryError({
          appId: applicationId,
          message:
            err instanceof Error
              ? err.message
              : "Failed to requeue application.",
        });
      } finally {
        if (mountedRef.current) {
          setPendingRetryIds((prev) => {
            const next = new Set(prev);
            next.delete(applicationId);
            return next;
          });
        }
      }
    },
    [
      client,
      pendingRetryIds,
      selectedDetail,
      items,
      activeBucket,
      refreshAfterMutation,
    ],
  );

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (event.key === "Escape" && activeDrawer !== null) {
        event.preventDefault();
        setActiveDrawer(null);
        return;
      }
      if (isEditableKeyboardTarget(event.target)) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "j" || key === "k") {
        const nextId = stepSelectedApplicationId(
          visibleApplicationIds,
          selectedAppId,
          key === "j" ? "next" : "prev",
        );
        if (nextId !== null) {
          event.preventDefault();
          setSelectedAppId(nextId);
        }
        return;
      }
      if ((key === "a" || key === "s") && selectedAppId) {
        const selectedItem = items.find(
          (item) => item.application_id === selectedAppId,
        );
        const currentStatus =
          selectedDetail?.application_id === selectedAppId
            ? selectedDetail.status
            : selectedItem?.status;
        if (
          currentStatus === "awaiting_approval" &&
          !pendingApprovalIds.has(selectedAppId)
        ) {
          event.preventDefault();
          void handleApproval(
            selectedAppId,
            key === "a" ? "approve" : "skip",
          );
        }
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    activeDrawer,
    visibleApplicationIds,
    selectedAppId,
    items,
    selectedDetail,
    pendingApprovalIds,
    handleApproval,
  ]);

  function toggleCollapsedBucket(bucketId: QueueBucketKey) {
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

  const handleRetrySelect = useCallback((applicationId: string) => {
    setSelectedAppId(applicationId);
    setRetryFocusRequest((prev) => ({
      appId: applicationId,
      seq: (prev?.seq ?? 0) + 1,
    }));
  }, []);

  const fetchArtifactText = useCallback(
    (applicationId: string, artifactName: string, signal?: AbortSignal) =>
      client.getArtifactText(applicationId, artifactName, signal),
    [client],
  );

  const executeRun = useCallback(
    async (kind: RunKind) => {
      if (isRunLocked(activeRun, startingRun)) {
        return;
      }
      setConfirmLiveSubmitOpen(false);
      setRunError(null);
      setStartingRun(true);
      try {
        let accepted;
        switch (kind) {
          case "discover":
            accepted = await client.startDiscoverRun(
              buildDiscoverPayload(runOptions),
            );
            break;
          case "pipeline":
            accepted = await client.startPipelineRun(
              buildPipelinePayload(runOptions),
            );
            break;
          case "submit":
            accepted = await client.startSubmitRun(
              buildSubmitPayload(runOptions),
            );
            break;
          case "eval":
            accepted = await client.startEvalRun(buildEvalPayload(runOptions));
            break;
        }
        if (!mountedRef.current) {
          return;
        }
        setActiveRun((prev) =>
          prev || finishedRunIdsRef.current.has(accepted.run_id)
            ? prev
            : {
                run_id: accepted.run_id,
                kind: accepted.kind,
                started_at: new Date().toISOString(),
                pending_handoff: null,
              },
        );
      } catch (err) {
        if (!mountedRef.current) {
          return;
        }
        if (
          err instanceof CockpitApiError &&
          err.status === 409 &&
          err.code === "run_in_progress"
        ) {
          setRunError(err.message);
          const detailActive = err.details.active_run;
          if (
            typeof detailActive === "object" &&
            detailActive !== null &&
            "run_id" in detailActive &&
            "kind" in detailActive
          ) {
            setActiveRun(detailActive as ActiveRunState);
          } else {
            client
              .getHealth()
              .then((h) => {
                if (mountedRef.current) {
                  setActiveRun(h.active_run);
                }
              })
              .catch(() => {});
          }
        } else {
          setRunError(
            err instanceof Error ? err.message : "Failed to start run.",
          );
        }
      } finally {
        if (mountedRef.current) {
          setStartingRun(false);
        }
      }
    },
    [activeRun, client, runOptions, startingRun],
  );

  const handleTriggerRun = useCallback(
    (kind: RunKind) => {
      if (kind === "submit" && requiresLiveSubmitConfirmation(runOptions)) {
        setConfirmLiveSubmitOpen(true);
        return;
      }
      void executeRun(kind);
    },
    [executeRun, runOptions],
  );

  const handleResolveHandoff = useCallback(
    async (decision: HandoffDecision) => {
      if (!pendingHandoff || resolvingHandoff) {
        return;
      }
      const targetAppId = pendingHandoff.application_id;
      setHandoffError(null);
      setResolvingHandoff(true);
      try {
        await client.resolveHandoff({
          application_id: targetAppId,
          decision,
        });
        if (!mountedRef.current) {
          return;
        }
        setPendingHandoff((prev) =>
          prev && prev.application_id === targetAppId ? null : prev,
        );
        await refreshRef.current(targetAppId);
      } catch (err) {
        if (!mountedRef.current) {
          return;
        }
        setHandoffError(
          err instanceof Error ? err.message : "Failed to resolve handoff.",
        );
      } finally {
        if (mountedRef.current) {
          setResolvingHandoff(false);
        }
      }
    },
    [client, pendingHandoff, resolvingHandoff],
  );

  const handleRunDoctor = useCallback(async () => {
    doctorAbortRef.current?.abort();
    const controller = new AbortController();
    doctorAbortRef.current = controller;
    setDoctorLoading(true);
    setDoctorError(null);
    try {
      const report = await client.runDoctor(
        {
          check_providers: doctorCheckProviders,
          check_sources: doctorCheckSources,
        },
        controller.signal,
      );
      if (!mountedRef.current || doctorAbortRef.current !== controller) {
        return;
      }
      setDoctorReport(report);
    } catch (err) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        doctorAbortRef.current !== controller
      ) {
        return;
      }
      setDoctorError(
        err instanceof Error ? err.message : "Failed to run Doctor preflight.",
      );
    } finally {
      if (mountedRef.current && doctorAbortRef.current === controller) {
        setDoctorLoading(false);
      }
    }
  }, [client, doctorCheckProviders, doctorCheckSources]);

  const loadConfig = useCallback(async () => {
    configAbortRef.current?.abort();
    const controller = new AbortController();
    configAbortRef.current = controller;
    setConfigLoading(true);
    setConfigError(null);
    try {
      const cfg = await client.getConfig(controller.signal);
      if (!mountedRef.current || configAbortRef.current !== controller) {
        return;
      }
      setConfigData(cfg);
    } catch (err) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        configAbortRef.current !== controller
      ) {
        return;
      }
      setConfigError(
        err instanceof Error ? err.message : "Failed to load configuration.",
      );
    } finally {
      if (mountedRef.current && configAbortRef.current === controller) {
        setConfigLoading(false);
      }
    }
  }, [client]);

  useEffect(() => {
    if (activeDrawer !== "config") {
      configAbortRef.current?.abort();
      return;
    }
    void loadConfig();
  }, [activeDrawer, loadConfig]);

  const shellClassName = selectedAppId
    ? "cockpit-shell cockpit-shell--with-detail"
    : "cockpit-shell";

  return (
    <main className={shellClassName}>
      <header className="cockpit-header">
        <div>
          <h1 className="cockpit-title">Pipeline Cockpit</h1>
          <p className="cockpit-subtitle">
            {queueStatus
              ? `${queueStatus.total} total applications in queue`
              : "Loading Durable Job Queue..."}
          </p>
        </div>

        <div className="cockpit-header__actions">
          <RunControlsBar
            options={runOptions}
            locked={isRunLocked(activeRun, startingRun)}
            sseState={sseState}
            confirmLiveSubmitOpen={confirmLiveSubmitOpen}
            onOptionsChange={(next) => {
              setRunOptions(next);
              if (!requiresLiveSubmitConfirmation(next)) {
                setConfirmLiveSubmitOpen(false);
              }
            }}
            onTriggerRun={handleTriggerRun}
            onConfirmLiveSubmit={() => {
              void executeRun("submit");
            }}
            onCancelLiveSubmit={() => setConfirmLiveSubmitOpen(false)}
          />

          <div className="cockpit-utility-buttons">
            <button
              type="button"
              className="btn-run"
              aria-expanded={activeDrawer === "doctor"}
              onClick={() =>
                setActiveDrawer((prev) => (prev === "doctor" ? null : "doctor"))
              }
            >
              Doctor
            </button>
            <button
              type="button"
              className="btn-run"
              aria-expanded={activeDrawer === "config"}
              onClick={() =>
                setActiveDrawer((prev) => (prev === "config" ? null : "config"))
              }
            >
              Config
            </button>
          </div>
        </div>
      </header>

      {pendingHandoff && (
        <HumanHandoffBanner
          handoff={pendingHandoff}
          resolving={resolvingHandoff}
          errorMessage={handoffError}
          onResolve={(decision) => {
            void handleResolveHandoff(decision);
          }}
        />
      )}

      {!liveStripDismissed && (
        <LiveRunStrip
          activeRun={activeRun}
          lastFinished={lastRunFinished}
          discoverySources={discoverySources}
          onDismiss={() => {
            setLiveStripDismissed(true);
            setLastRunFinished(null);
            setDiscoverySources([]);
          }}
        />
      )}

      {runError && (
        <div className="state-card state-card--error run-error" role="alert">
          <span>{runError}</span>
          <button
            type="button"
            className="btn-link"
            onClick={() => setRunError(null)}
          >
            Dismiss
          </button>
        </div>
      )}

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

      <div
        className={
          selectedAppId
            ? "cockpit-workspace cockpit-workspace--split"
            : "cockpit-workspace"
        }
      >
        <div className="cockpit-list-column">
          {approvalError && (
            <div className="state-card state-card--error approval-error" role="alert">
              {approvalError}
            </div>
          )}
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
            <BucketedList
              items={items}
              selectedAppId={selectedAppId}
              onSelectApp={setSelectedAppId}
              onApproval={handleApproval}
              pendingApprovalIds={pendingApprovalIds}
              onRetrySelect={handleRetrySelect}
              collapsedBuckets={collapsedBuckets}
              onToggleBucket={toggleCollapsedBucket}
            />
          ) : (
            <section className="queue-panel">
              <ul className="application-list" aria-label="Applications">
                {items.map((application) => (
                  <ApplicationRow
                    key={application.application_id}
                    application={application}
                    selected={application.application_id === selectedAppId}
                    onSelect={setSelectedAppId}
                    onApproval={handleApproval}
                    approving={pendingApprovalIds.has(application.application_id)}
                    onRetrySelect={handleRetrySelect}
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
        </div>

        {selectedAppId && (
          <ApplicationDetailPane
            applicationId={selectedAppId}
            detail={
              selectedDetail?.application_id === selectedAppId
                ? selectedDetail
                : null
            }
            loading={detailLoading}
            errorMessage={detailError}
            onClose={() => setSelectedAppId(null)}
            onApproval={handleApproval}
            approving={pendingApprovalIds.has(selectedAppId)}
            onRetry={handleRetry}
            retrying={pendingRetryIds.has(selectedAppId)}
            retryError={
              retryError?.appId === selectedAppId ? retryError.message : null
            }
            retryFocusSeq={
              retryFocusRequest?.appId === selectedAppId
                ? retryFocusRequest.seq
                : 0
            }
            fetchArtifactText={fetchArtifactText}
          />
        )}
      </div>

      {activeDrawer === "doctor" && (
        <DoctorDrawer
          checkProviders={doctorCheckProviders}
          checkSources={doctorCheckSources}
          loading={doctorLoading}
          errorMessage={doctorError}
          report={doctorReport}
          onToggleProviders={setDoctorCheckProviders}
          onToggleSources={setDoctorCheckSources}
          onRunDoctor={() => {
            void handleRunDoctor();
          }}
          onClose={() => setActiveDrawer(null)}
        />
      )}

      {activeDrawer === "config" && (
        <ConfigDrawer
          loading={configLoading}
          errorMessage={configError}
          config={configData}
          onRetry={() => {
            void loadConfig();
          }}
          onClose={() => setActiveDrawer(null)}
        />
      )}
    </main>
  );
}
