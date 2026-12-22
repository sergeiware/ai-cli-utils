"""Finding a session by its name, and the commands' names and help (T-3.10, T-3.12).

The two fleet tools ``ai locate-session`` calls are separate programs an environment may
install. Here they are stood in for at the ``shutil.which`` and ``subprocess.run``
boundary, which records the exact command line each was given.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from name_fleet import FLOW_BACKEND, HOST, OTHER_HOST, REPO, STEM, build_fleet

from ai_cli import name_registry as reg
from ai_cli import session_locate
from ai_cli.main import _cli_group

pytestmark = FLOW_BACKEND

ADDED = [
    "list-names",
    "locate-session",
    "add-name",
    "remove-name",
    "sync-names",
    "check-names",
    "show-name-config",
    "list-name-candidates",
    "reconcile-names",
    "release-name",
    "reassign-name",
    "probe-transcripts",
    "set-name-status",
    "set-name-verdict",
    "freeze-names",
    "import-names",
    "seed-name-verdicts",
    "set-name-writes",
    "rollback-names",
    "list-migrations",
    "find-names",
]
VERBS = {
    "list",
    "locate",
    "add",
    "remove",
    "sync",
    "check",
    "show",
    "reconcile",
    "release",
    "reassign",
    "probe",
    "set",
    "freeze",
    "import",
    "seed",
    "rollback",
    "find",
}


@pytest.fixture
def fleet(tmp_path, monkeypatch, registry_backend):
    """A fleet on each registry backend; a test that needs no registry runs once."""
    fleet = build_fleet(tmp_path, monkeypatch)
    monkeypatch.setattr("ai_cli.session._tmux_session_names", list)
    monkeypatch.setattr("ai_cli.session_naming.resolve_host_alias", lambda: "box")
    return fleet


def _hold(fleet, name: str, machine: str, *, add: bool = False) -> dict:
    registry = fleet.registry if machine == HOST else fleet.other_machine(f"m-{name}")
    slot = reg.Slot(repo=REPO, repo_alias=REPO, host_alias="box", label=None, machine=machine, client="claude-code")
    return reg.reserve_hand_chosen(
        registry, name, slot, add=add, via="add-name", added_by="t@box", words=frozenset()
    ).row


def _liveness_report(status: str, rung: str = "heartbeat", identity: str = f"{STEM}-cleo@{OTHER_HOST}") -> dict:
    """``fleet-liveness status --json``'s report: one record per matched identity."""
    return {
        "filters": {"machine": None, "session": identity},
        "identities": [{"identity": identity, "rung": rung, "status": status, "liveness": "live", "age_s": 30}],
        "rung_reasons": {},
    }


@pytest.fixture
def tools(monkeypatch):
    """Both fleet tools installed, answering with fixed JSON; ``calls`` records each command line.

    A tool named in ``slow`` runs past the bound it was given, as on a loaded host.
    """
    answers = {
        "fleet-liveness": _liveness_report("live"),
        "message-transports": {"rung": "git-inbox", "send": "git-inbox send --to x"},
    }
    calls: list[list[str]] = []
    installed = set(answers)
    slow: set[str] = set()
    exit_codes: dict[str, int] = {}
    real_run = session_locate.subprocess.run

    def which(name):
        return f"/opt/tools/{name}" if name in installed else None

    def run(command, *args, **kwargs):
        tool = Path(command[0]).name
        if tool not in answers:
            return real_run(command, *args, **kwargs)
        calls.append(list(command))
        if tool in slow:
            raise session_locate.subprocess.TimeoutExpired(command, kwargs["timeout"])
        answer = answers[tool]
        return SimpleNamespace(
            returncode=exit_codes.get(tool, 0),
            stdout=answer if isinstance(answer, str) else json.dumps(answer),
            stderr="",
        )

    monkeypatch.setattr(session_locate.shutil, "which", which)
    monkeypatch.setattr(session_locate.subprocess, "run", run)
    return SimpleNamespace(answers=answers, calls=calls, installed=installed, slow=slow, exit_codes=exit_codes)


def locate(*args):
    return CliRunner().invoke(_cli_group, ["locate-session", *args])


def test_given_a_name_held_and_running_here_when_located_then_it_is_active_with_its_worktree_and_rung(
    fleet, tools, monkeypatch
):
    _hold(fleet, "cleo", HOST)
    monkeypatch.setattr("ai_cli.session._tmux_session_names", lambda: [f"c-{STEM}-cleo"])

    result = locate("cleo")

    assert result.exit_code == 0, result.output
    assert f"{STEM}-cleo on {HOST}" in result.output
    assert "state      active" in result.output
    assert f"{REPO}/.worktrees/{STEM}-cleo" in result.output.replace("\\", "/")
    assert "reach      git-inbox" in result.output
    assert ["/opt/tools/message-transports", "resolve", "--target", f"{STEM}-cleo@{HOST}", "--json"] in tools.calls


