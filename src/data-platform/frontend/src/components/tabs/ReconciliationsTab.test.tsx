import { TooltipProvider } from "@retail-lakehouse/design-system";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ReconciliationAssessmentApiResponse,
  TableReconciliationApiResponse,
} from "../../api/generated/model";
import { callsTo, stubCatalogApi, type StubbedCall } from "../../test/catalogApiStub";
import { DEFAULT_POLICY_ID, jsonResponse, NIGHTLY_POLICY_ID } from "../../test/fixtures";
import { ReconciliationsTab } from "./ReconciliationsTab";

// Local times, so each record lands on the same day and clock time in any time zone.
function at(day: number, hour: number, minute = 42): string {
  return new Date(2026, 10, day, hour, minute).toISOString();
}

function op(overrides: Partial<ReconciliationAssessmentApiResponse>): ReconciliationAssessmentApiResponse {
  const reason = overrides.reason ?? "at_desired_state";
  return {
    operation: "rewrite_manifests",
    reason,
    due: ["drifted", "run_cooldown_elapsed", "manually_requested"].includes(reason),
    measurements: [],
    next_eligible_at: null,
    last_run_at: null,
    consecutive_failures: 0,
    intervention_reason: null,
    last_written_at: null,
    run_id: null,
    ...overrides,
  };
}

const QUIET_OPERATIONS = [
  op({
    operation: "rewrite_data_files",
    measurements: [{ key: "reducible_files", observed: 2, unit: "count", threshold: 5, comparison: ">=", met: false }],
  }),
  op({
    operation: "rewrite_manifests",
    measurements: [{ key: "small_manifests", observed: 12, unit: "count", threshold: 20, comparison: ">=", met: false }],
  }),
  op({
    operation: "expire_snapshots",
    measurements: [{ key: "expirable_snapshots", observed: 0, unit: "count", threshold: 1, comparison: ">=", met: false }],
  }),
  op({ operation: "remove_orphan_files", reason: "not_in_policy" }),
];

function quiet(id: string, reconciledAt: string): TableReconciliationApiResponse {
  return {
    reconciliation_id: id,
    table_uuid: "uuid-orders",
    reconciled_at: reconciledAt,
    wake_reasons: { schedule: 1 },
    dry_run: false,
    outcome: "planned",
    skip_reason: null,
    assessments: QUIET_OPERATIONS,
    drifted_partitions: [],
    plan_start: "nothing_to_start",
    policy_id: DEFAULT_POLICY_ID,
    policy_name: "default",
    policy_deleted: false,
    policy_version: 1,
    policy_target: null,
  };
}

const RUN_ID = "mr-01kaa4zc9qf3v8d2m6xk0w7b1n";

const STARTED: TableReconciliationApiResponse = {
  ...quiet("rec-started", at(10, 10)),
  wake_reasons: { catalog_commit: 3, schedule: 1 },
  plan_start: "started",
  assessments: [
    op({
      operation: "remove_orphan_files",
      reason: "in_run_cooldown",
      last_run_at: new Date(2026, 10, 7, 3, 0).toISOString(),
      next_eligible_at: new Date(2026, 10, 14, 3, 0).toISOString(),
    }),
    op({
      operation: "expire_snapshots",
      measurements: [{ key: "expirable_snapshots", observed: 0, unit: "count", threshold: 1, comparison: ">=", met: false }],
    }),
    op({
      operation: "rewrite_data_files",
      reason: "drifted",
      run_id: RUN_ID,
      measurements: [
        { key: "reducible_files", observed: 1240, unit: "count", threshold: 5, comparison: ">=", met: true },
        { key: "target_file_size", observed: 134217728, unit: "bytes", threshold: null, comparison: null, met: null },
        { key: "qualifying_partitions", observed: 3, unit: "count", threshold: null, comparison: null, met: null },
      ],
    }),
    op({ operation: "rewrite_manifests", reason: "not_in_policy" }),
  ],
};

const DRY_RUN: TableReconciliationApiResponse = {
  ...quiet("rec-dry", at(10, 2)),
  dry_run: true,
  assessments: [
    op({
      operation: "rewrite_data_files",
      reason: "drifted",
      measurements: [{ key: "reducible_files", observed: 620, unit: "count", threshold: 5, comparison: ">=", met: true }],
    }),
    ...QUIET_OPERATIONS.slice(1),
  ],
};

