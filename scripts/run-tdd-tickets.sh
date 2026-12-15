#!/usr/bin/env bash
set -euo pipefail

# -----------------------------------------------------------------------------
# run-tdd-tickets.sh
# Local-ticket Ralph-loop runner for JobBot.
# Reads markdown tickets from .scratch/jobbot-pipeline/issues/*.md, resolves the
# unblocked dependency frontier (`**Blocked by:**` vs `**Status:** done`), and
# executes `/tdd` via `agy -p` in a verified fresh context window per ticket:
#   Step 1: Propose the TDD plan & seams under test in a brand-new conversation.
#   Step 2: Accept the proposed `/tdd` plan in that same conversation & execute.
#
# Supports `--detach` to run detached in the background with `caffeinate -is`
# so you can trigger a run and take a break while tickets keep executing.
# -----------------------------------------------------------------------------

ISSUES_DIR=".scratch/jobbot-pipeline/issues"
REQUIRED_STATUS="ready-for-agent"
ALL_STATUSES=false
DRY_RUN=false
RUN_ONCE=false
SKIP_PERMISSIONS=false
CONTINUE_ON_ERROR=false
COMMIT_ON_COMPLETE=true
DETACH=false
IS_DETACHED_CHILD=false
MAX_ITERATIONS=20
AGY_MODE=""
AGY_MODEL=""
AGY_EFFORT=""
AGY_TIMEOUT=""
LOG_DIR=".scratch/tdd-runner-logs"
PROGRESS_FILE=".scratch/ralph-progress.txt"
PID_FILE=".scratch/tdd-runner.pid"
TARGET_TICKETS=()
ORIGINAL_ARGS=("$@")

