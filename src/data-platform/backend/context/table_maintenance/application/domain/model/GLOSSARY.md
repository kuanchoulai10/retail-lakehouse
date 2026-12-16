# Table Maintenance

Keeps Iceberg tables healthy without a person watching them: it decides which tables are managed, and schedules and runs the maintenance each one needs.

## Language

### Tables

**Managed table**:
A table that discovery has decided to maintain.
_Avoid_: Enrolled table, adopted table

**Unmanaged table**:
A table that discovery has decided not to maintain.
_Avoid_: Stopped table, excluded table

**Undecided table**:
A table that has a policy but that discovery has not yet seen, so it is neither **Managed** nor **Unmanaged**.

**Dropped table**:
A table that is gone from the catalog. It never comes back: a table recreated under the same name is a new table.

### Discovery

**Discovery**:
Deciding, by **Discovery policy**, whether each table is a **Managed table** or an **Unmanaged table**.
_Avoid_: Enrollment, onboarding

**Discovery policy**:
An ordered list of **Discovery rules**. The last rule that matches a table decides; when none matches, the table is unmanaged.
_Avoid_: Discovery rules (for the policy), discovery settings

**Discovery rule**:
An include or an exclude, with a pattern that a table's name must match.
_Avoid_: Filter

**Scan**:
One pass of **Discovery** over a catalog (a **Catalog scan**), over a namespace and the namespaces under it (a **Namespace scan**), or over one table that a catalog event names (a **Table scan**). A catalog event only says where to look; the **Scan** reads the catalog and decides from what it finds. A **Scan** that misses a table it knew asks for a **Catalog scan**, which alone can tell that the table is a **Dropped table** rather than one moved to another namespace.
_Avoid_: Sync, crawl, hint

**Management decision**:
A table's standing decision to be managed or not, with what decided it: the **Discovery policy**, its version and the **Discovery rule** that matched, or that no rule matched. A table with no **Discovery policy** above it has no deciding policy and is unmanaged.
_Avoid_: Decided by, discovered by

**Orphaned catalog object**:
A catalog or namespace that still holds a policy but no longer exists in the catalog. It is kept, because one recreated under the same name is the same **Catalog object**, and it is shown so that its policies can be detached.
_Avoid_: Orphaned (on its own), missing, stale

### Maintenance

**Operation**:
One of the four kinds of maintenance done to a table: **Compaction**, manifest rewriting, snapshot expiry and orphan file removal.
_Avoid_: Job, task, action

**Compaction**:
The **Operation** that rewrites a table's data files into fewer, larger ones.
_Avoid_: Rewrite (on its own), optimize

**Maintenance run**:
One **Operation** done to one table, from the decision to start it until it ends. It is made of one or more **Attempts**.
_Avoid_: Job, execution

**Attempt**:
One try at a **Maintenance run**. A failed attempt may be followed by another, possibly with more compute.
_Avoid_: Retry (for the first try), job

**Reconciliation**:
One pass over one table that compares it with the **Desired state** of its **Applied policy**, makes one **Maintenance run assessment** per **Operation**, and starts the **Maintenance runs** of its **Maintenance plan**.
_Avoid_: Plan (for the reconciliation itself), check

**Maintenance run assessment**:
The judgement a **Reconciliation** makes for one **Operation**: whether a **Maintenance run** of it is due, and its **Assessment reason**. Whether a run then starts is not part of it.
_Avoid_: Operation outcome, verdict, result

**Assessment reason**:
Why a **Maintenance run assessment** finds a run due or not. Due: `drifted` (the table is off its **Desired state**), `run_cooldown_elapsed` (an **Operation** with nothing to measure, whose **Cooldown** has passed) and `manually_requested`. Not due: `at_desired_state`, `in_run_cooldown` (the **Cooldown** after the last run has not passed), `in_failure_backoff` (the **Backoff** after failed runs has not passed), `needs_manual_intervention`, `not_in_policy`, `not_requested` (a manual run asked for other operations) and `waiting_for_writes` (a partition to compact is still being written).
_Avoid_: Verdict, not needed, cooling down, off

**Maintenance plan**:
The **Operations** a **Reconciliation** decides to start, in the order they run: those its **Maintenance run assessments** find due. A **Dry run** leaves it empty, except for the operations a manual run asked for, which it still plans.
_Avoid_: Plan (on its own)

