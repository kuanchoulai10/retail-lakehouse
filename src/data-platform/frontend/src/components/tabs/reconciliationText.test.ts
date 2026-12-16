import { describe, expect, it } from "vitest";
import type {
  ReconciliationAssessmentApiResponse,
  ReconciliationMeasurementApiResponse,
  TableReconciliationApiResponse,
} from "../../api/generated/model";
import { DEFAULT_POLICY_ID, NIGHTLY_POLICY_ID } from "../../test/fixtures";
import {
  driftedPartitionText,
  foldKey,
  foldText,
  headline,
  isManualRun,
  measurementLabel,
  policyLabel,
  policyOrigin,
  reasonLabel,
  reasonOrder,
  reasonSentence,
  startText,
  wakeText,
} from "./reconciliationText";

function measurement(overrides: Partial<ReconciliationMeasurementApiResponse>): ReconciliationMeasurementApiResponse {
  return { key: "small_manifests", observed: 12, unit: "count", threshold: 20, comparison: ">=", met: false, ...overrides };
}

function context(key: string, observed: number, unit = "count"): ReconciliationMeasurementApiResponse {
  return { key, observed, unit, threshold: null, comparison: null, met: null };
}

function op(overrides: Partial<ReconciliationAssessmentApiResponse>): ReconciliationAssessmentApiResponse {
  const reason = overrides.reason ?? "at_desired_state";
  return {
    operation: "rewrite_manifests",
    reason,
    due: ["drifted", "run_cooldown_elapsed", "manually_requested"].includes(reason),
    measurements: [measurement({})],
    next_eligible_at: null,
    last_run_at: null,
    consecutive_failures: 0,
    intervention_reason: null,
    last_written_at: null,
    run_id: null,
    ...overrides,
  };
}

function record(overrides: Partial<TableReconciliationApiResponse>): TableReconciliationApiResponse {
  return {
    reconciliation_id: "rec-1",
    table_uuid: "uuid-orders",
    reconciled_at: "2026-11-10T10:42:00Z",
    wake_reasons: { schedule: 1 },
    dry_run: false,
    outcome: "planned",
    skip_reason: null,
    assessments: [],
    drifted_partitions: [],
    plan_start: "nothing_to_start",
    policy_id: DEFAULT_POLICY_ID,
    policy_name: "default",
    policy_deleted: false,
    policy_version: 1,
    policy_target: null,
    ...overrides,
  };
}

const REDUCIBLE_MET = measurement({ key: "reducible_files", observed: 1240, threshold: 5, met: true });

// Local times, so the clock times read the same in any time zone.
const local = (day: number, hour: number, minute = 0) => new Date(2026, 10, day, hour, minute).toISOString();

describe("headline", () => {
  const due = [
    op({ operation: "rewrite_data_files", reason: "drifted" }),
    op({ operation: "rewrite_manifests", reason: "at_desired_state" }),
    op({ operation: "expire_snapshots", reason: "drifted" }),
  ];

  it("names the operations a started plan started", () => {
    const r = record({
      plan_start: "started",
      assessments: [
        op({ operation: "rewrite_data_files", reason: "drifted", run_id: "mr-42" }),
        op({ operation: "expire_snapshots", reason: "drifted", run_id: "mr-43" }),
      ],
    });
    expect(headline(r)).toBe("Started Rewrite data files, Expire snapshots");
  });

  it("says a pending plan is starting, never that it would start", () => {
    expect(headline(record({ plan_start: "pending", assessments: due }))).toBe("Starting Rewrite data files, Expire snapshots");
  });

  it("says so when the start failed", () => {
    expect(headline(record({ plan_start: "start_failed", assessments: due }))).toBe(
      "Could not start Rewrite data files, Expire snapshots",
    );
  });

  it("says a plan given up before its start did not start", () => {
    expect(headline(record({ plan_start: "not_started", assessments: due }))).toBe(
      "Did not start Rewrite data files, Expire snapshots",
    );
  });

  it("says would start for a dry run with due assessments", () => {
    expect(headline(record({ dry_run: true, plan_start: "nothing_to_start", assessments: due }))).toBe(
      "Would start Rewrite data files, Expire snapshots",
    );
  });

  it("is nothing to do when nothing is due", () => {
    expect(headline(record({ plan_start: "nothing_to_start", assessments: [op({})] }))).toBe("Nothing to do");
    expect(headline(record({ dry_run: true, plan_start: "nothing_to_start", assessments: [op({})] }))).toBe("Nothing to do");
  });

  it("names the skip reason", () => {
    expect(headline(record({ outcome: "skipped", skip_reason: "unmanaged" }))).toBe("Skipped: table unmanaged");
    expect(headline(record({ outcome: "skipped", skip_reason: "not_found" }))).toBe("Skipped: table not found");
  });

  it("explains a manual run in dry run, so started and dry run do not read as a contradiction", () => {
    const r = record({
      dry_run: true,
      wake_reasons: { manual_run: 1 },
      plan_start: "started",
      assessments: [op({ operation: "remove_orphan_files", reason: "manually_requested", measurements: [], run_id: "mr-44" })],
    });
    expect(headline(r)).toBe("Started Remove orphan files (manual run, dry run is on)");
  });

  it("explains a manual run read from its assessments when no manual run woke it", () => {
    const r = record({
      dry_run: true,
      wake_reasons: { catalog_commit: 2, schedule: 1 },
      plan_start: "started",
      assessments: [
        op({ operation: "remove_orphan_files", reason: "manually_requested", measurements: [], run_id: "mr-44" }),
        op({ operation: "rewrite_manifests", reason: "not_requested", measurements: [] }),
      ],
    });
    expect(headline(r)).toBe("Started Remove orphan files (manual run, dry run is on)");
  });
});

