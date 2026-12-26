---
title: "Remote firstmate launch refused when chief segment matches a repo alias"
category: bug
tags: [bug]
status: complete
source: "tracked bug report"
template_version: "bug-1.0.0"
stub: false
---

# Remote firstmate launch refused when chief segment matches a repo alias

## Founding Ask Coverage

Every requirement from the bug report is addressed: remote and local firstmate launches accept launcher-composed chief labels even when the configured chief segment matches a registered repo alias, typed repo aliases remain refused, and the refusal message never blames or suggests a launcher-composed prefix.

<!-- doc:region name="summary" kind="replaceable" -->
## Summary

Launching a remote firstmate session with a plain first name (for example `ai c ada -p hub -R -F`) failed during remote session allocation when the configured `[firstmate] session_name` (such as `fm`) also existed as a registered repository alias. The alias guard rejected the launcher-composed `fm-ada` name as if the user had typed a repository alias into the session name.
<!-- /doc:region name="summary" -->

<!-- doc:region name="reproduction" kind="replaceable" -->
## Reproduction

Configure `[firstmate] session_name = "fm"` and register a project whose repository alias is also `fm`, then run `ai c ada -p hub -R -F`. Before the fix, remote allocation exited with status 2 and printed `'fm-ada' contains the repo alias 'fm'. Run 'ai c -p fm' and the launcher picks a first name.`. When a user typed a real repository alias alongside `-F` (such as `ai c hub-ada -p hub -R -F`, composed as `fm-hub-ada`), the wildcard host-alias branch in `alias_part` also stripped `fm-hub-` and failed to refuse `hub`.
<!-- /doc:region name="reproduction" -->

<!-- doc:region name="root_cause" kind="replaceable" -->
## Root Cause

`session_cli.chief` prepends the configured firstmate segment onto a positional first name (turning `ada` into `fm-ada`) and passes `--firstmate` in `remote_args`. Later, `session_launch.remote._request_remote_session_allocation` and the local `session_launch.identity` checks passed that composed name to `alias_guard.refuse_alias_name` without telling the guard that the leading chief segment was composed by the launcher rather than typed by the user.
<!-- /doc:region name="root_cause" -->

<!-- doc:region name="fix_log" kind="append_only" -->
## Fix Log

Added a `firstmate` keyword flag to `alias_guard.alias_part` and `alias_guard.refuse_alias_name`, backed by `_strip_chief_segment` (reading `firstmate._session_segments()`). When `firstmate=True`, the guard strips a leading configured or retired chief segment before checking for repository aliases and before formatting the refusal message. Threaded `firstmate` from `--firstmate in naming_args` in `session_launch.remote._request_remote_session_allocation` and from `firstmate` in `session_launch.identity` and `session_launch.launch`, while keeping `firstmate=False` for explicit user-typed `--name` values.
<!-- /doc:region name="fix_log" -->

<!-- doc:region name="appendix_evidence" kind="immutable" -->
## Appendix: Evidence

Frozen regression suite in `tests/test_firstmate_alias_guard.py` reproduced the exact remote CLI refusal (`'fm-ada' contains the repo alias 'fm'`) and the `fm-hub-ada` bypass before the fix, and passed after the fix alongside `tests/test_firstmate.py` and `tests/test_module_size_ratchet.py`.
<!-- /doc:region name="appendix_evidence" -->
