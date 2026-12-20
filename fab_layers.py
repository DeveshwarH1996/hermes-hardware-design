"""Layer-level checks for the package audit.

The audit parses the fabrication outputs themselves: Excellon drill files and
Gerber paste and solder-mask layers. Positions in those files are compared
with the board through the pcbnew probe, so the geometric checks are skipped,
and reported as skipped, when the board cannot be read.

Three lists keep the result honest:

- `problems`: the package breaks a rule the caller asked for.
- `warnings`: measurements worth a look that may also be a deliberate choice.
- `not_checked`: files or checks that could not be done, each with its reason.
  A file this parser does not understand is never counted as a defect.

Nothing here modifies a file.
"""

import math
import re
from pathlib import Path

DRILL_TOOL_RE = re.compile(r"^T0*(\d+)(?:[FS][^C]*)?C([\d.]+)")
DRILL_SELECT_RE = re.compile(r"^T0*(\d+)$")
DRILL_COORDINATE_RE = re.compile(r"^(?:X(-?[\d.]+))?(?:Y(-?[\d.]+))?(?:G85X(-?[\d.]+)Y(-?[\d.]+))?")
DRILL_SLOT_RE = re.compile(r"^G85X(-?[\d.]+)Y(-?[\d.]+)")
DRILL_FUNCTION_RE = re.compile(r"TA\.AperFunction,(Plated|NonPlated),(?:PTH|NPTH),([A-Za-z]+)")
DRILL_PLATING_RE = re.compile(r"TF\.FileFunction,(Plated|NonPlated|MixedPlating)")
DRILL_COMMAND_RE = re.compile(r"^(?:M(?:02|30|48|71|72|95|97|98)|G(?:05|90|93))")
GERBER_FUNCTION_RE = re.compile(r"%TF\.FileFunction,([A-Za-z]+)(?:,([A-Za-z]+))?\*%")
GERBER_FORMAT_RE = re.compile(r"%FS([LT]?)([AI])X(\d)(\d)Y(\d)(\d)\*%")
GERBER_APERTURE_RE = re.compile(r"%ADD(\d+)([A-Za-z_.$][\w.$]*)(?:,([^*]*))?\*%")
GERBER_OPERATION_RE = re.compile(
    r"^(?:G0?[1-4]?)?(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0*(\d+)$")
GERBER_SELECT_RE = re.compile(r"^(?:G0?54)?D(\d+)$")

POSITION_TOLERANCE_MM = 0.05


def _scaled_number(raw, scale, mode, int_digits, dec_digits):
    """Turn one coordinate into millimetres. `mode` is "decimal", "leading" or
    "trailing" (zeros omitted on that side)."""
    negative = raw.startswith("-")
    digits = raw.lstrip("-")
    if mode == "decimal":
        value = float(digits)
    else:
        total = int_digits + dec_digits
        if len(digits) > total:
            raise ValueError(f"coordinate {raw} is longer than its format")
        if mode == "leading":
            value = int(digits) / 10 ** dec_digits
        else:
            value = int(digits.ljust(total, "0")) / 10 ** dec_digits
    value *= scale
    return -value if negative else value


def _plating_of(match):
    return None if match is None or match.group(1) == "MixedPlating" else match.group(1) == "Plated"