describe("isManualRun", () => {
  it("is a manual run when an assessment was manually requested or not requested, whatever woke it", () => {
    expect(isManualRun(record({ assessments: [op({ reason: "manually_requested" })] }))).toBe(true);
    expect(isManualRun(record({ assessments: [op({ reason: "not_requested" })] }))).toBe(true);
  });

  it("is not a manual run when no assessment says so, even when a manual run woke it", () => {
    expect(isManualRun(record({ wake_reasons: { manual_run: 1 }, assessments: [op({ reason: "drifted" })] }))).toBe(false);
    expect(
      isManualRun(record({ wake_reasons: { manual_run: 1 }, outcome: "skipped", skip_reason: "not_found", assessments: [] })),
    ).toBe(false);
  });
});

describe("startText", () => {
  it("says what became of a due assessment's run, from the plan start", () => {
    expect(startText(record({ plan_start: "started" }))).toBe("Run started.");
    expect(startText(record({ plan_start: "pending" }))).toBe("Run starting.");
    expect(startText(record({ plan_start: "start_failed" }))).toBe("The run could not be started.");
    expect(startText(record({ plan_start: "not_started" }))).toBe("Not started: the plan was given up before its start.");
    expect(startText(record({ dry_run: true, plan_start: "nothing_to_start" }))).toBe("Would start a run; dry run is on.");
  });
});

describe("wakeText", () => {
  it("puts the most frequent reason first, with counts above one", () => {
    expect(wakeText(record({ wake_reasons: { schedule: 1, catalog_commit: 3 } }))).toBe("Catalog commit × 3, Schedule");
  });

  it("breaks ties in the order the reasons are defined", () => {
    expect(wakeText(record({ wake_reasons: { previous_run_finished: 1, policy_changed: 1, schedule: 1 } }))).toBe(
      "Schedule, Policy changed, Previous run finished",
    );
  });

  it("names a table that became managed and ranks it right after a catalog commit", () => {
    expect(wakeText(record({ wake_reasons: { policy_changed: 1, table_managed: 1, catalog_commit: 1 } }))).toBe(
      "Catalog commit, Table managed, Policy changed",
    );
  });

  it("reads a table that became managed as Table managed", () => {
    expect(wakeText(record({ wake_reasons: { table_managed: 1 } }))).toBe("Table managed");
  });
});

