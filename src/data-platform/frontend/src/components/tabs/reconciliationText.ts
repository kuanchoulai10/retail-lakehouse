import type {
  ReconciliationAssessmentApiResponse,
  ReconciliationDriftedPartitionApiResponse,
  ReconciliationMeasurementApiResponse,
  TableReconciliationApiResponse,
} from "@/api/generated/model";
import { formatBytes, formatCount, formatSeconds } from "@/format";
import { operationLabel } from "@/lib/operationLabel";
import { targetKind, targetName } from "@/lib/policyPaths";
import { sentenceCase } from "@/lib/sentenceCase";

// What a reconciliation's record says, in words: the line headline, the wake reasons, one reason
// sentence per maintenance run assessment and what became of the plan's start. Built from the
// structured record so the wording can change without a migration (spec, "The reason sentence is
// not stored"). Glossary terms keep the glossary's words.

// The order the drawer lists assessments in: what is due first, then what waits for a person or for
// writes, then what was held or not needed.
const REASON_ORDER = [
  "drifted",
  "run_cooldown_elapsed",
  "manually_requested",
  "needs_manual_intervention",
  "waiting_for_writes",
  "at_desired_state",
  "in_run_cooldown",
  "in_failure_backoff",
  "not_in_policy",
  "not_requested",
] as const;

const REASON_LABELS: Record<string, string> = {
  drifted: "Drifted",
  run_cooldown_elapsed: "Run cooldown elapsed",
  manually_requested: "Manually requested",
  at_desired_state: "At desired state",
  in_run_cooldown: "In run cooldown",
  in_failure_backoff: "In failure backoff",
  needs_manual_intervention: "Needs manual intervention",
  not_in_policy: "Not in policy",
  not_requested: "Not requested",
  waiting_for_writes: "Waiting for writes",
};

// The order wake reasons are defined in; it breaks ties between equally frequent reasons.
const WAKE_REASONS: [string, string][] = [
  ["schedule", "Schedule"],
  ["catalog_commit", "Catalog commit"],
  ["table_managed", "Table managed"],
  ["policy_changed", "Policy changed"],
  ["manual_run", "Manual run"],
  ["reconcile_now", "Reconcile now"],
  ["previous_run_finished", "Previous run finished"],
];

const MEASUREMENT_LABELS: Record<string, string> = {
  reducible_files: "Reducible files",
  target_file_size: "Target file size",
  qualifying_partitions: "Qualifying partitions",
  selected_partitions: "Selected partitions",
  waiting_partitions: "Partitions being written",
  small_manifests: "Small manifests",
  expirable_snapshots: "Expirable snapshots",
};

const COMPARISON_SYMBOLS: Record<string, string> = { ">=": "≥", ">": ">", "<": "<", "<=": "≤" };

const WHEN_FORMAT = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function reasonLabel(reason: string): string {
  return REASON_LABELS[reason] ?? sentenceCase(reason);
}

export function measurementLabel(key: string): string {
  return MEASUREMENT_LABELS[key] ?? sentenceCase(key);
}

export function formatMeasured(value: number, unit: string): string {
  switch (unit) {
    case "bytes":
      return formatBytes(value);
    case "seconds":
      return formatSeconds(value);
    default:
      return formatCount(value);
  }
}

// "≥ 5", or "" for a context measurement, which has no threshold.
export function formatRule(m: ReconciliationMeasurementApiResponse): string {
  if (m.threshold === null || m.comparison === null) return "";
  return `${COMPARISON_SYMBOLS[m.comparison] ?? m.comparison} ${formatMeasured(m.threshold, m.unit)}`;
}

export function reasonOrder(reason: string): number {
  const index = (REASON_ORDER as readonly string[]).indexOf(reason);
  return index === -1 ? REASON_ORDER.length : index;
}