def parse_drill(text):
    """Summarise one Excellon drill file.

    Every tool carries its own plating when the file marks it; otherwise the
    file's own marking is used. A file with a line this parser does not
    understand is reported as not parsed instead of counted partially.
    """
    lines = [line.strip() for line in text.splitlines()]
    header, body, ended = [], [], None
    for line in lines:
        if ended is None:
            if line in ("%", "M95"):
                ended = line
                continue
            header.append(line)
        else:
            body.append(line)
    head = "\n".join(header)
    if ended is None:
        return {"parsed": False, "reason": "the header is never ended (no line with % or M95)"}
    fmt = re.search(r"FORMAT=\{([^}]*)\}", head, re.I)
    fmt_text = fmt.group(1).lower() if fmt else ""
    if "metric" in fmt_text or re.search(r"(?im)^METRIC", head):
        scale = 1.0
    elif "inch" in fmt_text or re.search(r"(?im)^INCH", head):
        scale = 25.4
    else:
        return {"parsed": False, "reason": "the header does not say whether units are mm or inch"}
    has_decimal = any(DRILL_COORDINATE_RE.match(line) and "." in line for line in body)
    old_format = re.search(r"FILE_FORMAT=(\d+):(\d+)", head, re.I)
    if "decimal" in fmt_text or has_decimal:
        mode = "decimal"
    elif "leading" in fmt_text:
        mode = "leading"
    elif "trailing" in fmt_text:
        mode = "trailing"
    else:
        return {"parsed": False, "reason": "coordinates have no decimal point and the header does not say which zeros are omitted"}
    if mode != "decimal" and old_format is None:
        return {"parsed": False, "reason": "coordinates omit zeros but the header does not state how many digits they have"}

    file_plating = _plating_of(DRILL_PLATING_RE.search(head))
    tools, order, pending = {}, [], None
    for line in header:
        attr = DRILL_FUNCTION_RE.search(line)
        if attr:
            pending = {"plated": attr.group(1) == "Plated", "function": attr.group(2)}
            continue
        tool = DRILL_TOOL_RE.match(line)
        if tool:
            try:
                diameter = round(float(tool.group(2)) * scale, 4)
            except ValueError:
                return {"parsed": False, "reason": f"tool size {tool.group(2)!r} is not a number"}
            number = int(tool.group(1))
            tools[number] = {"tool": number, "diameter_mm": diameter, "function": None,
                             "plated": file_plating, "hits": 0, "slots": 0}
            order.append(number)
            if pending:
                tools[number].update(pending)
                pending = None
    if not tools:
        return {"parsed": False, "reason": "no drill tool (T<number>C<size>) is defined in the header"}

    # Only used when zeros are omitted; decimal coordinates carry their point.
    if old_format:
        int_digits, dec_digits = int(old_format.group(1)), int(old_format.group(2))
    else:
        int_digits = dec_digits = 0
    current, holes, slots, x, y = None, 0, 0, None, None
    unknown = []
    for line in body:
        if not line or line[0] == ";" or line in ("%", "M95"):
            continue
        select = DRILL_SELECT_RE.match(line)
        if select:
            current = tools.get(int(select.group(1)))
            continue
        if DRILL_COMMAND_RE.match(line) or line.startswith(("G00", "G01")):
            continue
        if line in ("M15", "M16", "M17", "M18"):
            # Route mode: the tool goes down at the start of each routed slot.
            if line == "M15" and current is not None:
                current["slots"] += 1
                slots += 1
            continue
        slot = DRILL_SLOT_RE.match(line)
        hit = None if slot else DRILL_COORDINATE_RE.match(line)
        if hit and not (hit.group(1) or hit.group(2)):
            unknown.append(line)
            continue
        if hit or slot:
            try:
                if slot:
                    x, y = (_scaled_number(slot.group(1), scale, mode, int_digits, dec_digits),
                            _scaled_number(slot.group(2), scale, mode, int_digits, dec_digits))
                else:
                    if hit.group(1) is not None:
                        x = _scaled_number(hit.group(1), scale, mode, int_digits, dec_digits)
                    if hit.group(2) is not None:
                        y = _scaled_number(hit.group(2), scale, mode, int_digits, dec_digits)
            except ValueError as exc:
                return {"parsed": False, "reason": str(exc)}
            if current is None:
                unknown.append(line)
                continue
            if slot or hit.group(3):
                current["slots"] += 1
                slots += 1
            else:
                current["hits"] += 1
                holes += 1
    if unknown:
        return {"parsed": False, "reason": f"{len(unknown)} body line(s) were not understood, first: {unknown[0]!r}"}
    return {
        "parsed": True,
        "units": "mm" if scale == 1.0 else "inch",
        "plated": file_plating,
        "holes": holes,
        "slots": slots,
        "tools": [tools[n] for n in order],
    }