describe("reasonSentence", () => {
  it("drifted cites the met deciding measurements", () => {
    expect(reasonSentence(op({ reason: "drifted", measurements: [REDUCIBLE_MET, context("target_file_size", 134217728, "bytes")] }))).toBe(
      "Drifted from the desired state: reducible files 1,240 (needs ≥ 5).",
    );
  });

  it("words partition-scope compaction per partition, never comparing the sum with the threshold", () => {
    const measurements = [REDUCIBLE_MET, context("target_file_size", 134217728, "bytes"), context("qualifying_partitions", 3)];
    expect(reasonSentence(op({ reason: "drifted", operation: "rewrite_data_files", measurements }))).toBe(
      "Drifted from the desired state: reducible files 1,240 across 3 partitions (needs ≥ 5 per partition).",
    );
  });

  it("an operation with nothing to measure names its last run once its run cooldown elapsed", () => {
    expect(
      reasonSentence(op({ reason: "run_cooldown_elapsed", operation: "remove_orphan_files", measurements: [], last_run_at: local(3, 2) })),
    ).toBe("Run cooldown elapsed: last run Nov 3, 02:00.");
    expect(reasonSentence(op({ reason: "run_cooldown_elapsed", operation: "remove_orphan_files", measurements: [] }))).toBe(
      "Run cooldown elapsed: it has not run on this table yet.",
    );
  });

  it("manually requested and not requested read as a manual run", () => {
    expect(reasonSentence(op({ reason: "manually_requested", measurements: [] }))).toBe("Asked for in a manual run.");
    expect(reasonSentence(op({ reason: "not_requested", measurements: [] }))).toBe("Not part of this manual run.");
  });

  it("at desired state cites the unmet measurements", () => {
    expect(reasonSentence(op({ reason: "at_desired_state" }))).toBe("At the desired state: small manifests 12 (needs ≥ 20).");
  });

  it("at desired state with no qualifying partition says so per partition", () => {
    const measurements = [measurement({ key: "reducible_files", observed: 0, threshold: 5 }), context("qualifying_partitions", 0)];
    expect(reasonSentence(op({ reason: "at_desired_state", measurements }))).toBe(
      "At the desired state: reducible files 0 across 0 partitions (needs ≥ 5 per partition).",
    );
  });

  it("at desired state with no condition met cites every deciding measurement", () => {
    const measurements = [
      measurement({ key: "small_manifests", observed: 12, threshold: 20, met: false }),
      measurement({ key: "manifests_per_snapshot", observed: 61, threshold: 100, comparison: ">", met: false }),
    ];
    expect(reasonSentence(op({ reason: "at_desired_state", measurements }))).toBe(
      "At the desired state: small manifests 12 (needs ≥ 20) and manifests per snapshot 61 (needs > 100).",
    );
  });

  it("in run cooldown names the last run and the next eligible time, then the drift", () => {
    const sentence = reasonSentence(
      op({
        reason: "in_run_cooldown",
        operation: "expire_snapshots",
        measurements: [measurement({ key: "expirable_snapshots", observed: 312, threshold: 1, met: true })],
        last_run_at: local(14, 10, 2),
        next_eligible_at: local(14, 11, 2),
      }),
    );
    expect(sentence).toBe(
      "In run cooldown: last run Nov 14, 10:02, next eligible Nov 14, 11:02. Drifted from the desired state: expirable snapshots 312 (needs ≥ 1).",
    );
  });

  it("in run cooldown with nothing measured only names the times", () => {
    expect(
      reasonSentence(
        op({ reason: "in_run_cooldown", operation: "remove_orphan_files", measurements: [], last_run_at: local(7, 3), next_eligible_at: local(14, 3) }),
      ),
    ).toBe("In run cooldown: last run Nov 7, 03:00, next eligible Nov 14, 03:00.");
  });

  it("in failure backoff names the failed runs, the last run and the next eligible time", () => {
    const sentence = reasonSentence(
      op({
        reason: "in_failure_backoff",
        operation: "rewrite_data_files",
        measurements: [REDUCIBLE_MET, context("qualifying_partitions", 2)],
        last_run_at: local(14, 10, 2),
        next_eligible_at: local(14, 18, 2),
        consecutive_failures: 3,
      }),
    );
    expect(sentence).toBe(
      "In failure backoff after 3 failed runs: last run Nov 14, 10:02, next eligible Nov 14, 18:02. Drifted from the desired state: reducible files 1,240 across 2 partitions (needs ≥ 5 per partition).",
    );
    expect(sentence).not.toMatch(/\([^)]*\(/);
  });

  it("in failure backoff after one failed run says run", () => {
    expect(
      reasonSentence(
        op({ reason: "in_failure_backoff", measurements: [], last_run_at: local(14, 10), next_eligible_at: local(14, 12), consecutive_failures: 1 }),
      ),
    ).toBe("In failure backoff after 1 failed run: last run Nov 14, 10:00, next eligible Nov 14, 12:00.");
  });

  it("needs manual intervention quotes its reason", () => {
    expect(
      reasonSentence(op({ operation: "rewrite_data_files", reason: "needs_manual_intervention", intervention_reason: "out of memory at size L" })),
    ).toBe("Needs manual intervention: out of memory at size L. It waits for a manual run or a policy change.");
  });

  it("waiting for writes names the latest write and the next eligible time", () => {
    const measurements = [REDUCIBLE_MET, context("qualifying_partitions", 2)];
    expect(
      reasonSentence(
        op({
          operation: "rewrite_data_files",
          reason: "waiting_for_writes",
          measurements,
          last_written_at: local(20, 10, 40),
          next_eligible_at: local(20, 10, 42),
        }),
      ),
    ).toBe(
      "Waiting for writes: every drifted partition is still being written; last write Nov 20, 10:40, next eligible Nov 20, 10:42. Drifted from the desired state: reducible files 1,240 across 2 partitions (needs ≥ 5 per partition).",
    );
  });

  it("says how many partitions a capped run compacts", () => {
    const measurements = [REDUCIBLE_MET, context("qualifying_partitions", 25), context("selected_partitions", 10), context("waiting_partitions", 3)];
    expect(reasonSentence(op({ operation: "rewrite_data_files", reason: "drifted", measurements }))).toBe(
      "Drifted from the desired state: reducible files 1,240 across 25 partitions (needs ≥ 5 per partition). This run compacts 10 of them; 3 are still being written.");
  });

  it("says one partition is still being written", () => {
    const measurements = [REDUCIBLE_MET, context("qualifying_partitions", 2), context("selected_partitions", 1), context("waiting_partitions", 1)];
    expect(reasonSentence(op({ operation: "rewrite_data_files", reason: "drifted", measurements }))).toBe(
      "Drifted from the desired state: reducible files 1,240 across 2 partitions (needs ≥ 5 per partition). This run compacts 1 of them; 1 is still being written.");
  });

  it("says a capped run compacts some partitions when none is being written", () => {
    const measurements = [REDUCIBLE_MET, context("qualifying_partitions", 25), context("selected_partitions", 10), context("waiting_partitions", 0)];
    expect(reasonSentence(op({ operation: "rewrite_data_files", reason: "drifted", measurements }))).toBe(
      "Drifted from the desired state: reducible files 1,240 across 25 partitions (needs ≥ 5 per partition). This run compacts 10 of them.");
  });

  it("adds nothing when the run takes every partition over the target", () => {
    const measurements = [REDUCIBLE_MET, context("qualifying_partitions", 3), context("selected_partitions", 3), context("waiting_partitions", 0)];
    expect(reasonSentence(op({ operation: "rewrite_data_files", reason: "drifted", measurements }))).toBe(
      "Drifted from the desired state: reducible files 1,240 across 3 partitions (needs ≥ 5 per partition).");
  });

  it("not in policy says the operation is not in the policy", () => {
    expect(reasonSentence(op({ reason: "not_in_policy", measurements: [] }))).toBe("Not in the policy.");
  });

  it("formats bytes and seconds in their unit", () => {
    const m = measurement({ key: "small_manifests", observed: 2048, unit: "bytes", threshold: 1024, comparison: ">", met: true });
    expect(reasonSentence(op({ reason: "drifted", measurements: [m] }))).toBe("Drifted from the desired state: small manifests 2.0 KB (needs > 1.0 KB).");
    const s = measurement({ key: "oldest_snapshot_age", observed: 7200, unit: "seconds", threshold: 3600, comparison: ">=", met: true });
    expect(reasonSentence(op({ reason: "drifted", measurements: [s] }))).toBe("Drifted from the desired state: oldest snapshot age 2 h (needs ≥ 1 h).");
  });
});

describe("reasonLabel and reasonOrder", () => {
  it("labels every reason in the glossary's words", () => {
    expect(
      [
        "drifted",
        "run_cooldown_elapsed",
        "manually_requested",
        "at_desired_state",
        "in_run_cooldown",
        "in_failure_backoff",
        "needs_manual_intervention",
        "not_in_policy",
        "not_requested",
        "waiting_for_writes",
      ].map(reasonLabel),
    ).toEqual([
      "Drifted",
      "Run cooldown elapsed",
      "Manually requested",
      "At desired state",
      "In run cooldown",
      "In failure backoff",
      "Needs manual intervention",
      "Not in policy",
      "Not requested",
      "Waiting for writes",
    ]);
    expect(measurementLabel("selected_partitions")).toBe("Selected partitions");
    expect(measurementLabel("waiting_partitions")).toBe("Partitions being written");
  });

  it("lists what is due first, then what waits for a person or for writes, then what was not needed", () => {
    const order = (reason: string) => reasonOrder(reason);
    expect(order("manually_requested")).toBeLessThan(order("needs_manual_intervention"));
    expect(order("needs_manual_intervention")).toBeLessThan(order("waiting_for_writes"));
    expect(order("waiting_for_writes")).toBeLessThan(order("at_desired_state"));
    expect(order("in_failure_backoff")).toBeLessThan(order("not_in_policy"));
    expect(order("not_in_policy")).toBeLessThan(order("not_requested"));
  });

  it("gives a reason it does not know a sentence-case label, sorted last, and a sentence", () => {
    expect(reasonLabel("all_held")).toBe("All held");
    expect(reasonOrder("all_held")).toBeGreaterThan(reasonOrder("not_requested"));
    expect(reasonSentence(op({ reason: "all_held" }))).toBe("All held.");
  });
});

describe("driftedPartitionText", () => {
  it("names the spec and the values, a null value as null", () => {
    expect(driftedPartitionText({ spec_id: 0, values: ["eu", 20412], since: local(19, 10) })).toBe("spec 0: eu, 20412");
    expect(driftedPartitionText({ spec_id: 2, values: [null, true, 1.5], since: local(19, 10) })).toBe("spec 2: null, true, 1.5");
  });
});

describe("foldText", () => {
  const at = (hour: number) => local(10, hour, 42);

  it("names a quiet stretch by its first and last time", () => {
    const records = [record({ reconciled_at: at(4) }), record({ reconciled_at: at(3) })];
    expect(foldText(records)).toBe("2 reconciliations found nothing to do, 03:42–04:42");
  });

  it("names a stretch of skips by the skip reason", () => {
    const records = [4, 3, 2].map((hour) =>
      record({ reconciled_at: at(hour), outcome: "skipped", skip_reason: "not_found", wake_reasons: { schedule: 1 } }),
    );
    expect(foldText(records)).toBe("3 reconciliations skipped: table not found, 02:42–04:42");
  });
});

describe("policyLabel", () => {
  it("names the policy and the version the reconciliation used", () => {
    expect(policyLabel(record({ policy_name: "nightly", policy_version: 4 }))).toBe("nightly v4");
  });

  it("names a policy deleted since by the name it had, marked deleted", () => {
    expect(
      policyLabel(record({ policy_id: NIGHTLY_POLICY_ID, policy_name: "nightly", policy_deleted: true, policy_version: 4 })),
    ).toBe("nightly v4 (deleted)");
  });
});

describe("policyOrigin", () => {
  it("says where the policy came from", () => {
    expect(policyOrigin(record({ policy_target: null }))).toBe("the platform default");
    expect(policyOrigin(record({ policy_target: { type: "table", path: ["iceberg", "retail", "orders"] } }))).toBe(
      "attached to this table",
    );
    expect(policyOrigin(record({ policy_target: { type: "namespace", path: ["iceberg", "retail"] } }))).toBe(
      "inherited from namespace iceberg.retail",
    );
  });
});

describe("foldKey", () => {
  it("keeps quiet records under different policy versions apart", () => {
    expect(foldKey(record({ policy_version: 1 }))).not.toBe(foldKey(record({ policy_version: 2 })));
  });

  it("folds only a record with nothing to start and nothing due", () => {
    const due = [op({ operation: "rewrite_data_files", reason: "drifted" })];
    expect(foldKey(record({ plan_start: "nothing_to_start", assessments: [op({})] }))).not.toBeNull();
    expect(foldKey(record({ plan_start: "nothing_to_start", outcome: "skipped", skip_reason: "not_found" }))).not.toBeNull();
    for (const planStart of ["started", "pending", "start_failed", "not_started"]) {
      expect(foldKey(record({ plan_start: planStart, assessments: due }))).toBeNull();
    }
    expect(foldKey(record({ dry_run: true, plan_start: "nothing_to_start", assessments: due }))).toBeNull();
  });
});