// A manual run is read from what the reconciliation decided, not from what woke it: its
// assessments are the requested operations (manually requested) and the others (not requested).
// A skip has no assessment, so it is never a manual run, whatever woke it.
export function isManualRun(r: TableReconciliationApiResponse): boolean {
  return r.assessments.some((a) => a.reason === "manually_requested" || a.reason === "not_requested");
}

// The due assessments' operations, in execution order: the maintenance plan, or under a dry run
// what it would have been.
function dueOperations(r: TableReconciliationApiResponse): string[] {
  return r.assessments.filter((a) => a.due).map((a) => operationLabel(a.operation));
}

// Whether the line shows something started, being started or, in a dry run, that would have started.
export function startedSomething(r: TableReconciliationApiResponse): boolean {
  if (r.plan_start === "started" || r.plan_start === "pending") return true;
  return r.plan_start === "nothing_to_start" && r.assessments.some((a) => a.due);
}

const TIME_FORMAT = new Intl.DateTimeFormat("en-US", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

export function formatTime(iso: string): string {
  return TIME_FORMAT.format(new Date(iso));
}

function skipText(r: TableReconciliationApiResponse): string {
  return `skipped: table ${(r.skip_reason ?? "skipped").replaceAll("_", " ")}`;
}

// Consecutive reconciliations with the same fold key fold into one line, so hourly passes that
// did nothing, or an hourly skip of a table missing from the catalog, do not drown the ones that did something.
// A change of policy or version breaks the fold, so a fold decided under one policy version only.
// null: the reconciliation did something and always gets its own line.
export function foldKey(r: TableReconciliationApiResponse): string | null {
  const quiet = r.plan_start === "nothing_to_start" && !r.assessments.some((a) => a.due);
  return quiet ? `${headline(r)}\u001f${policyLabel(r)}` : null;
}

// "{n} reconciliations found nothing to do, {first}–{last}" for records newest first, or
// "{n} reconciliations skipped: table not found, …" for a stretch of skips.
export function foldText(records: TableReconciliationApiResponse[]): string {
  const newest = records[0];
  const oldest = records.at(-1);
  if (newest === undefined || oldest === undefined) return "";
  const what = newest.outcome === "skipped" ? skipText(newest) : "found nothing to do";
  return `${records.length} reconciliations ${what}, ${formatTime(oldest.reconciled_at)}–${formatTime(newest.reconciled_at)}`;
}

const HEADLINE_OF_PLAN_START: Record<string, string> = {
  started: "Started",
  pending: "Starting",
  start_failed: "Could not start",
  not_started: "Did not start",
  nothing_to_start: "Would start",
};

// What the reconciliation did, from its plan start: a pending plan is starting its runs; only a dry
// run with due assessments would start them.
export function headline(r: TableReconciliationApiResponse): string {
  if (r.outcome === "skipped") {
    const text = skipText(r);
    return text.charAt(0).toUpperCase() + text.slice(1);
  }
  const due = dueOperations(r);
  if (due.length === 0) return "Nothing to do";
  const verb = HEADLINE_OF_PLAN_START[r.plan_start] ?? sentenceCase(r.plan_start);
  const note = r.plan_start === "started" && r.dry_run && isManualRun(r) ? " (manual run, dry run is on)" : "";
  return `${verb} ${due.join(", ")}${note}`;
}

const START_TEXT: Record<string, string> = {
  started: "Run started.",
  pending: "Run starting.",
  start_failed: "The run could not be started.",
  not_started: "Not started: the plan was given up before its start.",
  nothing_to_start: "Would start a run; dry run is on.",
};

// What became of a due assessment's run, from the reconciliation's plan start.
export function startText(r: TableReconciliationApiResponse): string {
  return START_TEXT[r.plan_start] ?? `${sentenceCase(r.plan_start)}.`;
}

// Each wake reason with its count, the most frequent first, ties in the order reasons are defined.
export function wakeReasons(r: TableReconciliationApiResponse): { label: string; count: number }[] {
  const known = WAKE_REASONS.filter(([reason]) => (r.wake_reasons[reason] ?? 0) > 0).map(([reason, label]) => ({
    label,
    count: r.wake_reasons[reason] ?? 0,
  }));
  const unknown = Object.entries(r.wake_reasons)
    .filter(([reason, count]) => count > 0 && !WAKE_REASONS.some(([k]) => k === reason))
    .map(([reason, count]) => ({ label: sentenceCase(reason), count }));
  return [...known, ...unknown].sort((a, b) => b.count - a.count);
}

function wakeLabel({ label, count }: { label: string; count: number }): string {
  return count > 1 ? `${label} × ${count}` : label;
}

export function mainWakeText(r: TableReconciliationApiResponse): string {
  const main = wakeReasons(r)[0];
  return main === undefined ? "Unknown" : wakeLabel(main);
}

export function wakeText(r: TableReconciliationApiResponse): string {
  return wakeReasons(r).map(wakeLabel).join(", ");
}

// "reducible files 1,240 (needs ≥ 5)". In partition scope the observed value is a sum over the
// qualifying partitions while the threshold applies to each one, so it says so instead of
// implying the sum was compared with the threshold.
function cite(m: ReconciliationMeasurementApiResponse, a: ReconciliationAssessmentApiResponse): string {
  const name = measurementLabel(m.key).toLowerCase();
  const observed = formatMeasured(m.observed, m.unit);
  const partitions = a.measurements.find((other) => other.key === "qualifying_partitions");
  if (m.key === "reducible_files" && partitions !== undefined) {
    const count = partitions.observed;
    return `${name} ${observed} across ${formatCount(count)} ${count === 1 ? "partition" : "partitions"} (needs ${formatRule(m)} per partition)`;
  }
  return `${name} ${observed} (needs ${formatRule(m)})`;
}

function deciding(a: ReconciliationAssessmentApiResponse): ReconciliationMeasurementApiResponse[] {
  return a.measurements.filter((m) => m.threshold !== null);
}

function citeAll(ms: ReconciliationMeasurementApiResponse[], a: ReconciliationAssessmentApiResponse): string {
  return ms.map((m) => cite(m, a)).join(" and ");
}

// The deciding measurements that keep it at the desired state. Conditions combine with OR, so that
// is every one when none was met, and none as soon as one was.
function holdingBack(a: ReconciliationAssessmentApiResponse): ReconciliationMeasurementApiResponse[] {
  const ms = deciding(a);
  return ms.some((m) => m.met === true) ? [] : ms;
}

// "Nov 14, 10:02", in the viewer's time zone.
export function formatWhen(iso: string): string {
  return WHEN_FORMAT.format(new Date(iso));
}

// "last run Nov 14, 10:02, next eligible Nov 14, 11:02": the times a held run is judged by, the
// ones the record has.
function runTimes(a: ReconciliationAssessmentApiResponse): string {
  const times = [
    a.last_run_at === null ? null : `last run ${formatWhen(a.last_run_at)}`,
    a.next_eligible_at === null ? null : `next eligible ${formatWhen(a.next_eligible_at)}`,
  ].filter((part) => part !== null);
  return times.join(", ");
}

// " Drifted from the desired state: …", the drift a held run would correct; empty when nothing drifted.
function driftNote(a: ReconciliationAssessmentApiResponse): string {
  const met = deciding(a).filter((m) => m.met === true);
  return met.length === 0 ? "" : ` Drifted from the desired state: ${citeAll(met, a)}.`;
}

// " This run compacts 10 of them; 3 are still being written": what a capped or waiting-out run
// leaves for a later check. Empty when the run takes every partition over the target.
function partitionSelectionNote(a: ReconciliationAssessmentApiResponse): string {
  const observed = (key: string) => a.measurements.find((m) => m.key === key)?.observed;
  const qualifying = observed("qualifying_partitions");
  const selected = observed("selected_partitions");
  const waiting = observed("waiting_partitions") ?? 0;
  const compacts =
    selected !== undefined && qualifying !== undefined && selected < qualifying
      ? ` This run compacts ${formatCount(selected)} of them`
      : "";
  const writing = waiting > 0 ? `; ${formatCount(waiting)} ${waiting === 1 ? "is" : "are"} still being written` : "";
  return compacts === "" ? "" : `${compacts}${writing}.`;
}

function withTimes(lead: string, times: string): string {
  return times === "" ? `${lead}.` : `${lead}: ${times}.`;
}

// One sentence, or two, saying why from the assessment's reason and its evidence, citing only the
// measurements that decide; context measurements are left out.
export function reasonSentence(a: ReconciliationAssessmentApiResponse): string {
  switch (a.reason) {
    case "drifted": {
      const met = deciding(a).filter((m) => m.met === true);
      if (met.length === 0) return "Drifted from the desired state.";
      return `Drifted from the desired state: ${citeAll(met, a)}.${partitionSelectionNote(a)}`;
    }
    case "run_cooldown_elapsed":
      return a.last_run_at === null
        ? "Run cooldown elapsed: it has not run on this table yet."
        : `Run cooldown elapsed: last run ${formatWhen(a.last_run_at)}.`;
    case "manually_requested":
      return "Asked for in a manual run.";
    case "not_requested":
      return "Not part of this manual run.";
    case "at_desired_state": {
      const held = holdingBack(a);
      return held.length > 0 ? `At the desired state: ${citeAll(held, a)}.` : "At the desired state.";
    }
    case "in_run_cooldown":
      return `${withTimes("In run cooldown", runTimes(a))}${driftNote(a)}`;
    case "in_failure_backoff": {
      const failures = `${formatCount(a.consecutive_failures)} failed ${a.consecutive_failures === 1 ? "run" : "runs"}`;
      return `${withTimes(`In failure backoff after ${failures}`, runTimes(a))}${driftNote(a)}`;
    }
    case "needs_manual_intervention": {
      const why = a.intervention_reason === null ? "Needs manual intervention." : `Needs manual intervention: ${a.intervention_reason}.`;
      return `${why} It waits for a manual run or a policy change.`;
    }
    case "waiting_for_writes": {
      const times = [
        a.last_written_at === null ? null : `last write ${formatWhen(a.last_written_at)}`,
        a.next_eligible_at === null ? null : `next eligible ${formatWhen(a.next_eligible_at)}`,
      ].filter((part) => part !== null);
      const when = times.length === 0 ? "" : `; ${times.join(", ")}`;
      return `Waiting for writes: every drifted partition is still being written${when}.${driftNote(a)}`;
    }
    case "not_in_policy":
      return "Not in the policy.";
    default:
      return `${reasonLabel(a.reason)}.`;
  }
}

// "spec 0: eu, 20412": a drifted partition by its spec and its values as Iceberg stores them.
export function driftedPartitionText(p: ReconciliationDriftedPartitionApiResponse): string {
  return `spec ${p.spec_id}: ${p.values.map((v) => (v === null ? "null" : String(v))).join(", ")}`;
}

// "nightly v4": the policy and the version this reconciliation decided with. A policy deleted
// since keeps the name it had when the reconciliation was recorded: "nightly v4 (deleted)".
export function policyLabel(r: TableReconciliationApiResponse): string {
  const label = `${r.policy_name} v${r.policy_version}`;
  return r.policy_deleted ? `${label} (deleted)` : label;
}

// Where that policy came from, relative to this table, to follow "Policy nightly v4, ".
export function policyOrigin(r: TableReconciliationApiResponse): string {
  const target = r.policy_target;
  if (target === null) return "the platform default";
  if (target.type === "table") return "attached to this table";
  return `inherited from ${targetKind(target)} ${targetName(target)}`;
}