def _aperture_size(shape, params, scale):
    """[width, height] in mm for the apertures KiCad emits, else None.

    KiCad's RoundRect macro takes the corner radius first and then the X and Y
    of its four corners, so its extent is twice the largest coordinate plus the
    radius on each axis. Other macros are left unmeasured rather than guessed.
    """
    try:
        nums = [float(p) * scale for p in params if p != ""]
    except ValueError:
        return None
    if shape == "C" and len(nums) >= 1:
        return [nums[0], nums[0]]
    if shape in ("R", "O") and len(nums) >= 2:
        return [nums[0], nums[1]]
    if shape == "P" and len(nums) >= 1:
        return [nums[0], nums[0]]
    if shape == "RoundRect" and len(nums) >= 9:
        radius = nums[0]
        xs, ys = nums[1:9:2], nums[2:9:2]
        return [round(2 * (max(map(abs, xs)) + radius), 4), round(2 * (max(map(abs, ys)) + radius), 4)]
    return None


def parse_gerber(text):
    """Summarise one Gerber layer: file function, apertures and flashes."""
    text = text.replace("\r", "")
    function = GERBER_FUNCTION_RE.search(text)
    kind, side = (function.group(1).lower(), (function.group(2) or "").lower()) if function else ("", "")

    def failure(reason):
        # The file function is kept even on failure, so a layer can still be
        # recognised as paste or mask and be reported as not checked.
        return {"parsed": False, "reason": reason, "file_function": kind, "side": side}

    if "%MOMM" in text:
        units, scale = "mm", 1.0
    elif "%MOIN" in text:
        units, scale = "inch", 25.4
    else:
        return failure("the file does not declare its units (%MOMM or %MOIN)")
    fmt = GERBER_FORMAT_RE.search(text)
    if fmt and fmt.group(2) == "I":
        return failure("incremental coordinates (%FSAI) are not supported")
    apertures = {}
    for match in GERBER_APERTURE_RE.finditer(text):
        dcode, shape = int(match.group(1)), match.group(2)
        params = (match.group(3) or "").split("X")
        apertures[dcode] = {"shape": shape, "size_mm": _aperture_size(shape, params, scale)}

    def coordinate(raw):
        if fmt is None:
            if "." not in raw:
                raise ValueError(f"coordinate {raw} has no decimal point and the file has no %FS format")
            return float(raw) * scale
        mode = "leading" if fmt.group(1) in ("", "L") else "trailing"
        return _scaled_number(raw, scale, mode, int(fmt.group(3)), int(fmt.group(4)))

    flashes, draws, current, polarity = [], 0, None, "D"
    x = y = 0.0
    try:
        # Extended blocks (%...%) can span lines and end right before the next
        # data statement, so walk the file block by block instead of splitting
        # on "*" alone. Polarity is modal: LPC lasts until the next LPD.
        for token in re.finditer(r"%[^%]*%|[^%]+", text, re.S):
            chunk = token.group(0)
            if chunk.startswith("%") and chunk.endswith("%") and len(chunk) >= 2:
                name = chunk.strip("%").rstrip("*")
                if name == "LPC":
                    polarity = "C"
                elif name == "LPD":
                    polarity = "D"
                continue
            for statement in chunk.split("*"):
                s = statement.strip()
                if not s:
                    continue
                select = GERBER_SELECT_RE.match(s)
                if select and int(select.group(1)) >= 10:
                    current = int(select.group(1))
                    continue
                op = GERBER_OPERATION_RE.match(s)
                if not op:
                    continue
                if op.group(1) is not None:
                    x = coordinate(op.group(1))
                if op.group(2) is not None:
                    y = coordinate(op.group(2))
                code = int(op.group(5))
                if code == 3:
                    flashes.append({"aperture": current, "x": round(x, 4), "y": round(y, 4),
                                     "clear": polarity == "C"})
                elif code == 1:
                    draws += 1
    except ValueError as exc:
        return failure(str(exc))
    unsupported = [label for label, found in (
        ("step and repeat (%SR)", "%SR" in text),
        ("block apertures (%AB)", "%AB" in text),
        ("regions (G36)", bool(re.search(r"(?m)^G0?36\b", text))),
    ) if found]
    return {
        "parsed": True,
        "units": units,
        "file_function": kind,
        "side": side,
        "apertures": apertures,
        "flashes": flashes,
        "draws": draws,
        "unsupported": unsupported,
    }


