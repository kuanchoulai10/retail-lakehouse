import { Button, IconChevronDown, IconChevronUp, IconCircleCheck, IconRadar, IconX, StatusBadge, TextLink } from "@retail-lakehouse/design-system";
import { useId, useState } from "react";
import { Link } from "react-router";
import type {
  ReconciliationAssessmentApiResponse,
  ReconciliationDriftedPartitionApiResponse,
  TableReconciliationApiResponse,
} from "@/api/generated/model";
import { RunLink } from "@/components/tabs/RunLink";
import {
  driftedPartitionText,
  formatMeasured,
  formatRule,
  formatWhen,
  isManualRun,
  measurementLabel,
  policyLabel,
  policyOrigin,
  reasonLabel,
  reasonOrder,
  reasonSentence,
  startText,
  wakeText,
} from "@/components/tabs/reconciliationText";
import { formatTimestamp } from "@/format";
import { operationLabel } from "@/lib/operationLabel";
import { policyVersionPath } from "@/lib/policyPaths";

function MetMark({ met }: { met: boolean | null }) {
  if (met === null) return <span aria-hidden="true" className="inline-block w-3.5 shrink-0" />;
  return met ? (
    <>
      <IconCircleCheck aria-hidden="true" size={14} className="shrink-0 text-on-surface-variant" />
      <span className="sr-only">Met:</span>
    </>
  ) : (
    <>
      <IconX aria-hidden="true" size={14} className="shrink-0 text-on-surface-variant" />
      <span className="sr-only">Not met:</span>
    </>
  );
}

function AllMeasurements({ assessment }: { assessment: ReconciliationAssessmentApiResponse }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const label = operationLabel(assessment.operation);
  // Lines with a threshold carry a met mark; conditions combine with OR, which only matters with two or more.
  const deciding = assessment.measurements.filter((m) => m.threshold !== null).length;
  return (
    <>
      <Button
        styleType="ghost"
        size="small"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        className="self-start"
        onClick={() => setOpen((value) => !value)}
      >
        {open ? <IconChevronUp aria-hidden="true" size={14} /> : <IconChevronDown aria-hidden="true" size={14} />}
        All measurements
      </Button>
      {open && (
        <div id={listId} className="type-body-small flex flex-col gap-1">
          {deciding > 1 && (
            <p className="text-on-surface-variant">Starts when any marked line holds</p>
          )}
          <ul aria-label={`All measurements of ${label}`} className="flex flex-col gap-1">
            {assessment.measurements.map((m) => (
              <li key={m.key} className="flex items-center justify-between gap-4">
                <span className="flex min-w-0 items-center gap-1 text-on-surface-variant">
                  <MetMark met={m.met} />
                  {measurementLabel(m.key)}
                </span>
                <span className="shrink-0 tabular-nums text-on-surface">
                  {formatMeasured(m.observed, m.unit)}
                  {m.threshold !== null && <span className="text-on-surface-variant"> / {formatRule(m)}</span>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

// The drifted partitions shown before "Show all"; a table can have many.
const DRIFTED_SHOWN = 10;

// The partitions off the desired state of compaction as of this reconciliation, the longest drifted first.
function DriftedPartitions({ partitions }: { partitions: ReconciliationDriftedPartitionApiResponse[] }) {
  const [all, setAll] = useState(false);
  const labelId = useId();
  const sorted = [...partitions].sort((a, b) => Date.parse(a.since) - Date.parse(b.since));
  const shown = all ? sorted : sorted.slice(0, DRIFTED_SHOWN);
  return (
    <div className="type-body-small flex flex-col gap-1">
      <p id={labelId} className="text-on-surface-variant">
        Drifted partitions
      </p>
      <ul aria-labelledby={labelId} className="flex flex-col gap-1">
        {shown.map((p) => (
          <li key={`${p.spec_id}\u001f${JSON.stringify(p.values)}`} className="flex flex-wrap items-baseline justify-between gap-x-4">
            <span className="min-w-0 break-all font-mono text-on-surface">{driftedPartitionText(p)}</span>
            <span className="sr-only">; </span>
            <span className="shrink-0 tabular-nums text-on-surface-variant">
              since <time dateTime={p.since}>{formatWhen(p.since)}</time>
            </span>
          </li>
        ))}
      </ul>
      {!all && sorted.length > DRIFTED_SHOWN && (
        <Button styleType="ghost" size="small" className="self-start" onClick={() => setAll(true)}>
          Show all {sorted.length}
        </Button>
      )}
    </div>
  );
}

function AssessmentBlock({
  record,
  assessment,
}: {
  record: TableReconciliationApiResponse;
  assessment: ReconciliationAssessmentApiResponse;
}) {
  const headingId = useId();
  const runId = record.plan_start === "started" ? assessment.run_id : null;
  const drifted = assessment.operation === "rewrite_data_files" ? record.drifted_partitions : [];
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-1 border-l-2 border-outline pl-4">
      <div className="flex items-center justify-between gap-2">
        <h3 id={headingId} className="type-label-large text-on-surface">
          {operationLabel(assessment.operation)}
        </h3>
        <StatusBadge status={assessment.due ? "notice" : "neutral"}>{reasonLabel(assessment.reason)}</StatusBadge>
      </div>
      <p className="type-body-small text-on-surface-variant">{reasonSentence(assessment)}</p>
      {assessment.due && <p className="type-body-small text-on-surface-variant">{startText(record)}</p>}
      {runId !== null && <RunLink runId={runId} label="Open maintenance run" className="type-body-small self-start" />}
      {drifted.length > 0 && <DriftedPartitions partitions={drifted} />}
      {assessment.measurements.length > 0 && <AllMeasurements assessment={assessment} />}
    </section>
  );
}

// What woke the table, the policy it used and, for each operation, its maintenance run assessment:
// the reason and its evidence, and for a due one what became of its run; the full measurements sit
// one click further in.
export function ReconciliationPanel({ record }: { record: TableReconciliationApiResponse }) {
  const assessments = [...record.assessments].sort((a, b) => reasonOrder(a.reason) - reasonOrder(b.reason));
  const manual = isManualRun(record);
  return (
    <div className="flex flex-col gap-6">
      <div className="flex gap-2">
        <IconRadar aria-hidden="true" className="mt-0.5 shrink-0 text-on-surface-variant" size={18} />
        <div>
          <p className="type-body-medium text-on-surface">Woken by {wakeText(record)}</p>
          <p className="type-body-small text-on-surface-variant">
            <time dateTime={record.reconciled_at}>{formatTimestamp(record.reconciled_at)}</time>
            {record.dry_run && (manual ? " · dry run is on; a manual run still runs" : " · dry run, nothing was started")}
          </p>
          <p className="type-body-small text-on-surface-variant">
            Policy{" "}
            {record.policy_deleted ? (
              <span className="font-mono">{policyLabel(record)}</span>
            ) : (
              <TextLink asChild inline className="font-mono">
                <Link to={policyVersionPath(record.policy_name, record.policy_version)}>{policyLabel(record)}</Link>
              </TextLink>
            )}
            , {policyOrigin(record)}
          </p>
        </div>
      </div>
      {assessments.map((assessment) => (
        <AssessmentBlock key={assessment.operation} record={record} assessment={assessment} />
      ))}
    </div>
  );
}