function LocationProbe() {
  const location = useLocation();
  return <output aria-label="search">{location.search}</output>;
}

let client: QueryClient;

function renderTab(search = "") {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/tables/orders/reconciliations${search}`]}>
        <TooltipProvider>
          <Routes>
            <Route path="/tables/:table/:tab" element={<ReconciliationsTab tableUuid="uuid-orders" />} />
          </Routes>
        </TooltipProvider>
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const urlSearch = () => screen.getByRole("status", { name: "search" }).textContent;

// The window at 768px and wider matches; the jsdom setup's stub matches no query (a phone).
function stubWindowWidth({ wide }: { wide: boolean }) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: wide && query === "(min-width: 48rem)",
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

const REFRESH_FAILED = "Could not refresh. Showing what was last read.";
const LIST_PATH = "/v1/tables/uuid-orders/reconciliations*";
const reconciliationPath = (id: string) => `/v1/table-reconciliations/${id}`;

function stubList(items: TableReconciliationApiResponse[], byId: Record<string, () => Response> = {}): StubbedCall[] {
  return stubCatalogApi({
    [`GET ${LIST_PATH}`]: () => jsonResponse(items),
    ...Object.fromEntries(Object.entries(byId).map(([id, handler]) => [`GET ${reconciliationPath(id)}`, handler])),
  });
}

function hours(day: number, from: number, to: number): TableReconciliationApiResponse[] {
  const out: TableReconciliationApiResponse[] = [];
  for (let hour = to; hour >= from; hour -= 1) out.push(quiet(`rec-${day}-${hour}`, at(day, hour)));
  return out;
}

async function openDrawer(user: ReturnType<typeof userEvent.setup>, name: RegExp): Promise<HTMLElement> {
  await user.click(await screen.findByRole("button", { name }));
  return screen.findByRole("dialog");
}

describe("ReconciliationsTab", () => {
  beforeEach(() => {
    stubWindowWidth({ wide: true });
    stubList([STARTED, ...hours(10, 3, 9), quiet("rec-9", at(9, 23))]);
  });

  it("groups records by day under h2 headings", async () => {
    renderTab();
    await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "Reconciliations on Nov 10, 2026",
      "Reconciliations on Nov 9, 2026",
    ]);
  });

  it("folds seven quiet records into one line", async () => {
    const user = userEvent.setup();
    renderTab();
    const fold = await screen.findByRole("button", { name: "7 reconciliations found nothing to do, 03:42–09:42" });
    expect(fold).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: /Schedule at 05:42/ })).not.toBeInTheDocument();

    await user.click(fold);

    expect(fold).toHaveAttribute("aria-expanded", "true");
    const dialog = await openDrawer(user, /Schedule at 05:42/);
    expect(within(dialog).getByRole("heading", { name: "Nothing to do" })).toBeInTheDocument();
  });

  it("a started record breaks the fold", async () => {
    stubList([...hours(10, 7, 9), { ...STARTED, reconciled_at: at(10, 6, 50) }, ...hours(10, 1, 6)]);
    renderTab();
    const day = await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    const lines = within(day).getAllByRole("listitem").map((li) => li.textContent ?? "");
    expect(lines).toHaveLength(3);
    expect(lines[0]).toContain("3 reconciliations found nothing to do, 07:42–09:42");
    expect(lines[1]).toContain("Started Rewrite data files");
    expect(lines[2]).toContain("6 reconciliations found nothing to do, 01:42–06:42");
  });

  it("consecutive skips fold into one line", async () => {
    const skip = (id: string, hour: number): TableReconciliationApiResponse => ({
      ...quiet(id, at(10, hour)),
      outcome: "skipped",
      skip_reason: "not_found",
      assessments: [],
    });
    stubList([...hours(10, 6, 7), skip("s5", 5), skip("s4", 4), skip("s3", 3), ...hours(10, 1, 2)]);
    renderTab();
    const day = await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    const lines = within(day).getAllByRole("listitem").map((li) => li.textContent ?? "");
    expect(lines).toEqual([
      "2 reconciliations found nothing to do, 06:42–07:42",
      "3 reconciliations skipped: table not found, 03:42–05:42",
      "2 reconciliations found nothing to do, 01:42–02:42",
    ]);
  });

  it("shows a lone quiet record as its own line", async () => {
    stubList([STARTED, quiet("rec-lone", at(10, 9))]);
    renderTab();
    expect(await screen.findByRole("button", { name: /^Nothing to do/ })).toBeInTheDocument();
    expect(screen.queryByText(/reconciliations found nothing to do/)).not.toBeInTheDocument();
  });

  it("dry run record shows Would start and a Dry run badge", async () => {
    stubList([DRY_RUN]);
    renderTab();
    const row = await screen.findByRole("button", { name: /Would start Rewrite data files/ });
    expect(within(row).getByText("Dry run")).toBeInTheDocument();
  });

  it("a manual run read from its assessments under a dry run says a manual run still runs, with no Dry run badge", async () => {
    const MANUAL_DRY_RUN: TableReconciliationApiResponse = {
      ...quiet("rec-manual-dry", at(10, 4)),
      dry_run: true,
      wake_reasons: { catalog_commit: 2, schedule: 1 },
      plan_start: "started",
      assessments: [
        op({ operation: "remove_orphan_files", reason: "manually_requested", run_id: RUN_ID }),
        op({ operation: "rewrite_manifests", reason: "not_requested" }),
      ],
    };
    stubList([MANUAL_DRY_RUN]);
    const user = userEvent.setup();
    renderTab();
    const row = await screen.findByRole("button", { name: /Started Remove orphan files \(manual run, dry run is on\)/ });
    expect(within(row).queryByText("Dry run")).not.toBeInTheDocument();
    const dialog = await openDrawer(user, /Started Remove orphan files/);
    expect(within(dialog).getByText(/dry run is on; a manual run still runs/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/nothing was started/)).not.toBeInTheDocument();
  });

  it("names the main wake reason and the time on each line", async () => {
    renderTab();
    expect(await screen.findByRole("button", { name: /Started Rewrite data files.*Catalog commit × 3 at 10:42/ })).toBeInTheDocument();
  });

  it("drawer shows wake reasons with counts", async () => {
    const user = userEvent.setup();
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    expect(within(dialog).getByRole("heading", { name: "Started Rewrite data files" })).toBeInTheDocument();
    expect(within(dialog).getByText(/Catalog commit × 3, Schedule/)).toBeInTheDocument();
  });

  it("drawer lists assessments in reason order, each with its reason", async () => {
    const user = userEvent.setup();
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    expect(within(dialog).getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual([
      "Rewrite data files",
      "Expire snapshots",
      "Remove orphan files",
      "Rewrite manifests",
    ]);
    const compaction = within(dialog).getByRole("region", { name: "Rewrite data files" });
    expect(within(compaction).getByText("Drifted")).toBeInTheDocument();
    expect(within(compaction).getByText("Run started.")).toBeInTheDocument();
    const orphan = within(dialog).getByRole("region", { name: "Remove orphan files" });
    expect(within(orphan).getByText("In run cooldown")).toBeInTheDocument();
    expect(within(orphan).getByText("In run cooldown: last run Nov 7, 03:00, next eligible Nov 14, 03:00.")).toBeInTheDocument();
    expect(within(orphan).queryByText(/^Run /)).not.toBeInTheDocument();
  });

  it("reason sentence cites only deciding measurements", async () => {
    const user = userEvent.setup();
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    const compaction = within(dialog).getByRole("region", { name: "Rewrite data files" });
    expect(
      within(compaction).getByText("Drifted from the desired state: reducible files 1,240 across 3 partitions (needs ≥ 5 per partition)."),
    ).toBeInTheDocument();
    expect(within(compaction).queryByText(/target file size/i)).not.toBeInTheDocument();
  });

  it("All measurements lists context measurements without a met mark", async () => {
    const user = userEvent.setup();
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    const compaction = within(dialog).getByRole("region", { name: "Rewrite data files" });
    const toggle = within(compaction).getByRole("button", { name: "All measurements" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await user.click(toggle);

    const list = within(compaction).getByRole("list", { name: "All measurements of Rewrite data files" });
    const [reducible, target, partitions] = within(list).getAllByRole("listitem") as [HTMLElement, HTMLElement, HTMLElement];
    expect(reducible).toHaveTextContent(/Reducible files.*1,240.*≥ 5/);
    expect(reducible).toHaveTextContent(/^Met:/);
    expect(reducible).not.toHaveTextContent(/Not met/);
    expect(target).toHaveTextContent(/Target file size.*128\.0 MB/);
    expect(target).not.toHaveTextContent(/met:/i);
    expect(partitions).not.toHaveTextContent(/met:/i);
  });

  it("run link points at the maintenance tab and shows the whole run id", async () => {
    const user = userEvent.setup();
    renderTab();
    const row = (await screen.findByRole("button", { name: /Started Rewrite data files/ })).closest("li") as HTMLElement;
    const lineLink = within(row).getByRole("link", { name: `Open maintenance run ${RUN_ID}` });
    expect(lineLink).toHaveAttribute("href", `/tables/orders/maintenance?run=${RUN_ID}`);
    expect(lineLink).toHaveTextContent(new RegExp(`^Run ${RUN_ID}$`));
    expect(within(lineLink).getByText(RUN_ID)).toHaveClass("font-mono");
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    const drawerLink = within(dialog).getByRole("link", { name: `Open maintenance run ${RUN_ID}` });
    expect(drawerLink).toHaveAttribute("href", `/tables/orders/maintenance?run=${RUN_ID}`);
    expect(drawerLink).toHaveTextContent(new RegExp(`^Open maintenance run ${RUN_ID}$`));
  });

  it("links each operation that started a run to its own run, and leaves the line without a run link", async () => {
    const EXPIRE_RUN_ID = "mr-01kaa4zc9qf3v8d2m6xk0w7b1p";
    const TWO_RUNS: TableReconciliationApiResponse = {
      ...STARTED,
      reconciliation_id: "rec-two-runs",
      assessments: [
        ...STARTED.assessments.filter((o) => o.operation !== "expire_snapshots"),
        op({ operation: "expire_snapshots", reason: "drifted", run_id: EXPIRE_RUN_ID }),
      ],
    };
    stubList([TWO_RUNS]);
    const user = userEvent.setup();
    renderTab();
    const row = (await screen.findByRole("button", { name: /^Started Rewrite data files, Expire snapshots/ })).closest(
      "li",
    ) as HTMLElement;
    expect(within(row).queryByRole("link", { name: /^Open maintenance run/ })).not.toBeInTheDocument();
    const dialog = await openDrawer(user, /^Started Rewrite data files, Expire snapshots/);
    const links = within(dialog).getAllByRole("link", { name: /^Open maintenance run/ });
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      `/tables/orders/maintenance?run=${RUN_ID}`,
      `/tables/orders/maintenance?run=${EXPIRE_RUN_ID}`,
    ]);
    const compaction = within(dialog).getByRole("region", { name: "Rewrite data files" });
    expect(within(compaction).getByRole("link", { name: `Open maintenance run ${RUN_ID}` })).toBeInTheDocument();
    const expiry = within(dialog).getByRole("region", { name: "Expire snapshots" });
    expect(within(expiry).getByRole("link", { name: `Open maintenance run ${EXPIRE_RUN_ID}` })).toBeInTheDocument();
  });

  it("a pending record reads as starting, links no run and breaks the fold", async () => {
    const user = userEvent.setup();
    const pending: TableReconciliationApiResponse = {
      ...STARTED,
      reconciliation_id: "rec-pending",
      reconciled_at: at(10, 6, 50),
      plan_start: "pending",
      assessments: STARTED.assessments.map((a) => ({ ...a, run_id: null })),
    };
    stubList([...hours(10, 7, 9), pending, ...hours(10, 1, 6)]);
    renderTab();
    const day = await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    const lines = within(day).getAllByRole("listitem").map((li) => li.textContent ?? "");
    expect(lines).toHaveLength(3);
    expect(lines[1]).toContain("Starting Rewrite data files");
    expect(lines.join(" ")).not.toMatch(/Would start/);
    const row = screen.getByRole("button", { name: /^Starting Rewrite data files/ }).closest("li") as HTMLElement;
    expect(within(row).queryByRole("link")).not.toBeInTheDocument();
    expect(row.querySelector("[data-marker]")).toHaveAttribute("data-marker", "filled");
    const dialog = await openDrawer(user, /^Starting Rewrite data files/);
    const compaction = within(dialog).getByRole("region", { name: "Rewrite data files" });
    expect(within(compaction).getByText("Run starting.")).toBeInTheDocument();
    expect(within(dialog).queryByRole("link", { name: /^Open maintenance run/ })).not.toBeInTheDocument();
  });

  it.each([
    ["start_failed", "Could not start Rewrite data files", "The run could not be started."],
    ["not_started", "Did not start Rewrite data files", "Not started: the plan was given up before its start."],
  ])("a record whose plan start is %s keeps a line of its own and says so", async (planStart, title, start) => {
    const user = userEvent.setup();
    const record: TableReconciliationApiResponse = {
      ...STARTED,
      reconciliation_id: `rec-${planStart}`,
      reconciled_at: at(10, 6, 50),
      plan_start: planStart,
      assessments: STARTED.assessments.map((a) => ({ ...a, run_id: null })),
    };
    stubList([...hours(10, 7, 9), record, ...hours(10, 1, 6)]);
    renderTab();
    const day = await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    expect(within(day).getAllByRole("listitem")).toHaveLength(3);
    const row = screen.getByRole("button", { name: new RegExp(`^${title}`) }).closest("li") as HTMLElement;
    expect(row.querySelector("[data-marker]")).toHaveAttribute("data-marker", "outlined");
    const dialog = await openDrawer(user, new RegExp(`^${title}`));
    expect(within(within(dialog).getByRole("region", { name: "Rewrite data files" })).getByText(start)).toBeInTheDocument();
  });

  it("draws an open timeline: a filled marker for what started, outlined for others, dashed for a fold", async () => {
    stubList([STARTED, quiet("rec-lone", at(10, 9)), { ...DRY_RUN, reconciled_at: at(10, 8) }, ...hours(10, 1, 3)]);
    renderTab();
    const day = await screen.findByRole("region", { name: "Reconciliations on Nov 10, 2026" });
    expect(within(day).getByRole("heading", { level: 2 })).toHaveTextContent(/Nov 10, 2026$/);
    const markers = Array.from(day.querySelectorAll("[data-marker]")).map((m) => m.getAttribute("data-marker"));
    expect(markers).toEqual(["filled", "outlined", "filled", "dashed"]);
  });

  it("All measurements says any marked line starts it when there are two or more, and stays quiet for one", async () => {
    const user = userEvent.setup();
    const deciding = (met: boolean) => [
      { key: "small_manifests", observed: 12, unit: "count", threshold: 20, comparison: ">=", met },
      { key: "manifests_per_snapshot", observed: 61, unit: "count", threshold: 100, comparison: ">", met: false },
    ];
    const record: TableReconciliationApiResponse = {
      ...STARTED,
      assessments: [
        ...STARTED.assessments.filter((o) => o.operation !== "rewrite_manifests" && o.operation !== "expire_snapshots"),
        op({ operation: "rewrite_manifests", measurements: deciding(false) }),
        op({ operation: "expire_snapshots", reason: "in_run_cooldown", measurements: deciding(true) }),
      ],
    };
    stubList([record]);
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    const open = async (name: string) => {
      const block = within(dialog).getByRole("region", { name });
      await user.click(within(block).getByRole("button", { name: "All measurements" }));
      return block;
    };
    expect(within(await open("Rewrite manifests")).getByText("Starts when any marked line holds")).toBeInTheDocument();
    expect(within(await open("Expire snapshots")).getByText("Starts when any marked line holds")).toBeInTheDocument();
    expect(within(await open("Rewrite data files")).queryByText(/^Starts when/)).not.toBeInTheDocument();
  });

  it("shows No reconciliations yet. when empty", async () => {
    stubList([]);
    renderTab();
    expect(await screen.findByText("No reconciliations yet.")).toBeInTheDocument();
  });

  it("each line names the policy and version it used, linking to that version from its details", async () => {
    const user = userEvent.setup();
    stubList([
      {
        ...STARTED,
        policy_id: NIGHTLY_POLICY_ID,
        policy_name: "nightly",
        policy_version: 4,
        policy_target: { type: "namespace", path: ["iceberg", "retail"] },
      },
    ]);
    renderTab();
    const row = await screen.findByRole("button", { name: /Started Rewrite data files/ });
    expect(row).toHaveTextContent("nightly v4");
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    expect(within(dialog).getByRole("link", { name: "nightly v4" })).toHaveAttribute("href", "/policies/nightly/versions/4");
    expect(within(dialog).getByText(/inherited from namespace iceberg\.retail/)).toBeInTheDocument();
  });

  it("names a policy deleted since by the name it had, without a link", async () => {
    const user = userEvent.setup();
    stubList([
      { ...STARTED, policy_id: NIGHTLY_POLICY_ID, policy_name: "nightly", policy_deleted: true, policy_version: 4 },
    ]);
    renderTab();
    const dialog = await openDrawer(user, /Started Rewrite data files/);
    expect(within(dialog).getByText("nightly v4 (deleted)")).toBeInTheDocument();
    expect(within(dialog).queryByRole("link", { name: /v4/ })).not.toBeInTheDocument();
  });

  it("says so when the list cannot be loaded", async () => {
    stubCatalogApi({ "GET /v1/tables/uuid-orders/reconciliations*": () => jsonResponse({ detail: "database down" }, 500) });
    renderTab();
    expect(await screen.findByText("Could not load reconciliations: database down")).toBeInTheDocument();
  });

  it("keeps the timeline and the open record when a refresh fails, and drops the note once one succeeds", async () => {
    let reads = 0;
    stubCatalogApi({
      [`GET ${LIST_PATH}`]: () =>
        reads++ === 1 ? jsonResponse({ detail: "database down" }, 500) : jsonResponse([STARTED, quiet("rec-lone", at(10, 9))]),
    });
    renderTab("?reconciliation=rec-started");
    await screen.findByRole("dialog", { name: "Started Rewrite data files" });

    await act(() => client.invalidateQueries());

    expect(await screen.findByText(REFRESH_FAILED)).toBeInTheDocument();
    expect(screen.queryByText(/^Could not load reconciliations/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Started Rewrite data files/ })).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Started Rewrite data files" })).toBeInTheDocument();

    await act(() => client.invalidateQueries());

    await waitFor(() => expect(screen.queryByText(REFRESH_FAILED)).not.toBeInTheDocument());
    expect(screen.getByRole("dialog", { name: "Started Rewrite data files" })).toBeInTheDocument();
  });

  it("Show older requests before the oldest record", async () => {
    const user = userEvent.setup();
    const page = Array.from({ length: 50 }, (_, i) => quiet(`rec-p${i}`, new Date(2026, 10, 10, 23, 59 - i).toISOString()));
    const oldest = page.at(-1)!.reconciled_at;
    const older = [{ ...STARTED, reconciled_at: at(9, 8) }];
    const calls = stubCatalogApi({
      "GET /v1/tables/uuid-orders/reconciliations*": () => jsonResponse(calls.length === 1 ? page : older),
    });
    renderTab();

    await user.click(await screen.findByRole("button", { name: "Show older" }));

    await screen.findByRole("button", { name: /Started Rewrite data files/ });
    const params = () => calls.map((call) => new URL(call.path, "http://x").searchParams);
    await waitFor(() => expect(params()).toHaveLength(2));
    expect(params()[0]?.get("before")).toBeNull();
    expect(params()[0]?.get("limit")).toBe("50");
    expect(params()[1]?.get("before")).toBe(oldest);
    expect(screen.queryByRole("button", { name: "Show older" })).not.toBeInTheDocument();
  });

  describe("the open record in the url", () => {
    const OLD_ID = "rc-old";
    const OLD = { ...quiet(OLD_ID, at(1, 8)), plan_start: "started", assessments: STARTED.assessments };

    it("pressing a line sets ?reconciliation= and keeps the other parameters", async () => {
      const user = userEvent.setup();
      renderTab("?since=x");
      await user.click(await screen.findByRole("button", { name: /Started Rewrite data files/ }));
      expect(urlSearch()).toBe("?since=x&reconciliation=rec-started");
      expect(await screen.findByRole("dialog", { name: "Started Rewrite data files" })).toBeInTheDocument();
    });

    it("opens the record a link names, from the loaded list, without reading it by id", async () => {
      const calls = stubList([STARTED, quiet("rec-lone", at(10, 9))]);
      renderTab("?reconciliation=rec-started");
      expect(await screen.findByRole("dialog", { name: "Started Rewrite data files" })).toBeInTheDocument();
      expect(calls.filter((call) => call.path.startsWith("/v1/table-reconciliations/"))).toHaveLength(0);
    });

    it("reads a record outside the loaded pages by its id", async () => {
      const calls = stubList([STARTED], { [OLD_ID]: () => jsonResponse(OLD) });
      renderTab(`?reconciliation=${OLD_ID}`);
      const panel = await screen.findByRole("dialog", { name: "Started Rewrite data files" });
      expect(within(panel).getByText(/Woken by Schedule/)).toBeInTheDocument();
      expect(callsTo(calls, "GET", reconciliationPath(OLD_ID))).toHaveLength(1);
    });

    it("shows a loading state in the panel while it is read", async () => {
      stubCatalogApi({
        [`GET ${LIST_PATH}`]: () => jsonResponse([STARTED]),
        [`GET ${reconciliationPath("rc-slow")}`]: () => new Promise<Response>(() => {}),
      });
      renderTab("?reconciliation=rc-slow");
      const panel = await screen.findByRole("dialog");
      expect(within(panel).getByText("Loading reconciliation…")).toBeInTheDocument();
    });

    it.each([
      ["a record that no longer exists (404)", "rc-gone", 404],
      ["a malformed id (422)", "not-an-id", 422],
    ])("says %s is no longer available, inside the panel", async (_what, id, status) => {
      stubList([STARTED], { [id]: () => jsonResponse({ detail: "no such reconciliation" }, status) });
      renderTab(`?reconciliation=${id}`);
      const panel = await screen.findByRole("dialog");
      expect(await within(panel).findByText("This reconciliation is no longer available")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Started Rewrite data files/ })).toBeInTheDocument();
      expect(screen.queryByText(/^Could not/)).not.toBeInTheDocument();
    });

    it("says a record of another table belongs to another table", async () => {
      stubList([STARTED], { "rc-other": () => jsonResponse({ ...OLD, reconciliation_id: "rc-other", table_uuid: "uuid-customers" }) });
      renderTab("?reconciliation=rc-other");
      const panel = await screen.findByRole("dialog");
      expect(await within(panel).findByText("This reconciliation belongs to another table")).toBeInTheDocument();
      expect(within(panel).queryByText(/Woken by/)).not.toBeInTheDocument();
    });

    it("says a link is no longer available when the table has no reconciliation at all", async () => {
      stubList([], { "rc-gone": () => jsonResponse({ detail: "gone" }, 404) });
      renderTab("?reconciliation=rc-gone");
      expect(await screen.findByText("No reconciliations yet.")).toBeInTheDocument();
      const panel = await screen.findByRole("dialog");
      expect(await within(panel).findByText("This reconciliation is no longer available")).toBeInTheDocument();
    });

    it("shows another record in the same panel when its line is pressed, and moves focus to the heading", async () => {
      const user = userEvent.setup();
      stubList([STARTED, DRY_RUN]);
      renderTab();
      await user.click(await screen.findByRole("button", { name: /Started Rewrite data files/ }));
      expect(await screen.findByRole("dialog", { name: "Started Rewrite data files" })).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /Would start Rewrite data files/ }));

      expect(screen.getAllByRole("dialog")).toHaveLength(1);
      expect(screen.getByRole("dialog")).toHaveAccessibleName("Would start Rewrite data files");
      expect(urlSearch()).toBe("?reconciliation=rec-dry");
      await waitFor(() => expect(screen.getByRole("heading", { name: "Would start Rewrite data files" })).toHaveFocus());
    });

    it("closes on Escape, drops the record from the url and returns focus to its line", async () => {
      const user = userEvent.setup();
      renderTab("?since=x");
      const line = await screen.findByRole("button", { name: /Started Rewrite data files/ });
      await user.click(line);
      await screen.findByRole("dialog");

      await user.keyboard("{Escape}");

      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(urlSearch()).toBe("?since=x");
      await waitFor(() => expect(line).toHaveFocus());
    });

    it("opens a line from the keyboard and moves focus to the panel's heading", async () => {
      const user = userEvent.setup();
      renderTab();
      const line = await screen.findByRole("button", { name: /Started Rewrite data files/ });
      line.focus();
      await user.keyboard("{Enter}");
      await waitFor(() => expect(screen.getByRole("heading", { name: "Started Rewrite data files" })).toHaveFocus());
    });
  });
});