usage() {
  cat <<'EOF'
Usage: scripts/run-tdd-tickets.sh [options] [ticket_id ...]

Local Ralph-loop runner: reads ticket markdown files from
.scratch/jobbot-pipeline/issues/*.md, resolves the unblocked dependency
frontier, and runs `/tdd` via `agy -p` in a fresh context window per ticket.

Options:
  --issues-dir <dir>      Directory containing ticket markdown files (default: .scratch/jobbot-pipeline/issues)
  --status <status>       Filter pending tickets by **Status:** (default: ready-for-agent)
  --all-statuses          Run any ticket whose status is not done/closed/completed
  --once                  HITL mode: run only the next unblocked frontier ticket and exit
  --max-iterations <n>    AFK safety cap on tickets per run, 0 = unlimited (default: 20)
  --dry-run               Show which unblocked ticket(s) would run without invoking agy
  --no-commit             Do not ask the agent to commit after completing a ticket
  --progress-file <path>  Append-only Ralph memory file (default: .scratch/ralph-progress.txt)
  --mode <mode>           Optional agy execution mode: accept-edits | auto | plan
  --model <model>         Pass --model <model> to agy
  --effort <level>        Pass --effort <level> to agy (none|low|medium|high|xhigh|max)
  --timeout <duration>    Pass --print-timeout <duration> to each agy turn (e.g. 30m, 1800s)
  --skip-permissions      Pass --dangerously-skip-permissions to agy (for AFK runs)
  --continue-on-error     Keep processing other unblocked tickets if one fails/stays incomplete
  --detach                Launch in background via nohup + caffeinate -is and print log/PID info
  --log-dir <dir>         Directory for per-ticket logs (default: .scratch/tdd-runner-logs)
  -h, --help              Show this help message

Examples:
  scripts/run-tdd-tickets.sh --dry-run
  scripts/run-tdd-tickets.sh --dry-run 01 02 05
  scripts/run-tdd-tickets.sh --once --skip-permissions
  scripts/run-tdd-tickets.sh --detach --skip-permissions --max-iterations 10 --timeout 30m
EOF
}

normalize_id() {
  local raw="$1"
  raw="${raw#\#}"
  # Strip leading zeros for numeric comparison, then re-pad to 2 digits if <= 99
  if [[ "$raw" =~ ^[0-9]+$ ]]; then
    local num=$((10#$raw))
    printf '%02d' "$num"
  else
    printf '%s' "$raw"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --issues-dir)
      ISSUES_DIR="${2:?--issues-dir requires a value}"
      shift 2
      ;;
    --status)
      REQUIRED_STATUS="${2:?--status requires a value}"
      shift 2
      ;;
    --all-statuses)
      ALL_STATUSES=true
      shift
      ;;
    --once)
      RUN_ONCE=true
      shift
      ;;
    --max-iterations)
      MAX_ITERATIONS="${2:?--max-iterations requires a number}"
      if ! [[ "$MAX_ITERATIONS" =~ ^[0-9]+$ ]]; then
        echo "Invalid --max-iterations value: $MAX_ITERATIONS" >&2
        exit 1
      fi
      shift 2
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --no-commit)
      COMMIT_ON_COMPLETE=false
      shift
      ;;
    --progress-file)
      PROGRESS_FILE="${2:?--progress-file requires a path}"
      shift 2
      ;;
    --mode)
      AGY_MODE="${2:?--mode requires a value}"
      shift 2
      ;;
    --model)
      AGY_MODEL="${2:?--model requires a value}"
      shift 2
      ;;
    --effort)
      AGY_EFFORT="${2:?--effort requires a value}"
      shift 2
      ;;
    --timeout)
      AGY_TIMEOUT="${2:?--timeout requires a value}"
      shift 2
      ;;
    --skip-permissions)
      SKIP_PERMISSIONS=true
      shift
      ;;
    --continue-on-error)
      CONTINUE_ON_ERROR=true
      shift
      ;;
    --detach)
      DETACH=true
      shift
      ;;
    --_detached-child)
      IS_DETACHED_CHILD=true
      shift
      ;;
    --log-dir)
      LOG_DIR="${2:?--log-dir requires a value}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      if [[ "$1" =~ ^#?[0-9]+$ ]]; then
        TARGET_TICKETS+=("$(normalize_id "$1")")
      else
        echo "Invalid ticket ID: $1" >&2
        exit 1
      fi
      shift
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if git rev-parse --show-toplevel >/dev/null 2>&1; then
  REPO_ROOT="$(git rev-parse --show-toplevel)"
  IS_GIT_REPO=true
else
  REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
  IS_GIT_REPO=false
fi
cd "$REPO_ROOT"

if [[ ! -d "$ISSUES_DIR" ]]; then
  echo "Error: issues directory not found: $ISSUES_DIR" >&2
  exit 1
fi

mkdir -p "$LOG_DIR" "$(dirname "$PROGRESS_FILE")"
touch "$PROGRESS_FILE"

if [[ "$IS_DETACHED_CHILD" == true ]]; then
  trap 'rm -f "$PID_FILE"' EXIT
fi

if [[ "$DETACH" == true && "$IS_DETACHED_CHILD" == false ]]; then
  if [[ "$DRY_RUN" == true ]]; then
    echo "Error: --detach cannot be combined with --dry-run." >&2
    exit 1
  fi
  if [[ -f "$PID_FILE" ]]; then
    EXISTING_PID="$(tr -d '[:space:]' < "$PID_FILE" || true)"
    if [[ "$EXISTING_PID" =~ ^[0-9]+$ ]] && kill -0 "$EXISTING_PID" 2>/dev/null; then
      echo "Error: JobBot TDD runner is already running (PID $EXISTING_PID in $PID_FILE)." >&2
      exit 1
    fi
    rm -f "$PID_FILE"
  fi
  MASTER_LOG="${LOG_DIR}/runner-$(date +"%Y%m%d-%H%M%S").log"
  CHILD_ARGS=()
  for arg in ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"}; do
    [[ "$arg" == "--detach" ]] && continue
    CHILD_ARGS+=("$arg")
  done
  CHILD_ARGS+=("--_detached-child")

  SCRIPT_ABS="${SCRIPT_DIR}/$(basename "${BASH_SOURCE[0]}")"
  if command -v caffeinate >/dev/null 2>&1; then
    nohup caffeinate -is "$SCRIPT_ABS" "${CHILD_ARGS[@]}" > "$MASTER_LOG" 2>&1 < /dev/null &
    WAKE_MODE="caffeinate -is (prevents idle/AC sleep)"
  else
    nohup "$SCRIPT_ABS" "${CHILD_ARGS[@]}" > "$MASTER_LOG" 2>&1 < /dev/null &
    WAKE_MODE="nohup (caffeinate not found)"
  fi
  BG_PID=$!
  echo "$BG_PID" > "$PID_FILE"

  echo "Started JobBot TDD runner in background."
  echo "  PID        : $BG_PID (saved to $PID_FILE)"
  echo "  Wake guard : $WAKE_MODE"
  echo "  Master log : $MASTER_LOG"
  echo "  Watch      : tail -f \"$REPO_ROOT/$MASTER_LOG\""
  echo "  Stop       : kill $BG_PID"
  exit 0
fi

if [[ "$DRY_RUN" == false ]]; then
  for cmd in agy; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      echo "Error: required command '$cmd' not found in PATH." >&2
      exit 1
    fi
  done
fi

echo "Workspace  : $REPO_ROOT"
echo "Git repo   : $IS_GIT_REPO"
echo "Issues dir : $ISSUES_DIR"
echo "Status     : $([[ "$ALL_STATUSES" == true ]] && echo "<all non-done>" || echo "$REQUIRED_STATUS")"
echo "Max Iter   : $([[ "$MAX_ITERATIONS" -eq 0 ]] && echo "unlimited" || echo "$MAX_ITERATIONS")"
echo "Progress   : $PROGRESS_FILE"
if [[ -n "$AGY_TIMEOUT" ]]; then
  echo "Turn limit : $AGY_TIMEOUT"
fi
if [[ ${#TARGET_TICKETS[@]} -gt 0 ]]; then
  echo "Scope      : tickets ${TARGET_TICKETS[*]}"
fi

ticket_file_for_id() {
  local want_id
  want_id="$(normalize_id "$1")"
  local f base file_id
  for f in "$ISSUES_DIR"/*.md; do
    [[ -e "$f" ]] || continue
    base="$(basename "$f")"
    if [[ "$base" =~ ^([0-9]+)- ]]; then
      file_id="$(normalize_id "${BASH_REMATCH[1]}")"
      if [[ "$file_id" == "$want_id" ]]; then
        echo "$f"
        return 0
      fi
    fi
  done
  return 1
}

ticket_id_from_file() {
  local base
  base="$(basename "$1")"
  if [[ "$base" =~ ^([0-9]+)- ]]; then
    normalize_id "${BASH_REMATCH[1]}"
  else
    echo "$base"
  fi
}

get_ticket_title() {
  local file="$1"
  awk '/^#[[:space:]]+/ { sub(/^#[[:space:]]+/, ""); print; exit }' "$file"
}

get_ticket_status() {
  local file="$1"
  awk '
    /^\*\*Status:\*\*/ {
      sub(/^\*\*Status:\*\*[[:space:]]*/, "")
      gsub(/[[:space:]]+$/, "")
      print tolower($0)
      exit
    }
  ' "$file"
}

