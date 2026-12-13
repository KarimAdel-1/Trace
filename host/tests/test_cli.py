"""The ``trace`` command line: exit codes and output of every subcommand (in-process)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from conftest import EXAMPLES_DIR, HOST_DIR
from trace_qnx import __version__
from trace_qnx.cli import Style, build_parser, main


@pytest.fixture(autouse=True)
def plain_env(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TRACE_SIM_SPEED", "100")
    monkeypatch.delenv("TRACE_WORKSPACE", raising=False)
    monkeypatch.delenv("TRACE_TARGET", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)


def run_cli(capsys, *argv) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_compile_contract_prints_kct(capsys):
    code, out, err = run_cli(capsys, "compile", str(EXAMPLES_DIR / "contracts" / "brake_ctrl.yaml"))
    assert code == 0 and err == ""
    assert out.startswith("kct 1\n") and "msg BRAKE_REQ type 0x2001 size 16 16" in out


def test_compile_scenario_cross_checks_sibling_contracts(capsys, tmp_path):
    code, out, _ = run_cli(capsys, "compile", str(EXAMPLES_DIR / "scenarios" / "priority_inversion.yaml"))
    assert code == 0 and out.startswith("kst 1\n") and "launch fusion - 1 /tmp/trace/fusion -p 10" in out
    bad = tmp_path / "scenarios"
    bad.mkdir()
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "brake_ctrl.yaml").write_text(
        (EXAMPLES_DIR / "contracts" / "brake_ctrl.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (bad / "s.yaml").write_text("scenario: s\ncontracts: [nope]\nlaunch: []\n", encoding="utf-8")
    code, out, err = run_cli(capsys, "compile", str(bad / "s.yaml"))
    assert code == 1 and "s.yaml:2: error: unknown contract 'nope'" in err


def test_compile_reports_errors_with_file_and_line(capsys, tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("contract: c\nservice: a/c\nmessages:\n  - {id: X, type: 0x3000, size: 4, reply: NOPE}\n",
                 encoding="utf-8")
    code, out, err = run_cli(capsys, "compile", str(f))
    assert code == 1 and out == ""
    assert f"{f}:4: error: 'X' refers to unknown reply id 'NOPE'" in err


def test_compile_writes_output_directory(capsys, tmp_path):
    code, _, err = run_cli(capsys, "compile", "-o", str(tmp_path),
                           str(EXAMPLES_DIR / "contracts" / "radar_fusion.yaml"),
                           str(EXAMPLES_DIR / "scenarios" / "nominal.yaml"))
    assert code == 0
    assert (tmp_path / "radar_fusion.kct").read_text().startswith("kct 1")
    assert (tmp_path / "nominal.kst").read_text().startswith("kst 1")


def test_compile_missing_file(capsys):
    code, _, err = run_cli(capsys, "compile", "does/not/exist.yaml")
    assert code == 1 and "error:" in err


def test_check_workspace(capsys, example_ws):
    code, out, _ = run_cli(capsys, "check", "-w", str(example_ws.root))
    assert code == 0 and "2 contracts, 8 scenarios: 0 errors, 0 warnings" in out
    (example_ws.root / "contracts" / "broken.yaml").write_text("contract: broken\nservice: x\nmessages: 3\n",
                                                               encoding="utf-8")
    code, out, err = run_cli(capsys, "check", "-w", str(example_ws.root))
    assert code == 1 and "contracts/broken.yaml:3: error" in err


def test_overcorrected_priority_fails_on_the_radar_path(capsys, example_ws):
    ws = str(example_ws.root)
    code, out, _ = run_cli(capsys, "run", "priority_overcorrected", "-w", ws, "--target", "sim",
                           "--run-id", "po-run-1")
    assert code == 1 and "FAIL" in out and "VIOLATION timing.reply_within" in out
    code, out, _ = run_cli(capsys, "show", "po-run-1", "-w", ws)
    assert code == 0 and "timing.reply_within on RADAR_FRAME" in out
    assert "timing.reply_within on BRAKE_REQ" not in out


def test_full_workflow_run_show_report_regress(capsys, example_ws, tmp_path):
    ws = str(example_ws.root)
    code, out, _ = run_cli(capsys, "run", "priority_inversion", "-w", ws, "--target", "sim", "--run-id", "pi-run-1")
    assert code == 1                                         # the story: priority inversion fails
    assert "[SIMULATED]" in out and "VIOLATION timing.reply_within" in out and "FAIL" in out
    assert "trace regress pi-run-1" in out

    code, out, _ = run_cli(capsys, "run", "priority_fixed", "-w", ws, "--run-id", "pf-run-1")
    assert code == 0 and "PASS" in out and "trace regress" not in out

    code, out, _ = run_cli(capsys, "runs", "-w", ws)
    assert code == 0 and "pi-run-1" in out and "pf-run-1" in out and "SIM" in out

    code, out, _ = run_cli(capsys, "show", "pi-run", "-w", ws)    # unique prefix
    assert code == 0 and "timing.reply_within on BRAKE_REQ" in out and "Reply latency" in out
    code, out, _ = run_cli(capsys, "show", "latest", "-w", ws)
    assert code == 0 and "pf-run-1" in out

    report = tmp_path / "out" / "report.html"
    code, out, _ = run_cli(capsys, "report", "pi-run-1", "-w", ws, "-o", str(report))
    assert code == 0 and report.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")

    code, out, _ = run_cli(capsys, "regress", "pi-run-1", "-w", ws, "--name", "regress_pi")
    assert code == 0 and (example_ws.root / "regressions" / "regress_pi.yaml").is_file()
    code, out, _ = run_cli(capsys, "run", "regress_pi", "-w", ws)
    assert code == 1                                         # still failing: the defect is present

    code, _, err = run_cli(capsys, "regress", "pf-run-1", "-w", ws)
    assert code == 1 and "nothing to regress" in err


def test_run_errors(capsys, example_ws):
    ws = str(example_ws.root)
    code, _, err = run_cli(capsys, "run", "no_such_scenario", "-w", ws)
    assert code == 2 and "unknown scenario" in err and "priority_inversion" in err
    code, out, err = run_cli(capsys, "run", "nominal", "-w", ws, "--target", "127.0.0.1:1")
    assert code == 2 and "cannot connect" in err and "trace doctor" in out


def test_show_unknown_and_ambiguous_runs(capsys, example_ws):
    ws = str(example_ws.root)
    code, _, err = run_cli(capsys, "show", "latest", "-w", ws)
    assert code == 2 and "no runs" in err
    store = example_ws.store
    store.create_run("abc-1", "s", "sim", True, "")
    store.create_run("abc-2", "s", "sim", True, "")
    code, _, err = run_cli(capsys, "show", "abc", "-w", ws)
    assert code == 2 and "ambiguous" in err
    code, _, err = run_cli(capsys, "show", "zzz", "-w", ws)
    assert code == 2 and "no run matches" in err


def test_doctor(capsys, example_ws, fake_agent, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-value")
    agent = fake_agent()
    code, out, _ = run_cli(capsys, "doctor", "-w", str(example_ws.root), "--target", agent.target)
    assert code == 0 and "all good" in out
    assert "trace-agent 0.1.0 on QNX 8.0.0 x86_64" in out
    assert "sk-test-secret-value" not in out and "value hidden" in out
    code, out, _ = run_cli(capsys, "doctor", "-w", str(example_ws.root), "--target", "127.0.0.1:1",
                           "--timeout", "1")
    assert code == 1 and "1 problem found" in out


def test_missing_workspace(capsys, tmp_path):
    code, _, err = run_cli(capsys, "check", "-w", str(tmp_path / "missing"))
    assert code == 2 and "does not exist" in err


def test_parser_has_every_command():
    parser = build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    assert set(sub.choices) == {"compile", "check", "run", "runs", "show", "report", "regress", "serve", "sim",
                                "doctor", "tune", "fix", "demo", "why"}
    assert parser.parse_args(["run", "x"]).target == "sim"
    assert parser.parse_args(["sim"]).port == 7878 and parser.parse_args(["serve"]).port == 8787


def test_style_degrades_without_tty(monkeypatch):
    import io
    s = Style(io.StringIO(), color=None)
    assert s.color is False and s("x", "red") == "x"
    monkeypatch.setenv("FORCE_COLOR", "1")
    forced = Style(io.StringIO(), color=None)
    assert forced("x", "red", "bold") == "\x1b[31;1mx\x1b[0m"


def test_python_dash_m_trace_qnx_version():
    proc = subprocess.run([sys.executable, "-m", "trace_qnx", "--version"], cwd=str(HOST_DIR),
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout.strip() == f"trace {__version__}"
