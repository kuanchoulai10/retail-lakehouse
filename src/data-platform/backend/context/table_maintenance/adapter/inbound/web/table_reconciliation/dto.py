"""Define the table reconciliation API DTOs."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ReconciliationMeasurementApiResponse(BaseModel):
    """Describe one measurement; threshold, comparison and met are null for context."""

    model_config = ConfigDict(from_attributes=True)

    key: str = Field(description="What was measured, such as `reducible_files` or `small_manifests`.")
    observed: int = Field(description="The value the reconciliation observed, in `unit`.")
    unit: str = Field(description="The unit of `observed` and `threshold`: `count`, `bytes` or `seconds`.")
    threshold: int | None = Field(
        description="The desired state's limit the observed value is compared with; null for context."
    )
    comparison: str | None = Field(
        description="How the observed value is compared with the threshold (`>=`, `>`, `<`, `<=`); null for context."
    )
    met: bool | None = Field(
        description=(
            "Whether the comparison holds, which marks the measurement as past its target (the reason may still "
            "be held back or waiting); null for context."
        )
    )


class ReconciliationAssessmentApiResponse(BaseModel):
    """Describe the maintenance run assessment of one operation: its reason, whether it is due, and the evidence."""

    model_config = ConfigDict(from_attributes=True)

    operation: str = Field(description="The operation assessed, such as `rewrite_data_files`.")
    reason: str = Field(
        description=(
            "Why a run is due or not. Due: `drifted`, `run_cooldown_elapsed`, `manually_requested`. Not due: "
            "`at_desired_state`, `in_run_cooldown`, `in_failure_backoff`, `needs_manual_intervention`, "
            "`not_in_policy`, `not_requested`, `waiting_for_writes`."
        )
    )
    due: bool = Field(description="Whether the reason makes a run due; whether one started is the plan start's.")
    measurements: list[ReconciliationMeasurementApiResponse] = Field(
        description="What the reconciliation measured for this operation."
    )
    next_eligible_at: datetime | None = Field(
        description=(
            "When a run held by its cooldown or backoff may run again, or, waiting for writes, the earliest "
            "time a waiting partition may run; null otherwise."
        )
    )
    last_run_at: datetime | None = Field(description="When the operation last ran on this table; null if never.")
    consecutive_failures: int = Field(
        description="How many of the operation's latest runs on this table failed in a row."
    )
    intervention_reason: str | None = Field(
        description="Why the operation needs manual intervention; set only when reason is `needs_manual_intervention`."
    )
    last_written_at: datetime | None = Field(
        description="The latest write among the waiting partitions; set only when reason is `waiting_for_writes`."
    )
    run_id: str | None = Field(
        description="The mr- id of the maintenance run started for this operation; set only when plan_start is started."
    )


class ReconciliationDriftedPartitionApiResponse(BaseModel):
    """Describe a partition off the desired state of compaction, and since when."""

    model_config = ConfigDict(from_attributes=True)

    spec_id: int = Field(description="The id of the partition spec the partition belongs to.")
    values: list[str | int | float | bool | None] = Field(
        description="The partition's values, one per field of its spec, as Iceberg stores them; null is a null value."
    )
    since: datetime = Field(description="When a reconciliation first saw the partition drifted.")


class ReconciliationPolicyTargetApiResponse(BaseModel):
    """Describe where the policy a reconciliation used was attached."""

    model_config = ConfigDict(from_attributes=True)

    type: str = Field(description="The kind of place: `catalog`, `namespace` or `table`.")
    path: list[str] = Field(description="The place's path, catalog first.")


class TableReconciliationApiResponse(BaseModel):
    """Describe one reconciliation of a table."""

    model_config = ConfigDict(from_attributes=True)

    reconciliation_id: str = Field(description="The rc- id of the reconciliation.")
    table_uuid: str = Field(description="The Iceberg uuid of the table reconciled.")
    reconciled_at: datetime = Field(description="When the reconciliation ran.")
    wake_reasons: dict[str, int] = Field(description="What woke the table, each reason with how often it did.")
    dry_run: bool = Field(description="Whether the policy it used is a dry run.")
    outcome: str = Field(description="`planned` when the table was assessed, `skipped` when it was not.")
    skip_reason: str | None = Field(description="Why the table was skipped; set only when outcome is skipped.")
    assessments: list[ReconciliationAssessmentApiResponse] = Field(
        description="One maintenance run assessment per operation, in execution order; empty for a skip."
    )
    drifted_partitions: list[ReconciliationDriftedPartitionApiResponse] = Field(
        description="The partitions off the desired state of compaction as of this reconciliation, and since when."
    )
    plan_start: str = Field(
        description=(
            "What became of the start of the maintenance plan: `pending` while its runs are being started, then "
            "`started`, `start_failed` or `not_started` (given up before its start); `nothing_to_start` when "
            "no assessment is due, the policy is a dry run and no manual run asked for the operations, or the "
            "table was skipped."
        )
    )
    policy_id: str = Field(description="The mp- id of the maintenance policy the reconciliation used.")
    policy_name: str = Field(
        description="That policy's current name, or, when policy_deleted, the name it had when recorded."
    )
    policy_deleted: bool = Field(description="Whether the policy has been deleted since.")
    policy_version: int = Field(description="The version of the policy the reconciliation used.")
    policy_target: ReconciliationPolicyTargetApiResponse | None = Field(
        description="Where that policy was attached; null for the platform default with nothing attached."
    )
