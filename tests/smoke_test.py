#!/usr/bin/env python3
"""Offline smoke tests for the hardware-design plugin (no KiCad required).

Run from the plugin root: python3 tests/smoke_test.py
Uses an isolated temporary Hermes home, so no real gate state is touched.
"""

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="hardware-design-test-")
os.environ["HERMES_HOME"] = _tmp
os.environ["HOME"] = _tmp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tools  # noqa: E402

failures = []


def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


def make_board(tmp):
    board = tmp / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    return board


def test_export_gate(tmp):
    board = make_board(tmp)
    export = "kicad-cli pcb export gerbers demo.kicad_pcb"

    check("non-terminal tools ignored",
          tools.pre_tool_call("read_file", {"path": "x"}) is None)
    check("non-export commands ignored",
          tools.pre_tool_call("terminal", {"command": "ls"}) is None)

    decision = tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)})
    check("export without gate needs approval",
          isinstance(decision, dict) and decision.get("action") == "approve")

    result = json.dumps({
        "output": "Found 0 violations\nFound 0 unconnected items\nFound 0 schematic parity issues\n",
        "exit_code": 0,
    })
    tools.post_tool_call(
        "terminal",
        {"command": "kicad-cli pcb drc --schematic-parity demo.kicad_pcb", "workdir": str(tmp)},
        result,
    )
    check("clean DRC recorded", tools.gate_is_fresh(board)[0] is True)
    check("export allowed after clean DRC",
          tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)}) is None)

    os.utime(board, (board.stat().st_atime, board.stat().st_mtime + 60))
    decision = tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)})
    check("board edit invalidates the gate",
          isinstance(decision, dict) and decision.get("action") == "approve")

    os.environ["KICAD_SKIP_RELEASE_GATE"] = "1"
    check("explicit bypass works",
          tools.pre_tool_call("terminal", {"command": export, "workdir": str(tmp)}) is None)
    del os.environ["KICAD_SKIP_RELEASE_GATE"]

    dirty = json.dumps({"output": "Found 3 violations\n", "exit_code": 0})
    tools.post_tool_call(
        "terminal",
        {"command": "kicad-cli pcb drc --schematic-parity demo.kicad_pcb", "workdir": str(tmp)},
        dirty,
    )
    check("failing DRC is not recorded as clean", tools.gate_is_fresh(board)[0] is False)


def test_package_audit(tmp):
    fab = tmp / "fab"
    fab.mkdir()
    (fab / "README.md").write_text("demo")
    (fab / "board-F_Cu.gbr").write_text("G04 demo*")
    (fab / "board-PTH.drl").write_text("M48\n")
    (fab / "board-pcbway-bom.csv").write_text("Line#,Qty,Designator,MPN\n1,1,C1,REALPART-1-ND\n")
    (fab / "board-bom-full.csv").write_text("Ref,MPN\nU1,N/A\n")
    (fab / "board-cpl.csv").write_text("Designator,X\nC1,10\n")

    result = tools.verify_package(fab, ["U1"])
    check("package without zip is flagged", any("zip" in p for p in result["problems"]))
    check("N/A is not treated as a placeholder",
          not any("placeholder" in p for p in result["problems"]))

    with zipfile.ZipFile(fab / "package.zip", "w") as z:
        for p in fab.iterdir():
            if p.is_file():
                z.write(p, p.name)
    result = tools.verify_package(fab, ["U1"])
    check("clean package passes", result["pass"] is True)

    (fab / "board-cpl.csv").write_text("Designator,X\nC1,10\nU1,20\n")
    with zipfile.ZipFile(fab / "package.zip", "w") as z:
        for p in fab.iterdir():
            if p.is_file() and p.suffix != ".zip":
                z.write(p, p.name)
    result = tools.verify_package(fab, ["U1"])
    check("excluded ref in CPL is flagged", any("U1" in p for p in result["problems"]))

    (fab / "board-pcbway-bom.csv").write_text("Line#,Qty,Designator,MPN\n1,1,C1,TBD\n")
    result = tools.verify_package(fab, ["U1"])
    check("placeholder MPN is flagged", any("placeholder" in p for p in result["problems"]))


