---
title: "Trapped SIGWINCH wedges GNU bash 5.x wait builtin after SIGINT and relaunches agent"
category: bug
tags: [bug]
status: complete
source: "tracked bug report"
template_version: "bug-1.0.0"
stub: false
---

# Trapped SIGWINCH wedges GNU bash 5.x wait builtin after SIGINT and relaunches agent

## Founding Ask Coverage

Confirmed that the `['START', 'START'] == ['START']` failure in `test_given_real_tmux_child_when_terminal_and_direct_signals_arrive_then_delivery_follows_topology[bash]` is a real production double-start bug in the generated bash supervisor (not a test timeout or race), isolated the root cause, added a deterministic regression test (RED before, GREEN after), and fixed the cause without weakening any timeout.

<!-- doc:region name="summary" kind="replaceable" -->
## Summary

Under GNU bash 5.x, if `SIGINT` and `SIGWINCH` both reach the session supervisor while a foreground command runs (such as `rm -f "$_supervisor_child_ready_path"` right before `_supervisor_wait_for_child`), bash runs the `INT` trap and leaves `SIGWINCH` pending in its internal wait-signal state. When `_supervisor_wait_for_child` then ignores both signals (`trap '' INT WINCH`), every subsequent `wait` builtin call immediately returns `156` (`128 + SIGWINCH`) instead of waiting for or reaping the child's exit status. A terminal Ctrl+C (`130`) is therefore misread as `156`, causing the supervisor to launch a second agent whose promotion then fails for the full 30-second promotion budget because `_supervisor_run_promotion_step`'s `wait` also returns `156`.
<!-- /doc:region name="summary" -->

<!-- doc:region name="reproduction" kind="replaceable" -->
## Reproduction

Send `SIGINT`, `SIGINT`, and `SIGWINCH` to the bash 5.x supervisor while a foreground command runs right before `_supervisor_wait_for_child`, then send a terminal Ctrl+C (`C-c`) to the foreground agent. Before the fix, `test_given_pending_int_and_winch_before_child_wait_when_ctrl_c_stops_agent_then_session_ends_without_relaunch[bash]` failed deterministically with `AssertionError: assert ['START', 'START'] == ['START']`.
<!-- /doc:region name="reproduction" -->

<!-- doc:region name="root_cause" kind="replaceable" -->
## Root Cause

The supervisor installed a shell trap on `WINCH` (`trap '_supervisor_record_winch' WINCH`) whose counter (`_supervisor_winch_count`) is never read anywhere, then switched `WINCH` to `trap '' WINCH` inside `_supervisor_wait_for_child` and restored the trap afterward. In GNU bash 5.2 and 5.3, switching a signal with a pending trap from a handler to `SIG_IGN` leaves `wait` returning `128 + SIGWINCH` (`156`) on every call, losing the child's `130` exit status and breaking subsequent promotion `wait` calls.
<!-- /doc:region name="root_cause" -->

<!-- doc:region name="fix_log" kind="append_only" -->
## Fix Log

Kept `SIGWINCH` ignored unconditionally for the lifetime of the supervisor by adding `trap '' WINCH` inside a `# BEGIN RUN STATE supervisor-winch-ignore` bracket right after the legacy trap declaration (preserving `session_restart.py` compatibility with live pre-upgrade supervisors) and removing the `WINCH` trap restoration from `# BEGIN RUN STATE child-wait-signals-restore` in `src/ai_cli/session_script.py`.
<!-- /doc:region name="fix_log" -->

<!-- doc:region name="appendix_evidence" kind="immutable" -->
## Appendix: Evidence

Minimal GNU bash 5.3 reproduction returned `FINAL=156 iters=200` with both `INT` and `WINCH` trapped, and `FINAL=130 iters=1` on 10/10 trials across bash 5.3, bash 3.2, and zsh once `WINCH` stayed ignored from startup. Full tmux regression test `test_given_pending_int_and_winch_before_child_wait_when_ctrl_c_stops_agent_then_session_ends_without_relaunch[bash]` reproduced `['START', 'START'] == ['START']` before the fix and passed after alongside the existing signal topology, signal-at-exit, and `test_session_restart.py` suites.
<!-- /doc:region name="appendix_evidence" -->