is_status_done() {
  local status
  status="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  case "$status" in
    done|closed|completed|complete)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

is_target_ticket() {
  local id="$1"
  if [[ ${#TARGET_TICKETS[@]} -eq 0 ]]; then
    return 0
  fi
  local t
  for t in "${TARGET_TICKETS[@]}"; do
    if [[ "$t" == "$id" ]]; then
      return 0
    fi
  done
  return 1
}

is_already_attempted() {
  local id="$1"
  if [[ ${#ATTEMPTED_TICKETS[@]} -eq 0 ]]; then
    return 1
  fi
  local a
  for a in "${ATTEMPTED_TICKETS[@]}"; do
    if [[ "$a" == "$id" ]]; then
      return 0
    fi
  done
  return 1
}

# Extracts blocker IDs from `**Blocked by:** 01: ...; 02: ...` (immune to numbers in titles like `1-page`).
get_blocker_ids() {
  local file="$1"
  local line
  line="$(awk '
    /^\*\*Blocked by:\*\*/ {
      sub(/^\*\*Blocked by:\*\*[[:space:]]*/, "")
      print
      exit
    }
  ' "$file")"

  [[ -z "$line" ]] && return 0
  local lower_line
  lower_line="$(printf '%s' "$line" | tr '[:upper:]' '[:lower:]')"
  if [[ "$lower_line" == none* ]]; then
    return 0
  fi

  local seg trimmed
  IFS=';' read -ra segments <<< "$line"
  for seg in ${segments[@]+"${segments[@]}"}; do
    trimmed="${seg#"${seg%%[![:space:]]*}"}"
    if [[ "$trimmed" =~ ^#?([0-9]+)(:|[^0-9]|$) ]]; then
      printf '%s\n' "$(normalize_id "${BASH_REMATCH[1]}")"
    fi
  done
}

# Returns 0 if ticket file $1 has zero non-done blockers. Prints unresolved blocker IDs on stdout if arg2 == "list".
is_ticket_unblocked() {
  local file="$1"
  local mode="${2:-check}"
  local self_id
  self_id="$(ticket_id_from_file "$file")"

  local unresolved=()
  local ref ref_file ref_status
  while IFS= read -r ref; do
    [[ -z "$ref" ]] && continue
    [[ "$ref" == "$self_id" ]] && continue
    if ref_file="$(ticket_file_for_id "$ref")"; then
      ref_status="$(get_ticket_status "$ref_file")"
      if ! is_status_done "$ref_status"; then
        unresolved+=("$ref")
      fi
    else
      unresolved+=("${ref}?")
    fi
  done < <(get_blocker_ids "$file")

  if [[ ${#unresolved[@]} -gt 0 ]]; then
    if [[ "$mode" == "list" ]]; then
      echo "${unresolved[*]}"
    fi
    return 1
  fi
  return 0
}

list_ticket_files_sorted() {
  local f
  for f in "$ISSUES_DIR"/*.md; do
    [[ -e "$f" ]] || continue
    echo "$f"
  done | sort
}

is_candidate_status() {
  local status="$1"
  if is_status_done "$status"; then
    return 1
  fi
  if [[ "$ALL_STATUSES" == true ]]; then
    return 0
  fi
  local req_lower
  req_lower="$(printf '%s' "$REQUIRED_STATUS" | tr '[:upper:]' '[:lower:]')"
  [[ "$status" == "$req_lower" ]]
}

find_next_unblocked_ticket() {
  local f id status
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    id="$(ticket_id_from_file "$f")"
    is_target_ticket "$id" || continue
    is_already_attempted "$id" && continue
    status="$(get_ticket_status "$f")"
    is_candidate_status "$status" || continue
    if is_ticket_unblocked "$f"; then
      echo "$f"
      return 0
    fi
  done < <(list_ticket_files_sorted)
  return 1
}

build_tdd_plan_prompt() {
  local id="$1"
  local title="$2"
  local file="$3"

  cat <<EOF
/tdd Implement JobBot ticket #${id} ("${title}") defined in ${file}

Instructions (Ralph Loop Step 1 — Propose TDD Plan):
1. Read the full local ticket specification first: ${file}
2. Read CONTEXT.md at the workspace root, relevant ADRs in docs/adr/, .scratch/jobbot-pipeline/README.md, and ${PROGRESS_FILE} (if non-empty) to inherit learnings and conventions from prior tickets.
3. Inspect pyproject.toml, src/jobbot/, and tests/ to understand existing module boundaries, async patterns, and pytest setup.
4. Propose your TDD plan before writing any tests or implementation code:
   - Public interfaces and exact **seams under test**
   - Ordered **vertical slices** (one failing test -> one minimal implementation per cycle)
   - Verification commands (pytest and any lint/typechecks) to run after the final slice
5. Stop after presenting the proposed TDD plan and ask for acceptance/confirmation of the plan and seams. Do NOT edit files, write tests, commit, or mark the ticket done in this step.
EOF
}

build_tdd_accept_prompt() {
  local id="$1"
  local title="$2"
  local file="$3"
  local commit_step=""
  if [[ "$IS_GIT_REPO" == true && "$COMMIT_ON_COMPLETE" == true ]]; then
    commit_step=$'\n4. Commit your verified changes for ticket #'"${id}"$' to the current git branch (do NOT commit '"${PROGRESS_FILE}"$' or .scratch/tdd-runner-logs/), referencing #'"${id}"$' in the commit message.'
  fi

  cat <<EOF
I accept and approve your proposed /tdd plan, public interfaces, seams under test, and vertical slices for ticket #${id} ("${title}"). Proceed immediately with execution without pausing for further plan confirmation:

1. Execute strict red -> green TDD vertical slices one at a time at the accepted seams (one failing test first, minimal implementation to pass, no horizontal test-first dumps or tautological assertions).
2. Run the full pytest test suite (and any configured lint/typechecks) after your final edit and ensure all tests pass.
3. Append a concise summary entry (ticket #${id}, verified seams, files touched, test results, gotchas) to ${PROGRESS_FILE}. Do NOT overwrite prior entries.${commit_step}
5. ONLY if all acceptance criteria in ${file} are verified and all tests pass:
   - Update \`**Status:** ...\` to \`**Status:** done\` in ${file} (and check off verified \`- [x]\` acceptance boxes).
   - Output \`<promise>COMPLETE</promise>\` on its own line at the very end.
   Otherwise do NOT mark the ticket done and report the exact blocker.
EOF
}

snapshot_conversation_ids() {
  agy conversations list --limit 0 | awk '/^[0-9a-fA-F-]{36}[[:space:]]/ {print $1}' | sort -u
}

snapshot_conversation_ids_ordered() {
  agy conversations list --limit 0 | awk '/^[0-9a-fA-F-]{36}[[:space:]]/ {print $1}'
}

assert_fresh_agy_cmd() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      -c|--continue|-r|--resume|--conversation)
        echo "[CONTEXT ERROR] Refusing to launch agy with old-context flag '$arg'." >&2
        exit 1
        ;;
    esac
  done
}

is_transient_agy_error() {
  local log_file="$1"
  grep -Eiq '(x509: OSStatus -26276|tls: failed to verify certificate|Eligibility check failed: Post|connection reset|i/o timeout|timed out|temporary failure|ECONNRESET|ETIMEDOUT|HTTP[/ ]?(429|502|503|504)|Service Unavailable)' "$log_file"
}

TRANSIENT_BACKOFFS=(5 15 30)

ATTEMPTED_TICKETS=()
SEEN_CONVERSATION_IDS=()
PROCESSED_COUNT=0

if [[ "$DRY_RUN" == true ]]; then
  echo ""
  echo "Dry run — inspecting local tickets in ${ISSUES_DIR}:"
  FOUND_ANY=false
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    id="$(ticket_id_from_file "$f")"
    is_target_ticket "$id" || continue
    FOUND_ANY=true
    title="$(get_ticket_title "$f")"
    status="$(get_ticket_status "$f")"

    if is_status_done "$status"; then
      echo "  [DONE]    #${id} — ${title}"
    elif ! is_candidate_status "$status"; then
      echo "  [SKIP]    #${id} (status=${status}) — ${title}"
    elif blockers="$(is_ticket_unblocked "$f" list)"; then
      echo "  [READY]   #${id} — ${title}"
    else
      echo "  [BLOCKED] #${id} (by: ${blockers}) — ${title}"
    fi
  done < <(list_ticket_files_sorted)

  if [[ "$FOUND_ANY" == false ]]; then
    echo "  No matching ticket files found."
  fi
  exit 0
fi

while true; do
  if [[ "$MAX_ITERATIONS" -gt 0 && "$PROCESSED_COUNT" -ge "$MAX_ITERATIONS" ]]; then
    echo ""
    echo "[RALPH STOP] Reached --max-iterations (${MAX_ITERATIONS}); stopping safely after ${PROCESSED_COUNT} ticket(s)."
    break
  fi

  if ! NEXT_FILE="$(find_next_unblocked_ticket)"; then
    echo ""
    if [[ "$PROCESSED_COUNT" -eq 0 ]]; then
      echo "No unblocked pending tickets found matching the criteria."
    else
      echo "Finished: no more unblocked pending tickets remain ($PROCESSED_COUNT ticket(s) processed)."
    fi
    break
  fi

  NEXT_ID="$(ticket_id_from_file "$NEXT_FILE")"
  TICKET_TITLE="$(get_ticket_title "$NEXT_FILE")"
  TIMESTAMP="$(date +"%Y%m%d-%H%M%S")"
  START_ISO="$(date +"%Y-%m-%d %H:%M:%S")"
  START_EPOCH="$(date +%s)"
  LOG_FILE="${LOG_DIR}/ticket-${NEXT_ID}-${TIMESTAMP}.log"

  echo ""
  echo "================================================================="
  echo "[${START_ISO}] [TICKET START] #${NEXT_ID} — ${TICKET_TITLE}"
  echo "File     : ${NEXT_FILE}"
  echo "Log file : ${LOG_FILE}"
  echo "================================================================="

  PLAN_PROMPT="$(build_tdd_plan_prompt "$NEXT_ID" "$TICKET_TITLE" "$NEXT_FILE")"

  AGY_BASE_CMD=(agy)
  if [[ -n "$AGY_MODE" ]]; then
    AGY_BASE_CMD+=(--mode "$AGY_MODE")
  fi
  if [[ -n "$AGY_MODEL" ]]; then
    AGY_BASE_CMD+=(--model "$AGY_MODEL")
  fi
  if [[ -n "$AGY_EFFORT" ]]; then
    AGY_BASE_CMD+=(--effort "$AGY_EFFORT")
  fi
  if [[ -n "$AGY_TIMEOUT" ]]; then
    AGY_BASE_CMD+=(--print-timeout "$AGY_TIMEOUT")
  fi
  if [[ "$SKIP_PERMISSIONS" == true ]]; then
    AGY_BASE_CMD+=(--dangerously-skip-permissions)
  fi

  STEP1_CMD=("${AGY_BASE_CMD[@]}" -p "$PLAN_PROMPT")

  ATTEMPTED_TICKETS+=("$NEXT_ID")
  PROCESSED_COUNT=$((PROCESSED_COUNT + 1))

  assert_fresh_agy_cmd "${STEP1_CMD[@]}"

  : > "$LOG_FILE"
  STEP1_MAX_ATTEMPTS=$(( ${#TRANSIENT_BACKOFFS[@]} + 1 ))
  AGY_EXIT=1
  NEW_CONV_IDS=""
  for (( attempt=1; attempt<=STEP1_MAX_ATTEMPTS; attempt++ )); do
    BEFORE_CONV_FILE="$(mktemp)"
    AFTER_CONV_FILE="$(mktemp)"
    ATTEMPT_LOG="$(mktemp)"
    snapshot_conversation_ids > "$BEFORE_CONV_FILE"

    {
      echo ""
      if [[ "$attempt" -eq 1 ]]; then
        echo "--- [STEP 1/2: PROPOSE /tdd PLAN] #${NEXT_ID} ---"
      else
        echo "--- [STEP 1/2: RETRY ${attempt}/${STEP1_MAX_ATTEMPTS}] #${NEXT_ID} ---"
      fi
    } | tee -a "$LOG_FILE"

    set +e
    "${STEP1_CMD[@]}" </dev/null 2>&1 | tee "$ATTEMPT_LOG" | tee -a "$LOG_FILE"
    AGY_EXIT=${PIPESTATUS[0]}
    set -e

    snapshot_conversation_ids > "$AFTER_CONV_FILE"
    NEW_CONV_IDS="$(comm -13 "$BEFORE_CONV_FILE" "$AFTER_CONV_FILE" || true)"
    rm -f "$BEFORE_CONV_FILE" "$AFTER_CONV_FILE"

    if [[ "$AGY_EXIT" -eq 0 ]]; then
      rm -f "$ATTEMPT_LOG"
      break
    fi

    if [[ -z "$NEW_CONV_IDS" && "$attempt" -lt "$STEP1_MAX_ATTEMPTS" ]] && is_transient_agy_error "$ATTEMPT_LOG"; then
      RETRY_DELAY="${TRANSIENT_BACKOFFS[$((attempt - 1))]}"
      echo "[RETRY] Step 1 failed transiently (exit=${AGY_EXIT}, no conversation created); retrying in ${RETRY_DELAY}s..." | tee -a "$LOG_FILE"
      rm -f "$ATTEMPT_LOG"
      sleep "$RETRY_DELAY"
      continue
    fi

    rm -f "$ATTEMPT_LOG"
    break
  done

  TICKET_CONV_ID=""
  VERIFIED_NEW_CONV=""
  while IFS= read -r cid; do
    [[ -z "$cid" ]] && continue
    IS_SEEN=false
    if [[ ${#SEEN_CONVERSATION_IDS[@]} -gt 0 ]]; then
      for seen_id in "${SEEN_CONVERSATION_IDS[@]}"; do
        if [[ "$seen_id" == "$cid" ]]; then
          IS_SEEN=true
          break
        fi
      done
    fi
    if [[ "$IS_SEEN" == false ]]; then
      SEEN_CONVERSATION_IDS+=("$cid")
      if [[ -z "$VERIFIED_NEW_CONV" ]]; then
        VERIFIED_NEW_CONV="$cid"
      else
        VERIFIED_NEW_CONV="${VERIFIED_NEW_CONV}, ${cid}"
      fi
    fi
  done <<< "$NEW_CONV_IDS"

  if [[ -n "$VERIFIED_NEW_CONV" ]]; then
    if [[ "$VERIFIED_NEW_CONV" == *","* ]]; then
      while IFS= read -r ordered_cid; do
        [[ -z "$ordered_cid" ]] && continue
        if printf '%s\n' "$NEW_CONV_IDS" | grep -Fxq "$ordered_cid"; then
          TICKET_CONV_ID="$ordered_cid"
          break
        fi
      done < <(snapshot_conversation_ids_ordered)
    else
      TICKET_CONV_ID="$VERIFIED_NEW_CONV"
    fi
  fi

  if [[ "$AGY_EXIT" -ne 0 ]]; then
    echo "[STEP 1 ERROR] agy exited with code ${AGY_EXIT} for ticket #${NEXT_ID} (conv=${TICKET_CONV_ID:-none}; log=${LOG_FILE})." >&2
  else
    if [[ -z "$VERIFIED_NEW_CONV" ]]; then
      echo "[CONTEXT ERROR] No new conversation/context was created for ticket #${NEXT_ID}; an old context may have been reused. Exiting with error." >&2
      exit 1
    fi

    if [[ -z "$TICKET_CONV_ID" ]]; then
      echo "[CONTEXT ERROR] Could not isolate a single conversation ID for ticket #${NEXT_ID} (candidates: ${VERIFIED_NEW_CONV})." >&2
      exit 1
    fi
  fi

  EARLY_STATUS="$(get_ticket_status "$NEXT_FILE")"
  if [[ "$AGY_EXIT" -eq 0 ]] && ! is_status_done "$EARLY_STATUS" && ! grep -Fq "<promise>COMPLETE</promise>" "$LOG_FILE"; then
    ACCEPT_PROMPT="$(build_tdd_accept_prompt "$NEXT_ID" "$TICKET_TITLE" "$NEXT_FILE")"
    STEP2_CMD=("${AGY_BASE_CMD[@]}" --conversation "$TICKET_CONV_ID" -p "$ACCEPT_PROMPT")
    STEP2_MAX_ATTEMPTS=$(( ${#TRANSIENT_BACKOFFS[@]} + 1 ))

    for (( attempt=1; attempt<=STEP2_MAX_ATTEMPTS; attempt++ )); do
      ATTEMPT_LOG="$(mktemp)"
      {
        echo ""
        if [[ "$attempt" -eq 1 ]]; then
          echo "--- [STEP 2/2: ACCEPT /tdd PLAN & EXECUTE] #${NEXT_ID} (conv=${TICKET_CONV_ID}) ---"
        else
          echo "--- [STEP 2/2: RETRY ${attempt}/${STEP2_MAX_ATTEMPTS}] #${NEXT_ID} (conv=${TICKET_CONV_ID}) ---"
        fi
      } | tee -a "$LOG_FILE"

      set +e
      "${STEP2_CMD[@]}" </dev/null 2>&1 | tee "$ATTEMPT_LOG" | tee -a "$LOG_FILE"
      AGY_EXIT=${PIPESTATUS[0]}
      set -e

      if [[ "$AGY_EXIT" -eq 0 ]] || is_status_done "$(get_ticket_status "$NEXT_FILE")" || grep -Fq "<promise>COMPLETE</promise>" "$LOG_FILE"; then
        rm -f "$ATTEMPT_LOG"
        break
      fi

      if [[ "$attempt" -lt "$STEP2_MAX_ATTEMPTS" ]] && is_transient_agy_error "$ATTEMPT_LOG"; then
        RETRY_DELAY="${TRANSIENT_BACKOFFS[$((attempt - 1))]}"
        echo "[RETRY] Step 2 failed transiently (exit=${AGY_EXIT}); retrying in ${RETRY_DELAY}s..." | tee -a "$LOG_FILE"
        rm -f "$ATTEMPT_LOG"
        sleep "$RETRY_DELAY"
        continue
      fi

      rm -f "$ATTEMPT_LOG"
      break
    done
  fi

  FINAL_STATUS="$(get_ticket_status "$NEXT_FILE")"
  SENTINEL_FOUND=false
  if grep -Fq "<promise>COMPLETE</promise>" "$LOG_FILE"; then
    SENTINEL_FOUND=true
  fi
  END_ISO="$(date +"%Y-%m-%d %H:%M:%S")"
  END_EPOCH="$(date +%s)"
  DURATION_SEC=$((END_EPOCH - START_EPOCH))

  echo ""
  echo "================================================================="
  if [[ "$AGY_EXIT" -eq 0 ]] && is_status_done "$FINAL_STATUS" && [[ "$SENTINEL_FOUND" == true ]]; then
    echo "[${END_ISO}] [TICKET COMPLETE] #${NEXT_ID} — ${TICKET_TITLE}"
  else
    echo "[${END_ISO}] [TICKET INCOMPLETE] #${NEXT_ID} — ${TICKET_TITLE}"
  fi
  echo "Status   : ${FINAL_STATUS} (agy exit=${AGY_EXIT}, duration=${DURATION_SEC}s)"
  echo "Sentinel : $([[ "$SENTINEL_FOUND" == true ]] && echo "FOUND (<promise>COMPLETE</promise>)" || echo "MISSING")"
  echo "Context  : ${VERIFIED_NEW_CONV:+[NEW] ${VERIFIED_NEW_CONV}}${VERIFIED_NEW_CONV:-<none>}"
  echo "Log file : ${LOG_FILE}"
  echo "================================================================="

  if [[ "$AGY_EXIT" -ne 0 ]] || ! is_status_done "$FINAL_STATUS" || [[ "$SENTINEL_FOUND" == false ]]; then
    echo "Warning: ticket #${NEXT_ID} did not complete cleanly (exit=${AGY_EXIT}, status=${FINAL_STATUS}, sentinel=${SENTINEL_FOUND})." >&2
    if [[ "$CONTINUE_ON_ERROR" == false ]]; then
      echo "Stopping loop so downstream blocked tickets are not skipped silently." >&2
      exit 1
    fi
  fi

  if [[ "$RUN_ONCE" == true ]]; then
    echo "--once specified; stopping after ticket #${NEXT_ID}."
    break
  fi
done
