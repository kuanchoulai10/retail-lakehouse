# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker (Linear, team `KCL10`). Each role is one Linear label, written in English.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, ready for an AFK agent  |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

Category roles:

| Role in mattpocock/skills | Label in our tracker |
| ------------------------- | -------------------- |
| `bug`                     | `Bug` (Linear matches label names case-insensitively, so `bug` is this label) |
| `enhancement`             | `enhancement`        |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

In Linear:

- Change roles with `addLabels` / `removeLabels` on `save_issue`, never `labels`, which replaces every label on the issue.
- Closing a `wontfix` issue means setting its status to `Canceled` (or `Duplicate` when it duplicates another issue).
- The older labels `Feature`, `Improvement` and `需要討論` are no longer applied to new issues. They stay in Linear only for the issues that already carry them.
