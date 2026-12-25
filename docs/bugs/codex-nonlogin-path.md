---
title: "Detached Codex launch misses the user executable directory"
category: bug
tags: [bug, codex, launch, path]
status: fixed
template_version: "bug-1.0.0"
---

<!-- doc:region name="summary" kind="replaceable" -->

# Detached Codex launch misses the user executable directory

## Founding Ask Coverage

The requested behavior is to resume a Codex session from a non-login service when Codex is
installed in the user's executable directory. The historical service's exact environment is
unavailable; its PATH is not claimed here.

**Status:** fixed

**Severity:** P2

**Created:** 2026-12-20

## Table of Contents

- [Symptoms](#symptoms)
- [Environment](#environment)
- [Reproduction Steps](#reproduction-steps)
- [Root Cause Analysis](#root-cause-analysis)
- [Prior Fix Attempts](#prior-fix-attempts)
- [Fix](#fix)
- [Verification](#verification)
- [Lessons Learned](#lessons-learned)

## Symptoms

A non-login detached launch exits with `codex executable not found on PATH` even though Codex
is installed in the user's executable directory.

## Environment

A current Linux user-manager PATH omits `~/.local/bin`, where an executable Codex is installed.
The historical failing service's exact PATH was not captured.

## Reproduction Steps

1. Create an executable named `codex` under an isolated home directory's `.local/bin`.
2. Start the launcher with a PATH that omits that directory.
3. Before the fix, the detached launch exits at preflight with the missing-Codex diagnostic.

## Root Cause Analysis

The preflight only searched inherited PATH, so it refused before the pane was created. A
controlled subprocess passed when the same PATH included the user executable directory and
failed when it did not. The supervised Codex path later resolves `codex` again, so changing
preflight alone would leave the pane vulnerable. The tmux launch already forwards PATH.

## Prior Fix Attempts

No earlier fix was identified for this specific preflight failure.

## Fix

The session launcher owns executable preflight and extends its existing PATH lookup: only
when no caller-selected Codex exists does it search the user's standard bin directory and
append it to PATH. This preserves explicit caller precedence and forwards the result to the
pane through the existing tmux environment flags. A missing executable still fails clearly.

The caller search `rg -n 'shutil\.which\("codex"\)|\["codex"|run_agent .*codex|"PATH"' src/ai_cli/session_launch src/ai_cli/codex_session.py`
found this preflight, the tmux PATH forwarding, the one-shot command builder, and the
supervised version and exec calls. The shared environment reaches those launch paths.
This is a contained reversible change to the existing launcher boundary; no public API or
cross-repository change is needed.

## Verification

The regression launches through the real detached tmux creation path with an isolated,
foreground-owned tmux server and a stand-in pane script. It checks the user installation,
an explicit PATH choice, and a missing executable. Its user-install case failed at the
reported preflight before the fix and passed after it. The pane script is substituted, so
this does not claim that the complete production supervisor or a live Codex session ran.

`pytest -x -q -n 0 tests/test_session_launch_shell_resolution.py tests/test_codex_nonlogin_path.py`
passed 20 tests. `ruff check src/ tests/ scripts/` and `ruff format --check src/ tests/`
passed. The wider format check reports a pre-existing formatting issue in an unrelated script.

## Lessons Learned

An executable preflight and the environment inherited by the process it permits must agree.
A real process boundary catches the case where PATH is changed for the check but not forwarded.

<!-- /doc:region name="summary" -->

<!-- doc:region name="reproduction" kind="replaceable" -->
<!-- /doc:region name="reproduction" -->

<!-- doc:region name="root_cause" kind="replaceable" -->
<!-- /doc:region name="root_cause" -->

<!-- doc:region name="fix_log" kind="append_only" -->
<!-- /doc:region name="fix_log" -->

<!-- doc:region name="appendix_evidence" kind="immutable" -->
<!-- /doc:region name="appendix_evidence" -->
