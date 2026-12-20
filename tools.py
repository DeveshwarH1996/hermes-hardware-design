"""Implementation for the hardware-design plugin.

Lessons encoded here (from the pico_mmwave build):
- Verify artifacts, never agent self-reports.
- Never export fabrication data without a fresh DRC + schematic-parity pass.
- Count board objects through pcbnew, not by grepping the file.
- Assembly outputs must exclude owner-installed modules and board-only items.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

try:
    from plugins.plugin_storage import plugin_data_dir
except Exception:  # pragma: no cover - fallback for direct offline testing
    def plugin_data_dir(name):
        p = Path.home() / ".hermes" / "plugin-data" / name
        p.mkdir(parents=True, exist_ok=True)
        return p

try:
    from . import fab_layers
except ImportError:  # direct import for offline testing
    import fab_layers


KICAD_VERIFY_SCHEMA = {
    "name": "kicad_verify",
    "description": (
        "Verify a native KiCad design before release. mode=schematic runs ERC; "
        "mode=board runs DRC with schematic parity plus pcbnew geometry checks "
        "(object counts, zone fills, vias); mode=package audits a fabrication "
        "directory (required files, BOM/CPL exclusions, placeholders, zip match) "
        "and parses its drill, paste and mask layers (hole sizes and plating, "
        "paste apertures, exposed vias). Returns measured results and never "
        "suppresses findings. Its complete field is false when a file or check "
        "could not be done; pass true with complete false is not a verified "
        "package."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["schematic", "board", "package"],
                "description": "Which gate to run.",
            },
            "path": {
                "type": "string",
                "description": "Project directory or the .kicad_sch/.kicad_pcb file for schematic/board; the fab directory for package.",
            },
            "exclude_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Package mode: reference designators that must NOT appear in the assembly BOM/CPL (owner-installed modules). Board-only MH*/FID* items are always excluded.",
                "default": [],
            },
            "record_gate": {
                "type": "boolean",
                "description": "Board mode: record a clean result as a release gate for the fabrication-export hook.",
                "default": True,
            },
            "board": {
                "type": "string",
                "description": "Package mode: the .kicad_pcb the outputs were made from. Without it, a board next to the fab directory is used. It enables the position checks (paste on excluded or no-paste modules, required connector paste, exposed vias) and needs a Python with pcbnew.",
                "default": "",
            },
            "pin_in_paste_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Package mode: reference designators of connectors that must have paste on every pad (pin-in-paste). Missing paste is a problem.",
                "default": [],
            },
            "no_paste_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Package mode: reference designators of modules that must have no paste (for example ones that will be hand-soldered after assembly). Paste on their pads is a problem. For modules only in exclude_refs it is reported as a warning.",
                "default": [],
            },
        },
        "required": ["mode", "path"],
    },
}

FAB_EXPORT_RE = re.compile(r"kicad-cli\s+pcb\s+export\s+(gerbers?|drill|pos|ipc2581)\b")
DRC_RE = re.compile(r"kicad-cli\s+pcb\s+drc\b")


def have_kicad() -> bool:
    from shutil import which
    return which("kicad-cli") is not None


def _run(cmd, cwd=None, timeout=300):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def _find_design_file(path, suffix):
    p = Path(path).expanduser().resolve()
    if p.is_file() and p.suffix == suffix:
        return p
    if p.is_dir():
        matches = sorted(p.glob(f"*{suffix}"))
        matches = [m for m in matches if not m.name.endswith(".bak")]
        if len(matches) == 1:
            return matches[0]
        if matches:
            matches = [m for m in matches if ".bak" not in m.name]
        if matches:
            return matches[0]
    raise FileNotFoundError(f"No single {suffix} found at {p}")


def _gate_file():
    return plugin_data_dir("hardware-design") / "gates.json"


def _load_gates():
    try:
        return json.loads(_gate_file().read_text())
    except Exception:
        return {}


def record_gate(board_path, result):
    gates = _load_gates()
    board = Path(board_path).resolve()
    gates[str(board)] = {
        "recorded_at": time.time(),
        "board_mtime": board.stat().st_mtime,
        "result": result,
    }
    _gate_file().write_text(json.dumps(gates, indent=2))


def gate_is_fresh(board_path):
    board = Path(board_path).resolve()
    entry = _load_gates().get(str(board))
    if not entry:
        return False, "no recorded DRC+parity pass for this board"
    try:
        if board.stat().st_mtime > entry["board_mtime"] + 1e-6:
            return False, "board changed after the last recorded DRC pass"
    except FileNotFoundError:
        return False, "board file not found"
    return True, entry


def verify_schematic(path):
    sch = _find_design_file(path, ".kicad_sch")
    out = sch.parent / "output" / "hardware-design-erc.json"
    out.parent.mkdir(exist_ok=True)
    code, stdout, stderr = _run([
        "kicad-cli", "sch", "erc", "--format", "json", "--severity-all",
        "--output", str(out), str(sch),
    ], cwd=sch.parent)
    report = json.loads(out.read_text()) if out.exists() else {}
    violations = report.get("violations", [])
    return {
        "file": str(sch),
        "exit_code": code,
        "violations": len(violations),
        "by_type": _count_by(violations, "type"),
        "report": str(out),
        "stderr": stderr.strip()[-500:] if code else "",
        "pass": code == 0 and not violations,
    }


def _count_by(items, key):
    counts = {}
    for item in items:
        counts[item.get(key, "?")] = counts.get(item.get(key, "?"), 0) + 1
    return counts


PCBNEW_PROBE = r'''
import json, sys
if len(sys.argv) > 2 and sys.argv[2]:
    sys.path.append(sys.argv[2])
import pcbnew
b = pcbnew.LoadBoard(sys.argv[1])
vias = [t for t in b.GetTracks() if isinstance(t, pcbnew.PCB_VIA)]
tracks = [t for t in b.GetTracks() if not isinstance(t, pcbnew.PCB_VIA)]
zones = []
for z in b.Zones():
    zones.append({
        "net": z.GetNetname(),
        "layers": [b.GetLayerName(l) for l in z.GetLayerSet().Seq()],
        "filled": bool(z.IsFilled()),
        "filled_area_mm2": round(z.GetFilledArea()/1e12, 2),
    })
print(json.dumps({
    "pcbnew_version": pcbnew.GetBuildVersion(),
    "footprints": len(list(b.GetFootprints())),
    "tracks": len(tracks),
    "vias": len(vias),
    "via_sizes": sorted({(round(v.GetWidth()/1e6,3), round(v.GetDrill()/1e6,3)) for v in vias}),
    "zones": zones,
}))
'''


VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def _kicad_cli():
    """Absolute path of the installed kicad-cli, following symlinks."""
    from shutil import which
    found = which("kicad-cli")
    if not found:
        return None
    try:
        return Path(found).resolve()
    except OSError:
        return Path(found)


def pcbnew_bindings_dir(kicad_cli=None):
    """Directory holding the KiCad Python bindings (pcbnew.py), or None.

    `KICAD_PCBNEW_PATH` names it directly. Otherwise the directory is taken from
    the KiCad install that provides kicad-cli: its lib/python3/dist-packages,
    where a nightly or self-built install keeps the bindings. A directory is
    used only when it holds pcbnew.py.
    """
    guesses = []
    explicit = os.environ.get("KICAD_PCBNEW_PATH")
    if explicit:
        guesses.append(Path(explicit).expanduser())
    cli = _kicad_cli() if kicad_cli is None else kicad_cli
    if cli is not None:
        guesses.append(cli.parent.parent / "lib" / "python3" / "dist-packages")
    for guess in guesses:
        try:
            if (guess / "pcbnew.py").is_file():
                return guess
        except OSError:
            continue
    return None


def kicad_python_candidates(kicad_cli=None):
    """(source, path) pairs of interpreters that may import pcbnew, best first.

    1. `KICAD_PYTHON`: an interpreter the user knows can import pcbnew, for
       example a virtual environment with the kicad-python package.
    2. The Python bundled with the KiCad install that provides kicad-cli.
    3. `/usr/bin/python3`, then `python3` found on PATH.
    """
    from shutil import which
    cli = _kicad_cli() if kicad_cli is None else kicad_cli
    found, seen = [], set()

    def add(source, path):
        if not path:
            return
        path = str(Path(path).expanduser())
        try:
            if Path(path).is_file() and path not in seen:
                seen.add(path)
                found.append((source, path))
        except OSError:
            pass

    add("KICAD_PYTHON", os.environ.get("KICAD_PYTHON"))
    if cli is not None:
        folders = [cli.parent]
        if sys.platform == "darwin":
            folders.append(cli.parent.parent / "Frameworks" / "Python.framework"
                           / "Versions" / "Current" / "bin")
        for folder in folders:
            for name in ("python3", "python.exe", "pythonw.exe", "python"):
                add("bundled with kicad-cli", folder / name)
    add("system", "/usr/bin/python3")
    add("on PATH", which("python3"))
    return found


def _version_warning(pcbnew_version):
    """A warning when the bindings and kicad-cli come from different KiCad
    versions, so the geometry may not describe the board the DRC run used."""
    if not pcbnew_version:
        return None
    try:
        code, out, _err = _run(["kicad-cli", "version"], timeout=30)
    except Exception:
        return None
    theirs = VERSION_RE.search(out) if code == 0 else None
    mine = VERSION_RE.search(str(pcbnew_version))
    if not theirs or not mine:
        return None
    if (mine.group(1), mine.group(2)) == (theirs.group(1), theirs.group(2)):
        return None
    return (f"geometry comes from pcbnew {mine.group(0)} but kicad-cli is {theirs.group(0)}: "
            "the counts may describe a different KiCad build than the DRC run")


def board_geometry(pcb, pythons=None, bindings=None):
    """Board counts read through the KiCad Python bindings (pcbnew).

    Without `pythons`, the interpreters come from `kicad_python_candidates`.
    `bindings` is a directory holding pcbnew.py, passed to the probe as an
    explicit last import path; it comes from `pcbnew_bindings_dir` when not
    given, and an empty string means none.

    The probe text is passed on the interpreter's command line in isolated mode
    (`-I`: no PYTHON* variables, no user site-packages, no working or script
    directory on the import path). No script file is written, so no other user
    can pre-create or swap the file that runs.
    """
    interpreters = [(None, str(p)) for p in pythons] if pythons is not None \
        else kicad_python_candidates()
    bindings_dir = pcbnew_bindings_dir() if bindings is None else (bindings or None)
    attempts = []
    for source, python in interpreters:
        try:
            code, stdout, stderr = _run(
                [python, "-I", "-c", PCBNEW_PROBE, str(pcb), str(bindings_dir or "")], timeout=120)
            if code == 0:
                result = json.loads(stdout.strip().splitlines()[-1])
                result["pcbnew_python"] = python
                result["pcbnew_python_source"] = source or "given"
                if attempts:
                    result["earlier_attempts"] = attempts
                if bindings_dir:
                    result["pcbnew_bindings_dir"] = str(bindings_dir)
                warning = _version_warning(result.get("pcbnew_version"))
                if warning:
                    result["version_warning"] = warning
                return result
            attempts.append({"python": python, "exit_code": code, "stderr": stderr.strip()[-300:]})
        except Exception as exc:  # interpreter missing, timed out, or output was not JSON
            attempts.append({"python": python, "error": f"{type(exc).__name__}: {exc}"[:300]})
    result = {
        "error": "pcbnew probe unavailable (need a Python with KiCad bindings)",
        "attempts": attempts,
    }
    if not interpreters:
        result["hint"] = "no Python interpreter was found on this machine"
    elif any("No module named" in a.get("stderr", "") + a.get("error", "") for a in attempts):
        result["hint"] = (
            "Each interpreter ran in isolated mode (-I), which ignores PYTHONPATH and the user "
            "site directory. To use a pcbnew installed elsewhere, set KICAD_PYTHON to an "
            "interpreter that can import it, or KICAD_PCBNEW_PATH to the directory holding pcbnew.py."
        )
    return result


PCBNEW_LAYER_PROBE = r'''
import json, sys
if len(sys.argv) > 3 and sys.argv[3]:
    sys.path.append(sys.argv[3])
import pcbnew
b = pcbnew.LoadBoard(sys.argv[1])
refs = set(json.loads(sys.argv[2]))
def mm(v):
    return round(v / 1e6, 4)
attrs = {pcbnew.PAD_ATTRIB_PTH: "thru_hole", pcbnew.PAD_ATTRIB_NPTH: "np_thru_hole", pcbnew.PAD_ATTRIB_SMD: "smd"}
pads, wanted_pads, yards, yard_errors = [], [], {}, {}
for fp in b.GetFootprints():
    ref = fp.GetReference()
    side = "back" if fp.GetLayer() == pcbnew.B_Cu else "front"
    for pad in fp.Pads():
        try:
            # KiCad 9 takes a layer and a pad stack can differ per side; KiCad
            # 8 has no argument.
            size = pad.GetSize(pcbnew.B_Cu if side == "back" else pcbnew.F_Cu)
        except Exception:
            size = pad.GetSize()
        layer = None
        if pad.IsOnLayer(pcbnew.F_Cu) and not pad.IsOnLayer(pcbnew.B_Cu):
            layer = "F.Cu"
        elif pad.IsOnLayer(pcbnew.B_Cu) and not pad.IsOnLayer(pcbnew.F_Cu):
            layer = "B.Cu"
        pads.append({
            "ref": ref, "pad": pad.GetNumber(), "side": side,
            "x": mm(pad.GetPosition().x), "y": mm(pad.GetPosition().y),
            "w": mm(size.x), "h": mm(size.y), "rot": pad.GetOrientationDegrees(),
            "attr": attrs.get(pad.GetAttribute(), "other"), "layer": layer,
        })
        if ref in refs:
            wanted_pads.append((ref, pad))
    if ref in refs:
        yard = pcbnew.B_CrtYd if fp.GetLayer() == pcbnew.B_Cu else pcbnew.F_CrtYd
        try:
            poly = fp.GetCourtyard(yard)
            if poly is not None and poly.OutlineCount() > 0:
                yards[ref] = poly
            else:
                yard_errors[ref] = "the footprint has no courtyard shape"
        except Exception as exc:
            yard_errors[ref] = str(exc)[:200]
vias = []
for t in b.GetTracks():
    if isinstance(t, pcbnew.PCB_VIA):
        sides = []
        if t.TopLayer() == pcbnew.F_Cu:
            sides.append("front")
        if t.BottomLayer() == pcbnew.B_Cu:
            sides.append("back")
        point = t.GetPosition()
        x, y = mm(point.x), mm(point.y)
        vias.append({
            "x": x, "y": y, "drill": mm(t.GetDrill()),
            "mask_sides": sides,
            "inside": sorted(ref for ref, poly in yards.items() if poly.Contains(point)),
            "in_pads": sorted({ref for ref, pad in wanted_pads if pad.HitTest(point)}),
        })
print(json.dumps({"pads": pads, "vias": vias, "courtyard_errors": yard_errors}))
'''


def board_layer_data(pcb, refs=(), pythons=None, bindings=None):
    """Pads, vias and courtyards of the board, read through the pcbnew API.

    Runs the probe the same isolated way as `board_geometry`, chooses the
    interpreters and the bindings directory the same way, and reports each
    interpreter tried when none of them has the KiCad bindings."""
    attempts = []
    wanted = sorted({str(r) for r in refs})
    interpreters = [(None, str(p)) for p in pythons] if pythons is not None \
        else kicad_python_candidates()
    bindings_dir = pcbnew_bindings_dir() if bindings is None else (bindings or None)
    for source, python in interpreters:
        try:
            code, stdout, stderr = _run(
                [python, "-I", "-c", PCBNEW_LAYER_PROBE, str(pcb), json.dumps(wanted),
                 str(bindings_dir or "")], timeout=120)
            if code == 0:
                result = json.loads(stdout.strip().splitlines()[-1])
                result["pcbnew_python"] = python
                result["pcbnew_python_source"] = source or "given"
                return result
            attempts.append({"python": python, "exit_code": code, "stderr": stderr.strip()[-300:]})
        except Exception as exc:  # interpreter missing, timed out, or output was not JSON
            attempts.append({"python": python, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return {
        "error": "board pad and via data unavailable (need a Python with KiCad bindings)",
        "attempts": attempts,
    }


def verify_board(path, record=True):
    pcb = _find_design_file(path, ".kicad_pcb")
    out = pcb.parent / "output" / "hardware-design-drc.json"
    out.parent.mkdir(exist_ok=True)
    code, stdout, stderr = _run([
        "kicad-cli", "pcb", "drc", "--format", "json", "--severity-all",
        "--schematic-parity", "--output", str(out), str(pcb),
    ], cwd=pcb.parent)
    report = json.loads(out.read_text()) if out.exists() else {}
    violations = report.get("violations", [])
    unconnected = report.get("unconnected_items", [])
    parity = report.get("schematic_parity", [])
    result = {
        "file": str(pcb),
        "exit_code": code,
        "violations": len(violations),
        "unconnected_items": len(unconnected),
        "schematic_parity_issues": len(parity),
        "violations_by_type": _count_by(violations, "type"),
        "parity_by_type": _count_by(parity, "type"),
        "geometry": board_geometry(pcb),
        "report": str(out),
        "stderr": stderr.strip()[-500:] if code else "",
    }
    result["pass"] = code == 0 and not violations and not unconnected and not parity
    if result["pass"] and record:
        record_gate(pcb, {"violations": 0, "unconnected_items": 0, "schematic_parity_issues": 0})
        result["gate_recorded"] = True
    return result


PLACEHOLDER_RE = re.compile(r"\b(TBD|TBC|PLACEHOLDER)\b", re.I)


def _audit_package_layers(fab, files, exclude_refs, pin_in_paste_refs, no_paste_refs, board):
    """Drill, paste and mask measurements for a fab directory."""
    info, data = {"file": None}, None
    try:
        board_file = Path(board).expanduser() if board else None
        if board_file is not None and board_file.is_dir():
            board_file = _find_design_file(board_file, ".kicad_pcb")
        elif board_file is None:
            board_file = _find_design_file(fab.parent, ".kicad_pcb")
        if board_file is not None:
            board_file = board_file.resolve()
            info["file"] = str(board_file)
            if board_file.is_file():
                refs = sorted(set(exclude_refs) | set(pin_in_paste_refs) | set(no_paste_refs))
                data = board_layer_data(board_file, refs)
                if "error" in data:
                    info["error"] = data["error"]
                    data = None
                try:
                    newest_output = max((fab / name).stat().st_mtime for name in files)
                    if board_file.stat().st_mtime > newest_output + 1e-6:
                        info["warning"] = "the board file is newer than every fabrication output"
                except OSError:
                    pass
            else:
                info["error"] = "the board file does not exist"
    except (FileNotFoundError, OSError) as exc:
        info["error"] = f"board file not found ({exc})"
    audit = fab_layers.audit_layers(fab, files, exclude_refs, pin_in_paste_refs, no_paste_refs, data)
    layers = {key: value for key, value in audit.items() if key != "problems"}
    return layers, audit["problems"], info


def verify_package(path, exclude_refs=(), pin_in_paste_refs=(), board=None, no_paste_refs=()):
    fab = Path(path).expanduser().resolve()
    if fab.is_file() and fab.suffix == ".zip":
        zips = [fab]
        fab = fab.parent
    else:
        zips = sorted(fab.glob("*.zip"))
    required = ["README.md"]
    files = {p.name for p in fab.iterdir() if p.is_file()}
    gerbers = [f for f in files if f.endswith(".gbr")]
    drills = [f for f in files if f.endswith(".drl")]
    boms = [f for f in files if "bom" in f.lower() and f.endswith(".csv")]
    cpls = [f for f in files if "cpl" in f.lower() and f.endswith(".csv")]
    problems = []
    for name in required:
        if name not in files:
            problems.append(f"missing {name}")
    if not gerbers:
        problems.append("no Gerbers")
    if not drills:
        problems.append("no drill files")
    if not boms:
        problems.append("no BOM CSV")
    if not cpls:
        problems.append("no CPL CSV")

    excluded = set(exclude_refs) | {f"MH{i}" for i in range(1, 17)} | {f"FID{i}" for i in range(1, 17)}
    bom_refs = set()
    for name in boms + cpls:
        text = (fab / name).read_text(errors="replace")
        hits = sorted(r for r in excluded if re.search(rf"(?<![A-Z0-9]){re.escape(r)}(?![A-Z0-9])", text))
        if hits and ("cpl" in name.lower() or "pcbway" in name.lower()):
            problems.append(f"{name}: excluded refs present {hits}")
        if PLACEHOLDER_RE.search(text):
            problems.append(f"{name}: placeholder text found")
        if "cpl" in name.lower():
            for line in text.splitlines()[1:]:
                if line.strip():
                    bom_refs.add(line.split(",")[0].strip())

    zip_result = None
    if zips:
        zp = zips[-1]
        with zipfile.ZipFile(zp) as z:
            names = {n for n in z.namelist() if not n.endswith("/")}
            mismatches = []
            for p in fab.iterdir():
                if p.is_file() and p.suffix != ".zip":
                    if p.name not in names:
                        mismatches.append(f"{p.name} missing from zip")
                    elif hashlib.sha256(p.read_bytes()).digest() != hashlib.sha256(z.read(p.name)).digest():
                        mismatches.append(f"{p.name} differs from zip")
            zip_result = {"zip": str(zp), "members": len(names), "mismatches": mismatches}
            if mismatches:
                problems.append("zip does not match fab directory")
    else:
        problems.append("no package zip found")

    layers, layer_problems, board_info = _audit_package_layers(
        fab, files, exclude_refs, pin_in_paste_refs, no_paste_refs, board)
    problems.extend(layer_problems)

    return {
        "directory": str(fab),
        "gerbers": len(gerbers),
        "drill_files": len(drills),
        "bom_files": boms,
        "cpl_files": cpls,
        "cpl_rows": len(bom_refs),
        "zip": zip_result,
        "layers": layers,
        "board": board_info,
        # False when a file or check could not be done; see layers.not_checked.
        "complete": not layers["not_checked"],
        "problems": problems,
        "pass": not problems,
    }


def kicad_verify(args, **kwargs) -> str:
    try:
        mode = args.get("mode")
        path = args.get("path", "")
        if mode == "schematic":
            result = verify_schematic(path)
        elif mode == "board":
            result = verify_board(path, record=args.get("record_gate", True))
        elif mode == "package":
            result = verify_package(
                path,
                args.get("exclude_refs") or [],
                args.get("pin_in_paste_refs") or [],
                args.get("board") or None,
                args.get("no_paste_refs") or [],
            )
        else:
            result = {"error": "mode must be schematic, board or package"}
        return json.dumps({"success": True, "mode": mode, "result": result}, default=str)
    except Exception as exc:  # never raise into the agent loop
        return json.dumps({"success": False, "error": str(exc)})


def _board_from_command(command, workdir=None):
    match = re.search(r"([\w./~:-]+\.kicad_pcb)", command)
    if not match:
        return None
    raw = match.group(1)
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path(workdir or os.getcwd()) / p
    return p.resolve()


def pre_tool_call(tool_name, args, task_id="", **kwargs):
    """Require a fresh DRC+parity pass (or human approval) before fab exports."""
    if tool_name != "terminal":
        return None
    if os.environ.get("KICAD_SKIP_RELEASE_GATE"):
        return None
    command = (args or {}).get("command", "")
    if not FAB_EXPORT_RE.search(command):
        return None
    board = _board_from_command(command, (args or {}).get("workdir"))
    if board is not None:
        fresh, _info = gate_is_fresh(board)
        if fresh:
            return None
    return {
        "action": "approve",
        "message": (
            "Fabrication export requested without a fresh recorded DRC + schematic-parity pass. "
            "Re-fill zones and run `kicad_verify(mode='board', path=<project>)` (or "
            "`kicad-cli pcb drc --schematic-parity`) first; export only if it is clean. "
            "Approve only if you have verified this manually."
        ),
        "rule_key": "hardware-design:fab-export",
    }


def post_tool_call(tool_name, args, result, task_id="", **kwargs):
    """Record clean DRC+parity runs so the export gate can trust them."""
    if tool_name != "terminal":
        return
    command = (args or {}).get("command", "")
    if not DRC_RE.search(command) or "--schematic-parity" not in command:
        return
    text = result or ""
    if not all(s in text for s in (
        "Found 0 violations", "Found 0 unconnected items", "Found 0 schematic parity issues",
    )):
        return
    board = _board_from_command(command, (args or {}).get("workdir"))
    if board is not None and board.exists():
        record_gate(board, {"violations": 0, "unconnected_items": 0, "schematic_parity_issues": 0})
