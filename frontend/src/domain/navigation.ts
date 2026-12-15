import type { ApplicationSummary } from "../api/types";
import {
  groupApplicationsByBucket,
  type QueueBucketId,
  type QueueBucketKey,
} from "./buckets";

export function getVisibleApplicationIds(
  items: readonly ApplicationSummary[],
  activeBucket: QueueBucketId,
  collapsedBuckets: ReadonlySet<QueueBucketKey> = new Set(),
): string[] {
  if (activeBucket !== "all") {
    return items.map((item) => item.application_id);
  }
  return groupApplicationsByBucket(items)
    .filter((group) => !collapsedBuckets.has(group.bucket.id))
    .flatMap((group) => group.items.map((item) => item.application_id));
}

export function stepSelectedApplicationId(
  visibleIds: readonly string[],
  currentId: string | null,
  direction: "next" | "prev",
): string | null {
  if (visibleIds.length === 0) {
    return null;
  }
  if (currentId === null) {
    return direction === "next"
      ? visibleIds[0]
      : visibleIds[visibleIds.length - 1];
  }
  const currentIndex = visibleIds.indexOf(currentId);
  if (currentIndex === -1) {
    return direction === "next"
      ? visibleIds[0]
      : visibleIds[visibleIds.length - 1];
  }
  const nextIndex =
    direction === "next"
      ? Math.min(currentIndex + 1, visibleIds.length - 1)
      : Math.max(currentIndex - 1, 0);
  return visibleIds[nextIndex];
}

export function isEditableKeyboardTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) {
    return false;
  }
  const tagName = target.tagName.toUpperCase();
  if (tagName === "INPUT" || tagName === "TEXTAREA" || tagName === "SELECT") {
    return true;
  }
  if (target instanceof HTMLElement && target.isContentEditable) {
    return true;
  }
  const contentEditable = target.getAttribute("contenteditable");
  return contentEditable === "" || contentEditable?.toLowerCase() === "true";
}
