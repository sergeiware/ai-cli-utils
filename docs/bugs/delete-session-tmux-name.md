---
title: "Deleting a session by its tmux name left its identity"
category: bug
tags: [bug, sessions, deletion]
status: active
source: "bug-report"
template_version: "bug-1.0.0"
stub: false
---

> **Fix not merged:** the change for this bug is not on main. It is on branch `wt/agent/launch-standard`.

# Deleting a session by its tmux name left its identity

## Founding Ask Coverage

`founding_ask_ref`: N/A; this defect was reported directly to the interactive session, without a delegated brief or canonical root.

**Status:** active

**Created:** 2026-12-18

<!-- doc:region name="summary" kind="replaceable" -->

## Table of Contents

- [Summary](#summary)
- [Reproduction](#reproduction)
- [Root Cause](#root-cause)
- [Fix Log](#fix-log)
- [Appendix: Evidence](#appendix-evidence)

## Summary

Deleting a registered session by its tmux key could report success while leaving its worktree, run-state record and reserved name. Deleting an already removed worktree also left its run-state record behind.

<!-- /doc:region name="summary" -->

<!-- doc:region name="reproduction" kind="replaceable" -->

## Reproduction

Create a registered session with a worktree and an inactive process, then run `ai delete-session c-myproject-box-sample -y` using its tmux key instead of its canonical title `myproject-box-sample`. The isolated command-level regression reproduces the issue without accessing a real session. A second regression removes the test worktree first and deletes by canonical title.

<!-- /doc:region name="reproduction" -->

<!-- doc:region name="root_cause" kind="replaceable" -->

## Root Cause

Deletion resolved the run-state key but passed the unnormalized input to the worktree and name registry lookups. Those use canonical titles, so their steps skipped and the command returned success. Separately, the retirement step returned immediately when the worktree was absent, skipping run-state cleanup. A backend failure is not needed to reproduce either case.

The command now resolves a supplied tmux key through the name registry and refuses ambiguous matches. For a missing worktree, it rechecks the home under the launch locks, verifies inactive local records and heartbeats, and removes only matching unchanged records. It preserves the transcript archive and name-release checks.

<!-- /doc:region name="root_cause" -->

<!-- doc:region name="fix_log" kind="append_only" -->

## Fix Log

| Date | Commit | Notes |
|------|--------|-------|
| 2026-12-18 | Pending | Added command-level regressions for both cases, a read-only preview, and refusal if a session appears during deletion. |

<!-- /doc:region name="fix_log" -->

<!-- doc:region name="appendix_evidence" kind="immutable" -->

## Appendix: Evidence

- On the unfixed code, the tmux-key regression failed because the worktree still existed after a successful exit.
- With the tmux-key fix applied, the missing-home regression failed because the run-state row remained after a successful exit.
- The focused deletion test file passed after both fixes. Full gate and live verification are pending.

<!-- /doc:region name="appendix_evidence" -->