def test_geometry_probe(tmp):
    calls = []
    payload = json.dumps({"footprints": 4, "tracks": 9, "vias": 2, "via_sizes": [], "zones": []})

    def fake_run(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 0, "KiCad notice\n" + payload, ""

    board = tmp / "demo.kicad_pcb"
    real_run, real_tmpdir = tools._run, os.environ.get("TMPDIR")
    shared = tmp / "shared-tmp"
    shared.mkdir()
    os.environ["TMPDIR"] = str(shared)  # the directory the old probe wrote its script into
    tools._run = fake_run
    try:
        result = tools.board_geometry(board)
        check("probe goes on the command line in isolated mode",
              calls == [["/usr/bin/python3", "-I", "-c", tools.PCBNEW_PROBE, str(board)]])
        check("probe output parsed", result["vias"] == 2)
        check("no script written to the shared temp directory", not any(shared.iterdir()))
    finally:
        tools._run = real_run
        if real_tmpdir is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = real_tmpdir

    def failing_run(cmd, cwd=None, timeout=300):
        calls.append(cmd)
        return 1, "", "No module named 'pcbnew'"

    calls.clear()
    tools._run = failing_run
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run = real_run
    check("both interpreters are tried, each in isolated mode",
          [c[:4] for c in calls] == [["/usr/bin/python3", "-I", "-c", tools.PCBNEW_PROBE],
                                     ["python3", "-I", "-c", tools.PCBNEW_PROBE]])
    check("the failure names each interpreter tried and why it failed",
          result["error"].startswith("pcbnew probe unavailable")
          and [a["python"] for a in result["attempts"]] == ["/usr/bin/python3", "python3"]
          and all("No module named 'pcbnew'" in a["stderr"] for a in result["attempts"]))
    check("a missing module gets a hint about isolated mode", "PYTHONPATH" in result["hint"])

    def missing_interpreter(cmd, cwd=None, timeout=300):
        raise FileNotFoundError(2, "No such file or directory", cmd[0])

    tools._run = missing_interpreter
    try:
        result = tools.board_geometry(board)
    finally:
        tools._run = real_run
    check("a missing interpreter is reported instead of hidden",
          "FileNotFoundError" in result["attempts"][0]["error"] and "hint" not in result)


FAKE_PCBNEW_MARKER = "FAKE_PCBNEW_IMPORTED"


def test_probe_isolation(tmp):
    """Run a real interpreter with a fake pcbnew.py planted nearby: isolated
    mode must not import it. A control run without -I must import it, which
    proves the check can fail."""
    fake_dir = tmp / "fake-pcbnew"
    fake_dir.mkdir()
    (fake_dir / "pcbnew.py").write_text(f"print({FAKE_PCBNEW_MARKER!r})\nraise SystemExit(7)\n")
    board = fake_dir / "demo.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    seen = []
    real_run = tools._run

    def recording_run(cmd, cwd=None, timeout=300):
        out = real_run(cmd, cwd=cwd, timeout=timeout)
        seen.append((cmd, out))
        return out

    real_cwd, real_path = os.getcwd(), os.environ.get("PYTHONPATH")
    tools._run = recording_run
    try:
        for placement in ("working directory", "PYTHONPATH"):
            os.environ.pop("PYTHONPATH", None)
            os.chdir(fake_dir if placement == "working directory" else tmp)
            if placement == "PYTHONPATH":
                os.environ["PYTHONPATH"] = str(fake_dir)
            seen.clear()
            tools.board_geometry(board, pythons=[sys.executable])
            probe = [out for cmd, out in seen if cmd[1:3] == ["-I", "-c"]]
            text = "".join(stdout + err for _code, stdout, err in probe)
            check(f"isolated mode ignores a fake pcbnew.py on the {placement}",
                  len(probe) == 1 and FAKE_PCBNEW_MARKER not in text)
            if placement == "working directory":
                check("no bytecode cache written for the fake pcbnew.py",
                      not (fake_dir / "__pycache__").exists())
            code, stdout, _stderr = real_run(
                [sys.executable, "-c", tools.PCBNEW_PROBE, str(board)], timeout=120)
            check(f"control: without -I the fake pcbnew.py on the {placement} is imported",
                  code == 7 and FAKE_PCBNEW_MARKER in stdout)
    finally:
        os.chdir(real_cwd)
        tools._run = real_run
        if real_path is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = real_path


def main():
    tmp = Path(_tmp)
    test_export_gate(tmp)
    test_package_audit(tmp)
    test_geometry_probe(tmp)
    test_probe_isolation(tmp)
    print()
    if failures:
        print(f"{len(failures)} test(s) failed: {failures}")
        return 1
    print("All smoke tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