def layer_role(name, parsed):
    """`paste_front`, `paste_back`, `mask_front` or `mask_back` for a file that
    is a paste or solder-mask layer, else None."""
    kind = (parsed.get("file_function") or "").lower()
    side = (parsed.get("side") or "").lower()
    low = name.lower().replace("-", "_")
    if kind in ("paste", "soldermask"):
        if side in ("top", "front"):
            return f"{'paste' if kind == 'paste' else 'mask'}_front"
        if side in ("bot", "back", "bottom"):
            return f"{'paste' if kind == 'paste' else 'mask'}_back"
        return None
    for role, tag in (("paste_front", "_f_paste"), ("paste_back", "_b_paste"),
                      ("mask_front", "_f_mask"), ("mask_back", "_b_mask")):
        if tag in low:
            return role
    for role, suffix in (("paste_front", ".gtp"), ("paste_back", ".gbp"),
                         ("mask_front", ".gts"), ("mask_back", ".gbs")):
        if low.endswith(suffix):
            return role
    return None


def _looks_like_layer(name):
    """True for a file name that reads like a paste or solder-mask layer."""
    return layer_role(name, {"file_function": "", "side": ""}) is not None


def _pad_rect(pad):
    """Bounding rectangle of a pad at any rotation."""
    angle = float(pad.get("rot") or 0) * math.pi / 180
    w, h = float(pad["w"]), float(pad["h"])
    half_w = round((abs(w * math.cos(angle)) + abs(h * math.sin(angle))) / 2, 4)
    half_h = round((abs(w * math.sin(angle)) + abs(h * math.cos(angle))) / 2, 4)
    return {"x1": pad["x"] - half_w, "y1": pad["y"] - half_h, "x2": pad["x"] + half_w, "y2": pad["y"] + half_h}


def _aperture_rect(flash, aperture, sign):
    """Rectangle a flash covers on the board, or a point when its aperture has
    no known size."""
    width, height = ((aperture or {}).get("size_mm") or [0.0, 0.0])
    x, y = flash["x"], sign * flash["y"]
    return {"x1": x - width / 2, "y1": y - height / 2, "x2": x + width / 2, "y2": y + height / 2}


def _overlaps(a, b):
    pad = POSITION_TOLERANCE_MM
    return (a["x1"] - pad < b["x2"] and b["x1"] - pad < a["x2"]
            and a["y1"] - pad < b["y2"] and b["y1"] - pad < a["y2"])


def _y_sign(layers, points):
    """KiCad writes fabrication files with Y negated. Count the apertures that
    line up with board positions under each sign and return the sign with more
    matches, the matched count and the total count."""
    best, best_count, total = -1, 0, 0
    for sign in (-1, 1):
        count = 0
        for layer in layers.values():
            for flash in layer["flashes"]:
                if flash["clear"]:
                    continue
                total += 1
                if any(abs(flash["x"] - px) <= POSITION_TOLERANCE_MM
                       and abs(flash["y"] - sign * py) <= POSITION_TOLERANCE_MM for px, py in points):
                    count += 1
        if count > best_count:
            best, best_count = sign, count
    return best, best_count, total // 2


def _pad_names(pads, ref, indexes):
    """A name for each pad of a footprint: its number, or its position in the
    board data when several pads share a number or have none."""
    counts = {}
    for pad in pads:
        if pad["ref"] == ref and pad.get("pad"):
            counts[pad["pad"]] = counts.get(pad["pad"], 0) + 1
    names = []
    for index in indexes:
        pad = pads[index]
        number = pad.get("pad")
        names.append(f"pad {number}" if number and counts.get(number) == 1 else f"pad at position {index}")
    return names