def test_given_a_name_held_on_another_host_when_located_then_both_tools_run_and_their_words_are_printed(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)

    result = locate("cleo")

    assert result.exit_code == 0, result.output
    target = f"{STEM}-cleo@{OTHER_HOST}"
    assert ["/opt/tools/fleet-liveness", "status", "--session", target, "--json"] in tools.calls
    assert ["/opt/tools/message-transports", "resolve", "--target", target, "--json"] in tools.calls
    assert "liveness   live (via heartbeat)" in result.output


def test_given_a_live_record_when_located_then_its_word_and_rung_are_printed_not_the_raw_json(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = _liveness_report("live", rung="git-inbox")

    result = locate("cleo")

    assert result.exit_code == 0, result.output
    assert "liveness   live (via git-inbox)" in result.output
    assert '"identities"' not in result.output
    assert "not known to be active" not in result.output


@pytest.mark.parametrize("word", ["stale(3h)", "gone", "undetermined", "live (machine)"])
def test_given_a_liveness_word_other_than_live_when_located_then_it_is_printed_verbatim_with_its_rung(
    fleet, tools, word
):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = _liveness_report(word)

    result = locate("cleo")

    assert f"liveness   {word} (via heartbeat)" in result.output


def test_given_records_for_other_identities_when_located_then_the_located_sessions_record_is_read(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    report = _liveness_report("gone", rung="buzz", identity=f"other@{OTHER_HOST}")
    report["identities"] += _liveness_report("live", rung="git-inbox")["identities"]
    tools.answers["fleet-liveness"] = report

    result = locate("cleo")

    assert "liveness   live (via git-inbox)" in result.output


def test_given_no_heartbeat_record_when_located_then_liveness_is_unknown_and_says_why(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = {"filters": {}, "identities": [], "rung_reasons": {}}

    result = locate("cleo")

    assert f"liveness   unknown: fleet-liveness has no heartbeat record for {STEM}-cleo@{OTHER_HOST}" in result.output


@pytest.mark.parametrize(
    "answer", [{"identities": [{"identity": "x", "rung": "buzz"}]}, {"verdict": "fine"}, '["live"]', "not json"]
)
def test_given_a_record_without_a_liveness_word_when_located_then_it_says_the_record_is_unreadable(
    fleet, tools, answer
):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = answer

    result = locate("cleo")

    line = next(line for line in result.output.splitlines() if "liveness   " in line)
    assert "liveness   unknown: " in line
    assert "active" not in line


def test_given_fleet_liveness_runs_past_its_bound_when_located_then_it_reports_a_timeout_not_an_answer(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.slow.add("fleet-liveness")

    result = locate("cleo")

    assert result.exit_code == 0, result.output
    bound = session_locate.TOOL_TIMEOUT_S
    assert f"liveness   unknown: fleet-liveness timed out after {bound} s" in result.output
    assert "not known to be active" not in result.output
    assert "reach      git-inbox" in result.output


@pytest.mark.parametrize("missing", ["fleet-liveness", "message-transports"])
def test_given_a_fleet_tool_not_installed_when_located_then_the_row_is_printed_and_the_tool_named(
    fleet, tools, missing
):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.installed.discard(missing)

    result = locate("cleo")

    assert result.exit_code == 0
    assert f"{STEM}-cleo on {OTHER_HOST}" in result.output
    assert f"{missing} is not installed" in result.output


def test_given_no_row_for_the_name_when_located_then_it_exits_one_saying_so(fleet, tools):
    result = locate("cleo")

    assert result.exit_code == 1
    assert "no session holds cleo" in result.output


def test_given_json_when_located_then_one_object_carries_all_four_readings(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)

    result = locate("cleo", "--json")

    payload = json.loads(result.output.strip().splitlines()[-1])
    assert set(payload) == {"row", "local", "liveness", "reach", "freshness", "warnings", "liveness_reading"}
    assert payload["freshness"] == "fresh"
    assert payload["row"]["title"] == f"{STEM}-cleo"
    assert payload["local"] is None
    assert payload["liveness"] == _liveness_report("live")


def test_given_json_for_a_local_session_when_located_then_liveness_is_null(fleet, tools):
    _hold(fleet, "cleo", HOST)

    payload = json.loads(locate("cleo", "-j").output.strip().splitlines()[-1])

    assert payload["liveness"] is None
    assert payload["local"]["state"] in ("inactive", "gone")


def test_given_a_full_title_when_located_then_it_finds_the_same_row(fleet, tools):
    _hold(fleet, "cleo", HOST)

    assert "cleo:" in locate(f"{STEM}-cleo").output


# --- list-names and list-name-candidates ---------------------------------------------------------


def test_given_held_rows_when_listed_then_each_shows_its_title_host_client_and_kind(fleet):
    _hold(fleet, "cleo", HOST)
    _hold(fleet, "dora", OTHER_HOST)

    result = CliRunner().invoke(_cli_group, ["list-names"])
    rows = json.loads(CliRunner().invoke(_cli_group, ["list-names", "-j"]).output.strip().splitlines()[-1])

    assert result.exit_code == 0, result.output
    assert f"{STEM}-cleo" in result.output and OTHER_HOST in result.output
    by_token = {row["token"]: row for row in rows}
    assert by_token["cleo"]["running"] is False
    assert by_token["dora"]["running"] is None


def test_given_free_names_when_candidates_are_listed_then_each_length_and_the_ladder_are_counted(fleet, monkeypatch):
    monkeypatch.setattr("ai_cli.session.get_project_prefix", lambda: REPO)

    result = CliRunner().invoke(_cli_group, ["list-name-candidates", "-L", "3"])

    assert result.exit_code == 0, result.output
    assert re.search(r"3 letters: \d+ free", result.output)
    assert "4 letters" not in result.output


# --- T-3.12: names and help ---------------------------------------------------------------------


def test_given_the_cli_when_listed_then_every_command_this_design_adds_is_verb_noun():
    for name in ADDED:
        assert name in _cli_group.commands, f"{name} is not an ai command"
        verb, *nouns = name.split("-")
        assert verb in VERBS and nouns, f"{name} is not {{verb}}-{{noun}}"
        assert _cli_group.commands[name].help.startswith("Session names:")
    assert "session-names" not in _cli_group.commands


def test_given_ai_c_help_when_printed_then_the_three_naming_flags_have_one_line_each():
    from test_one_help import _sections

    lines = _sections(CliRunner().invoke(_cli_group, ["c", "--help"], terminal_width=80).output)["ai c"].splitlines()

    for flag in ("-N, --name", "-w, --with-name", "-u, --no-name"):
        [index] = [i for i, line in enumerate(lines) if flag in line]
        assert lines[index + 1].strip().startswith("-"), f"{flag}'s help runs onto a second line"


def test_given_the_readme_when_read_then_session_names_shows_the_form_flags_keys_prompt_and_commands():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("##### Human session names") :]
    section = section[: section.index("\n#### ")]

    assert "{repo-alias}-{host-alias}-[{label}-]{name}" in section
    for flag in ("-N/--name", "-w/--with-name", "-u/--no-name"):
        assert flag in section
    for key in ("enabled", "name_with_label", "min_name_length", "max_name_length"):
        assert key in section
    assert "Add it? [y/n, or type another name]" in section and 'or "auto" to pick one' in section
    for name in ADDED:
        assert f"ai {name}" in section, f"the README does not list ai {name}"


def test_given_another_identity_when_located_then_its_heartbeat_is_not_used(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = _liveness_report("live", identity="other@host")
    result = locate("cleo")
    assert "liveness   unknown:" in result.output
    assert "reach      git-inbox" in result.output


def test_given_registry_unreachable_when_lookup_misses_then_both_formats_report_stale(fleet, tools, monkeypatch):
    registry = fleet.registry
    original = registry.snapshot

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("offline")
        return original(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    text = locate("missing")
    payload_result = locate("missing", "-j")
    payload = json.loads(payload_result.output.strip().splitlines()[-1])
    assert text.exit_code == payload_result.exit_code == 1
    assert "stale" in text.output and "unknown" in text.output
    assert payload["freshness"] == "stale" and payload["warnings"]


def test_given_registry_unreachable_when_lookup_hits_then_both_formats_report_stale(fleet, tools, monkeypatch):
    _hold(fleet, "cleo", HOST)
    registry = fleet.registry
    original = registry.snapshot

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("offline")
        return original(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    text = locate("cleo")
    payload = json.loads(locate("cleo", "-j").output.strip().splitlines()[-1])
    assert text.exit_code == 0 and "stale" in text.output
    assert payload["freshness"] == "stale" and payload["row"] is not None


def test_given_a_mismatched_or_incomplete_record_when_read_then_state_is_unknown():
    target = "example@host"
    for report in (
        {"identity": "other@host", "status": "live"},
        {"status": "live", "identities": [{"identity": target}]},
        {"error": "timed out"},
    ):
        assert session_locate.liveness_reading(report, target).startswith("unknown:")


def test_given_another_heartbeat_when_json_located_then_normalized_reading_is_unknown(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.answers["fleet-liveness"] = _liveness_report("live", identity="other@host")
    result = locate("cleo", "-j")
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["liveness_reading"].startswith("unknown:")
    assert payload["liveness"]["identities"][0]["identity"] == "other@host"


def test_given_unavailable_route_and_stale_registry_when_located_then_human_output_hides_details(
    fleet, tools, monkeypatch
):
    _hold(fleet, "cleo", OTHER_HOST)
    registry = fleet.registry
    original = registry.snapshot
    original()

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("private-error-detail")
        return original(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    tools.answers["message-transports"] = {"error": "private-route-detail", "send": "private-command"}
    tools.answers["fleet-liveness"] = {"error": "private-liveness-detail"}

    result = locate("cleo")
    payload = json.loads(locate("cleo", "-j").output.strip().splitlines()[-1])

    assert result.exit_code == 0
    assert "stale" in result.output and "reach      unavailable" in result.output
    assert "liveness   unknown" in result.output
    assert "private-" not in result.output and '"error"' not in result.output
    assert "private-error-detail" in payload["warnings"][0]
    assert payload["reach"]["error"] == "private-route-detail"
    assert payload["liveness"]["error"] == "private-liveness-detail"


def test_given_unavailable_registry_when_lookup_misses_then_human_output_hides_error(fleet, tools, monkeypatch):
    registry = fleet.registry
    original = registry.snapshot

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("private-error-detail")
        return original(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    result = locate("missing")
    assert result.exit_code == 1
    assert "stale" in result.output and "unknown" in result.output
    assert "private-error-detail" not in result.output


@pytest.mark.parametrize("as_json", [False, True])
def test_given_remote_row_when_probes_block_then_identity_precedes_overlapping_probes(
    fleet, tools, monkeypatch, as_json
):
    import threading

    from ai_cli import output

    _hold(fleet, "cleo", OTHER_HOST)
    registry = fleet.registry
    original_snapshot = registry.snapshot
    original_snapshot()

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("offline")
        return original_snapshot(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    emitted = []
    original_emit = output.emit

    def emit(*args, **kwargs):
        original_emit(*args, **kwargs)
        if args[0] == output.Tag.NAMES and args[1] == "locate":
            emitted.append(args[2])

    monkeypatch.setattr(output, "emit", emit)
    barrier = threading.Barrier(2, timeout=5)
    original_run = session_locate._run_tool

    def probe(tool, *args):
        if as_json:
            assert not emitted
        else:
            assert len(emitted) == 1
            assert f"{STEM}-cleo on {OTHER_HOST}" in emitted[0]
            assert "stale" in emitted[0]
        barrier.wait()
        return original_run(tool, *args)

    monkeypatch.setattr(session_locate, "_run_tool", probe)
    result = locate("cleo", *(["-j"] if as_json else []))

    assert result.exit_code == 0, result.output
    if as_json:
        payload = json.loads(result.output.strip().splitlines()[-1])
        assert payload["freshness"] == "stale"
        assert payload["reach"]["rung"] == "git-inbox"
    else:
        assert result.output.count(f"{STEM}-cleo on {OTHER_HOST}") == 1
        assert result.output.count("stale") == 1
        assert "liveness   live" in result.output and "reach      git-inbox" in result.output


def test_given_transport_times_out_when_located_then_other_reading_remains_available(fleet, tools):
    _hold(fleet, "cleo", OTHER_HOST)
    tools.slow.add("message-transports")

    result = locate("cleo")
    payload = json.loads(locate("cleo", "-j").output.strip().splitlines()[-1])

    assert result.exit_code == 0
    assert "liveness   live" in result.output and "reach      unavailable" in result.output
    assert payload["reach"]["timed_out"] is True
    assert payload["liveness_reading"] == "live (via heartbeat)"


@pytest.mark.parametrize("machine", [HOST, OTHER_HOST])
@pytest.mark.parametrize("target_kind", ["wrong-host", "wrong-name", "whitespace", "null", "number", "object", "list"])
def test_given_invalid_transport_target_when_located_then_route_is_unavailable(fleet, tools, machine, target_kind):
    _hold(fleet, "test", machine, add=True)
    target = f"{STEM}-test@{machine}"
    supplied = {
        "wrong-host": f"{STEM}-test@other-host",
        "wrong-name": f"other@{machine}",
        "whitespace": f" {target} ",
        "null": None,
        "number": 123,
        "object": {"target": target},
        "list": [target],
    }[target_kind]
    tools.answers["message-transports"] = {
        "target": supplied,
        "rung": "unexpected-route",
        "send": "unexpected-command",
    }
    if machine == OTHER_HOST:
        tools.answers["fleet-liveness"] = _liveness_report("live", identity=target)

    result = locate("test")
    json_result = locate("test", "-j")
    payload = json.loads(json_result.stdout)

    assert result.exit_code == json_result.exit_code == 0
    assert f"{STEM}-test on {machine}" in result.output
    assert "reach      unavailable" in result.output
    assert "unexpected-route" not in result.output and "unexpected-command" not in result.output
    assert "unexpected-route" not in json_result.output and "unexpected-command" not in json_result.output
    assert payload["row"]["title"] == f"{STEM}-test"
    assert payload["reach"].get("error")
    if machine == OTHER_HOST:
        assert payload["liveness_reading"] == "live (via heartbeat)"
        assert "liveness   live (via heartbeat)" in result.output
    else:
        assert payload["local"] is not None


@pytest.mark.parametrize("machine", [HOST, OTHER_HOST])
@pytest.mark.parametrize("include_target", [False, True])
def test_given_matching_or_legacy_transport_response_when_located_then_route_is_available(
    fleet, tools, machine, include_target
):
    _hold(fleet, "test", machine, add=True)
    response = {"rung": "example-route", "send": "example-send"}
    if include_target:
        response["target"] = f"{STEM}-test@{machine}"
    tools.answers["message-transports"] = response

    result = locate("test")
    payload = json.loads(locate("test", "-j").stdout)

    assert result.exit_code == 0
    assert "reach      example-route" in result.output
    assert "send with  example-send" in result.output
    assert payload["reach"] == response


def test_given_stale_registry_and_wrong_transport_target_when_located_then_warning_and_liveness_survive(
    fleet, tools, monkeypatch
):
    _hold(fleet, "test", OTHER_HOST, add=True)
    registry = fleet.registry
    original = registry.snapshot
    original()

    def snapshot(*, fetch=True):
        if fetch:
            raise reg.RegistryUnreachableError("offline")
        return original(fetch=False)

    monkeypatch.setattr(registry, "snapshot", snapshot)
    monkeypatch.setattr("ai_cli.name_commands.open_registry", lambda: registry)
    tools.answers["fleet-liveness"] = _liveness_report("live", identity=f"{STEM}-test@{OTHER_HOST}")
    tools.answers["message-transports"] = {"target": "other@host", "rung": "wrong-route", "send": "wrong-command"}

    result = locate("test")
    json_result = locate("test", "-j")
    payload = json.loads(json_result.stdout)

    assert result.exit_code == json_result.exit_code == 0
    assert "stale" in result.output and "reach      unavailable" in result.output
    assert "liveness   live (via heartbeat)" in result.output
    assert "wrong-route" not in json_result.output and "wrong-command" not in json_result.output
    assert payload["freshness"] == "stale" and payload["warnings"]
    assert payload["liveness_reading"] == "live (via heartbeat)"


@pytest.mark.parametrize("machine", [HOST, OTHER_HOST])
@pytest.mark.parametrize(
    "answer", ["not json unexpected-command", '[{"target":"other@host","send":"unexpected-command"}]', "null"]
)
def test_given_malformed_transport_response_when_located_then_route_is_unavailable(fleet, tools, machine, answer):
    _hold(fleet, "test", machine, add=True)
    tools.answers["message-transports"] = answer

    result = locate("test")
    json_result = locate("test", "-j")
    payload = json.loads(json_result.stdout)

    assert result.exit_code == json_result.exit_code == 0
    assert "reach      unavailable" in result.output
    assert payload["reach"].get("error")
    assert "unexpected-command" not in json_result.stdout
    assert "other@host" not in json_result.stdout


def test_given_failed_legacy_transport_response_when_located_then_route_is_unavailable(fleet, tools):
    _hold(fleet, "test", HOST, add=True)
    tools.answers["message-transports"] = {"rung": "unexpected-route", "send": "unexpected-command"}
    tools.exit_codes["message-transports"] = 1

    result = locate("test")
    json_result = locate("test", "-j")
    payload = json.loads(json_result.stdout)

    assert result.exit_code == json_result.exit_code == 0
    assert "reach      unavailable" in result.output
    assert payload["reach"].get("error")
    assert "unexpected-route" not in json_result.stdout and "unexpected-command" not in json_result.stdout