**Plan start**:
What became of the start of a **Reconciliation**'s **Maintenance plan**: `pending` while its **Maintenance runs** are being started, then `started` (each due **Operation** names its run), `start_failed` (the runs could not be created or started) or `not_started` (the plan was given up before its start, because the table's reconciliation was stopping); `nothing_to_start` when the plan is empty: no **Maintenance run assessment** is due, the pass is a **Dry run** that no manual run asked for, or it is a **Skipped reconciliation**.
_Avoid_: Result, started (as an **Assessment reason**), would start

**Wake reason**:
Why a **Reconciliation** ran: its schedule, a **Catalog commit**, a manual run, a request to reconcile now, the table becoming managed, a policy change, or the previous run finishing. One **Reconciliation** may have several.

**Trigger**:
What a **Maintenance run** was started for: its schedule, a **Catalog commit**, or a person asking for it.
_Avoid_: Wake reason (for a run)

**Catalog commit**:
A write to a table that the catalog reports, which can wake a **Reconciliation** once writes have been quiet for a while.
_Avoid_: Event

**Skipped run**:
A **Maintenance run** that was created but never started.
_Avoid_: Skipped (on its own)

**Skipped reconciliation**:
A **Reconciliation** that did not assess the table, because the table is not managed or is gone.
_Avoid_: Skipped (on its own)

**Compute size**:
How much compute an **Attempt** runs with: small, medium or large.
_Avoid_: Size (on its own)

**Desired state**:
What a maintenance policy says one **Operation** should keep a table at, such as how many small files may remain or how many snapshots are kept.
_Avoid_: Target, goal, threshold

**Drifted partition**:
A partition of a table that is no longer at the **Desired state** of **Compaction**.
_Avoid_: Over-target partition

**Cooldown**:
The least time between two **Maintenance runs** of the same **Operation** on the same table.
_Avoid_: Interval

**Backoff**:
The lengthening of a **Cooldown** after consecutive failed **Maintenance runs** of an **Operation**, up to a cap.
_Avoid_: Retry delay

**Retry delay**:
The wait between a failed **Attempt** and the next **Attempt** of the same **Maintenance run**.
_Avoid_: Backoff

**Needs manual intervention**:
The state of an **Operation** on a table that maintenance cannot fix by itself, so it waits for a person. It ends with the next success, when a person asks for a **Maintenance run** of it, or when the **Applied policy** changes in any way.
_Avoid_: Needs attention, attention mark, stuck

### Policies

**Catalog object**:
Something a catalog holds, or the catalog itself. Each has a type: catalog, namespace, table, view, and later others such as functions. Only a catalog, a namespace or a table can hold a policy.
_Avoid_: Place, target, holder, data asset

**Level**:
One name in a namespace's path. A namespace nested two deep has two levels.
_Avoid_: Part, segment

**Applied policy**:
The **Policy version** of the maintenance policy that governs a table: the first one found on the table, then its namespaces from the deepest up, then its catalog, else the **Default maintenance policy**.
_Avoid_: Applicable policy, effective policy

**Policy version**:
One saved state of a policy. Every change to a policy makes a new version and keeps the old ones; a **Catalog object** that holds a policy always means its latest version.

**Default maintenance policy**:
The maintenance policy that applies to a table when no **Catalog object** above it holds one. It cannot be deleted. There is no default **Discovery policy**.
_Avoid_: Platform default, fallback policy

**Operation options**:
How a maintenance policy says one **Operation** is done, as opposed to its **Desired state**, which says what the table is kept at.
_Avoid_: Procedure arguments, settings

**Dry run**:
A maintenance policy setting under which a **Reconciliation** still makes its **Maintenance run assessments** but starts no **Maintenance run**, unless a manual run asked for it.

### Priority

**Table priority**:
How urgent a table's maintenance is, from P0, the most urgent, to P3, the default. When compute is short, more urgent tables go first.
_Avoid_: Priority (on its own)

**Run priority**:
The urgency of one **Maintenance run**. It is the **Table priority**, unless a person asking for a run names one: a run started for that request takes it, more or less urgent than the table's, while runs already started or waiting are only ever made more urgent by it.
_Avoid_: Priority (on its own)