def audit_layers(fab, names, exclude_refs=(), pin_in_paste_refs=(), no_paste_refs=(), board=None):
    """Drill, paste and mask measurements for the files in a fab directory.

    `board` is the pcbnew layer data of the board the outputs came from: pads,
    vias and courtyards. Without it the geometric checks are skipped.

    `no_paste_refs` and `pin_in_paste_refs` are rules the caller asks for, so
    breaking them is a problem. Paste or exposed vias under a module listed in
    `exclude_refs` is reported as a warning, because the owner may want it.
    """
    fab = Path(fab)
    problems, warnings, notes, not_checked = [], [], [], []
    drills, layers = [], {}
    for name in sorted(n for n in names if n.lower().endswith(".drl")):
        try:
            parsed = parse_drill((fab / name).read_text(errors="replace"))
        except OSError as exc:
            not_checked.append({"file": name, "check": "drill file", "reason": f"could not be read ({exc})"})
            continue
        if not parsed["parsed"]:
            not_checked.append({"file": name, "check": "drill file", "reason": parsed["reason"]})
            continue
        entry = {"file": name}
        entry.update({key: parsed[key] for key in ("units", "plated", "holes", "slots", "tools")})
        drills.append(entry)
        name_non_plated = "npth" in name.lower()
        if parsed["plated"] is True and name_non_plated:
            notes.append(f"{name}: the file name says non-plated but the header says plated")
        if parsed["plated"] is False and "pth" in name.lower() and not name_non_plated:
            notes.append(f"{name}: the header says non-plated but the file name does not")

    vias = (board or {}).get("vias") or []
    pads = (board or {}).get("pads") or []
    plated_tools = [t for d in drills for t in d["tools"] if t.get("plated") is True]
    non_plated_tools = [t for d in drills for t in d["tools"] if t.get("plated") is False]
    via_tools = [t for t in plated_tools if (t.get("function") or "").lower() == "viadrill"]
    if plated_tools and not via_tools:
        notes.append("drill files do not mark which tools drill vias, so every plated tool size is listed")
    drill_summary = {
        "files": [{k: d[k] for k in ("file", "units", "plated", "holes", "slots")} for d in drills],
        "holes_plated": sum(t["hits"] for t in plated_tools),
        "holes_non_plated": sum(t["hits"] for t in non_plated_tools),
        "holes_plating_unknown": sum(t["hits"] for d in drills for t in d["tools"] if t.get("plated") is None),
        "via_drill_sizes_mm": sorted({t["diameter_mm"] for t in (via_tools or plated_tools)}),
        "smallest_plated_hole_mm": min((t["diameter_mm"] for t in plated_tools), default=None),
        "smallest_non_plated_hole_mm": min((t["diameter_mm"] for t in non_plated_tools), default=None),
    }
    if vias and plated_tools:
        for size in sorted({v["drill"] for v in vias}):
            if not any(abs(t["diameter_mm"] - size) < 0.011 for t in plated_tools):
                problems.append(f"board has vias drilled {size:g} mm but no plated drill tool of that size")
    elif vias:
        notes.append("no drill tool is marked plated, so the board's via drill sizes were not compared with the drill files")

    for name in sorted(n for n in names if n.lower().endswith((".gbr", ".gtp", ".gbp", ".gts", ".gbs"))):
        try:
            parsed = parse_gerber((fab / name).read_text(errors="replace"))
        except OSError as exc:
            if _looks_like_layer(name):
                not_checked.append({"file": name, "check": "paste or mask layer",
                                    "reason": f"could not be read ({exc})"})
            continue
        if not parsed["parsed"]:
            role = layer_role(name, parsed)
            if role or _looks_like_layer(name):
                not_checked.append({"file": name, "check": "paste or mask layer", "reason": parsed["reason"],
                                    "role": role})
            continue
        role = layer_role(name, parsed)
        if role:
            layers[role] = {"file": name, "flashes": parsed["flashes"], "apertures": parsed["apertures"],
                             "draws": parsed["draws"], "unsupported": parsed["unsupported"]}

    # How much the audit can say about paste on each side: "checked" (the layer
    # was read), "present" (a file for that side exists but could not be read or
    # uses constructs the parser does not measure) or "absent".
    paste_state, paste_reason = {}, {}
    for side in ("front", "back"):
        layer = layers.get(f"paste_{side}")
        if layer is None:
            paste_state[side] = "absent"
        elif layer["unsupported"]:
            paste_state[side] = "present"
            paste_reason[side] = f"{layer['file']} uses {', '.join(layer['unsupported'])}"
        else:
            paste_state[side] = "checked"
    for entry in not_checked:
        name_role = entry.get("role") or layer_role(entry.get("file") or "", {"file_function": "", "side": ""})
        if name_role and name_role.startswith("paste"):
            side = name_role.split("_")[1]
            paste_state[side] = "present"
            paste_reason[side] = f"{entry['file']} could not be read: {entry['reason']}"

    def unchecked(kind, ref, side):
        if paste_state.get(side) == "present":
            entry = {"check": f"{kind} {ref} on the {side} side", "reason": paste_reason[side]}
            if entry not in not_checked:
                not_checked.append(entry)

    def layer_summary(layer):
        sizes = [min(a["size_mm"]) for f in layer["flashes"] if not f["clear"]
                 for a in [layer["apertures"].get(f["aperture"])] if a and a["size_mm"]]
        return {"file": layer["file"],
                "apertures": len(layer["apertures"]),
                "apertures_with_unknown_size": sum(1 for a in layer["apertures"].values() if not a["size_mm"]),
                "flashes": sum(1 for f in layer["flashes"] if not f["clear"]),
                "smallest_aperture_mm": min(sizes, default=None),
                "draws": layer["draws"],
                "unsupported": layer["unsupported"]}

    geometric = {"checked": False}
    if not pads and not vias:
        reason = "board data unavailable (pass the board file and a Python with pcbnew)"
        notes.append(f"{reason}: paste and mask positions were not compared with the board")
        not_checked.append({"check": "paste and via positions", "reason": reason})
        geometric["reason"] = "board data unavailable"
    elif layers:
        points = [(p["x"], p["y"]) for p in pads] + [(v["x"], v["y"]) for v in vias]
        sign, matched, total = _y_sign(layers, points)
        geometric["apertures_aligned"] = matched
        geometric["apertures_total"] = total
        if not total or matched * 2 < total:
            reason = f"only {matched} of {total} apertures line up with a board position"
            notes.append(f"{reason}, so the positions were not compared")
            not_checked.append({"check": "paste and via positions", "reason": reason})
            geometric["reason"] = "apertures do not line up with board positions"
        else:
            geometric["checked"] = True
            geometric["y_is_negated_in_outputs"] = sign == -1
            paste_hits = {}
            for role, layer in layers.items():
                for item in layer["unsupported"]:
                    notes.append(f"{layer['file']} uses {item}: apertures drawn that way are not measured")
                if not role.startswith("paste"):
                    continue
                if layer["unsupported"]:
                    not_checked.append({"file": layer["file"], "check": "paste positions",
                                        "reason": f"the layer uses {', '.join(layer['unsupported'])}"})
                    continue
                side = role.split("_")[1]
                for flash in layer["flashes"]:
                    if flash["clear"]:
                        continue
                    rect = _aperture_rect(flash, layer["apertures"].get(flash["aperture"]), sign)
                    for index, pad in enumerate(pads):
                        if pad.get("side") == side and pad.get("attr") in ("smd", "thru_hole") \
                                and _overlaps(rect, _pad_rect(pad)):
                            paste_hits.setdefault(pad["ref"], set()).add(index)
            for ref in sorted(set(exclude_refs) | set(no_paste_refs)):
                found = sorted(paste_hits.get(ref, set()))
                if found:
                    text = f"paste aperture under module {ref} on {', '.join(_pad_names(pads, ref, found))}"
                    (problems if ref in set(no_paste_refs) else warnings).append(text)
                else:
                    for pad in pads:
                        if pad["ref"] == ref and pad.get("attr") in ("smd", "thru_hole"):
                            unchecked("paste under module", ref, pad.get("side"))
                if ref in set(no_paste_refs) and not any(pad["ref"] == ref for pad in pads):
                    notes.append(f"{ref} is listed in no_paste_refs but is not on the board")
            for ref in sorted(set(pin_in_paste_refs)):
                checkable = [index for index, pad in enumerate(pads)
                             if pad["ref"] == ref and pad.get("attr") in ("smd", "thru_hole")]
                if not checkable:
                    notes.append(f"{ref} is listed for pin-in-paste but has no pad on the board")
                    continue
                for index in checkable:
                    pad = pads[index]
                    if index in paste_hits.get(ref, set()):
                        continue
                    side = pad.get("side")
                    name = _pad_names(pads, ref, [index])[0]
                    if paste_state.get(side) == "checked":
                        problems.append(f"{layers[f'paste_{side}']['file']}: no paste aperture under "
                                        f"connector {ref} {name}")
                    elif paste_state.get(side) == "present":
                        # A file exists but says nothing the audit trusts, so the
                        # missing paste is not known.
                        unchecked("paste under connector", ref, side)
                    else:
                        problems.append(f"no {side} paste layer in the package: no paste aperture under "
                                        f"connector {ref} {name}")
            exposed = []
            for via in vias:
                sides = []
                for side in via.get("mask_sides") or []:
                    layer = layers.get(f"mask_{side}")
                    if layer is None or layer["unsupported"]:
                        continue
                    if any(not f["clear"] and
                           abs(f["x"] - via["x"]) <= POSITION_TOLERANCE_MM and
                           abs(f["y"] - sign * via["y"]) <= POSITION_TOLERANCE_MM
                           for f in layer["flashes"]):
                        sides.append(side)
                if sides:
                    exposed.append({"x": via["x"], "y": via["y"], "sides": sides,
                                    "inside": via.get("inside") or [], "in_pads": via.get("in_pads") or []})
            for side in ("front", "back"):
                if any(side in (v.get("mask_sides") or []) for v in vias):
                    layer = layers.get(f"mask_{side}")
                    if layer is None:
                        not_checked.append({"check": f"via tenting on the {side} side",
                                            "reason": f"no {side} solder-mask layer in the package"})
                    elif layer["unsupported"]:
                        not_checked.append({"file": layer["file"], "check": f"via tenting on the {side} side",
                                            "reason": f"the layer uses {', '.join(layer['unsupported'])}"})
            for item in exposed:
                for ref in item["inside"]:
                    if ref in set(exclude_refs) | set(no_paste_refs) and ref not in item["in_pads"]:
                        warnings.append(f"exposed via under module {ref} at ({item['x']:g}, {item['y']:g}) mm "
                                        f"on the {', '.join(item['sides'])} side")
            geometric["vias"] = len(vias)
            geometric["vias_exposed"] = len(exposed)
            geometric["vias_exposed_front"] = sum(1 for e in exposed if "front" in e["sides"])
            geometric["vias_exposed_back"] = sum(1 for e in exposed if "back" in e["sides"])
            geometric["exposed_via_positions"] = sorted({f"({e['x']:g}, {e['y']:g})" for e in exposed})[:40]
    else:
        reason = "no paste or solder-mask layer could be read from the package"
        notes.append(f"{reason}, so paste and via positions were not compared")
        not_checked.append({"check": "paste and via positions", "reason": reason})
        geometric["reason"] = "no paste or mask layer"
    for ref, error in ((board or {}).get("courtyard_errors") or {}).items():
        notes.append(f"courtyard of {ref} could not be read: {error}")
        if geometric["checked"] and ref in set(exclude_refs) | set(no_paste_refs):
            not_checked.append({"check": f"exposed vias under {ref}",
                                 "reason": f"courtyard could not be read: {error}"})

    return {
        "drills": drill_summary,
        "paste_layers": {role: layer_summary(layer) for role, layer in sorted(layers.items()) if role.startswith("paste")},
        "mask_layers": {role: layer_summary(layer) for role, layer in sorted(layers.items()) if role.startswith("mask")},
        "via_tenting": geometric,
        "warnings": warnings,
        "notes": notes,
        "not_checked": not_checked,
        "problems": problems,
    }
