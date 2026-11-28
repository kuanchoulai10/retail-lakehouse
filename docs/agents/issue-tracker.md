# Issue tracker: Linear

Issues and PRDs for this repo live in Linear: team `KCL10`, issue keys `KCL-<n>`, projects keyed `P-KCL-<n>`. How to write an issue (language, the six sections, labels, titles, project placement, status, relations) is in `linear-issues.md`. Follow it for every issue a skill creates.

## Access

Use the Linear MCP tools when the session has them. Before going further, load them with ToolSearch (`linear`). If no Linear tool is available, don't fall back to another tracker: write the drafts in the reply, and tell the user to connect the Linear integration or create the issues themselves.

## When a skill says "publish to the issue tracker"

- Show the user the drafts and the proposed placement (project, milestone, labels, relations) first. Create them in Linear only after the user approves, because creating an issue is visible to others and can't be undone cleanly.
- A PRD or spec becomes a parent issue. Its implementation issues become sub-issues of it, with *blocked by* relations where one has to land before another.
- New issues start in `Backlog`.
- Report back every issue key created, where each one landed, and any comments or relations added to existing issues.

## When a skill says "fetch the relevant ticket"

The user normally passes a key (`KCL-117`) or a Linear URL. Read the issue together with its comments, sub-issues and relations. Later comments override the description: decisions are recorded as dated comments and not by rewriting the description (`linear-issues.md`, "Changing an existing issue").

## When a skill says "update" or "comment on" a ticket

Never rewrite the description of an existing issue. Add a dated comment (`**補充（YYYY-MM-DD）：**` or `**範圍變更（YYYY-MM-DD）：**`) instead. Triage state moves by label (see `triage-labels.md`) and by Linear status.

## Triage state

Triage state is one Linear label per role, as mapped in `triage-labels.md`. A new issue gets `needs-triage` unless the skill that writes it already knows its role.
