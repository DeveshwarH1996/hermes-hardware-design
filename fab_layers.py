"""Layer-level checks for the package audit.

The audit parses the fabrication outputs themselves: Excellon drill files and
Gerber paste and solder-mask layers. Positions in those files are compared
with the board through the pcbnew probe, so the geometric checks are skipped,
and reported as skipped, when the board cannot be read. Nothing here modifies a
file. When a file cannot be parsed, the reason is reported instead of a guess.
"""

import re
from pathlib import Path

DRILL_TOOL_RE = re.compile(r"^T(\d+)C([\d.]+)")
DRILL_SELECT_RE = re.compile(r"^T(\d+)$")
DRILL_HIT_RE = re.compile(r"^X(-?[\d.]+)Y(-?[\d.]+)(?:G85X(-?[\d.]+)Y(-?[\d.]+))?")
DRILL_SLOT_RE = re.compile(r"^G85X(-?[\d.]+)Y(-?[\d.]+)")
DRILL_FUNCTION_RE = re.compile(r"TA\.AperFunction,(Plated|NonPlated),(?:PTH|NPTH),([A-Za-z]+)")
DRILL_PLATING_RE = re.compile(r"TF\.FileFunction,(Plated|NonPlated)")
GERBER_FUNCTION_RE = re.compile(r"%TF\.FileFunction,([A-Za-z]+)(?:,([A-Za-z]+))?\*%")
GERBER_FORMAT_RE = re.compile(r"%FSL([LT]?)AX(\d)(\d)Y(\d)(\d)\*%")
GERBER_APERTURE_RE = re.compile(r"%ADD(\d+)([A-Za-z_]+)(?:,([^*]*))?\*%")
GERBER_OPERATION_RE = re.compile(
    r"^(?:G\d+)?(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0*(\d+)(?:G\d+)?$")
GERBER_SELECT_RE = re.compile(r"^D(\d+)$")

POSITION_TOLERANCE_MM = 0.05


def _scaled_number(raw, scale, mode, int_digits, dec_digits):
    """Turn one coordinate into millimetres. `mode` is "decimal", "leading" or
    "trailing" (zeros suppressed on that side)."""
    negative = raw.startswith("-")
    digits = raw.lstrip("-")
    if mode == "decimal":
        value = float(digits)
    else:
        if int(digits[0]) == 0 and mode == "leading":
            raise ValueError("a leading zero appears although leading zeros are said to be suppressed")
        total = int_digits + dec_digits
        if len(digits) > total:
            raise ValueError(f"coordinate {raw} is longer than its format")
        if mode == "leading":
            value = int(digits) / 10 ** dec_digits
        else:
            value = int(digits.ljust(total, "0")) / 10 ** dec_digits
    value *= scale
    return -value if negative else value


def parse_drill(text):
    """Summarise one Excellon drill file."""
    lines = [line.strip() for line in text.splitlines()]
    header, body, in_header = [], [], True
    for line in lines:
        if in_header and line == "%":
            in_header = False
            continue
        (header if in_header else body).append(line)
    head = "\n".join(header)
    fmt = re.search(r"FORMAT=\{([^}]*)\}", head, re.I)
    fmt_text = fmt.group(1).lower() if fmt else ""
    if "metric" in fmt_text or re.search(r"(?im)^METRIC", head):
        scale = 1.0
    elif "inch" in fmt_text or re.search(r"(?im)^INCH", head):
        scale = 25.4
    else:
        return {"parsed": False, "reason": "the header does not say whether units are mm or inch"}
    has_decimal = any(DRILL_HIT_RE.match(line) and "." in line for line in body)
    mode = None
    if "decimal" in fmt_text:
        mode = "decimal"
    elif has_decimal:
        mode = "decimal"
    elif "leading" in fmt_text:
        mode = "leading"
    elif "trailing" in fmt_text:
        mode = "trailing"
    old_format = re.search(r"FILE_FORMAT=(\d+):(\d+)", head, re.I)
    if mode is None:
        return {"parsed": False, "reason": "coordinates have no decimal point and the header does not say which zeros are omitted"}
    if mode != "decimal" and old_format is None:
        return {"parsed": False, "reason": "coordinates omit zeros but the header does not state how many digits they have"}

    tools, order, function = {}, [], None
    for line in header:
        attr = DRILL_FUNCTION_RE.search(line)
        if attr:
            function = attr.group(2)
            continue
        tool = DRILL_TOOL_RE.match(line)
        if tool:
            number = int(tool.group(1))
            tools[number] = {"tool": number, "diameter_mm": round(float(tool.group(2)) * scale, 4),
                              "function": function, "hits": 0, "slots": 0}
            order.append(number)
            function = None
    if not tools:
        return {"parsed": False, "reason": "no drill tool (T<number>C<size>) is defined in the header"}

    # Only used when zeros are omitted; decimal coordinates carry their point.
    int_digits, dec_digits = ((int(old_format.group(1)), int(old_format.group(2)))
                              if old_format else (0, 0))
    current, holes, slots, unparsable = None, 0, 0, None
    for line in body:
        select = DRILL_SELECT_RE.match(line)
        if select:
            current = tools.get(int(select.group(1)))
            continue
        slot = DRILL_SLOT_RE.match(line)
        hit = None if slot else DRILL_HIT_RE.match(line)
        if hit or slot:
            try:
                for group in (hit or slot).groups():
                    if group:
                        _scaled_number(group, scale, mode, int_digits, dec_digits)
            except ValueError as exc:
                unparsable = str(exc)
                break
            if current is None:
                continue
            if slot or hit.group(3):
                current["slots"] += 1
                slots += 1
            else:
                current["hits"] += 1
                holes += 1
    if unparsable:
        return {"parsed": False, "reason": unparsable}
    plating = DRILL_PLATING_RE.search(head)
    return {
        "parsed": True,
        "units": "mm" if scale == 1.0 else "inch",
        "plated": None if plating is None else plating.group(1) == "Plated",
        "holes": holes,
        "slots": slots,
        "tools": [tools[n] for n in order],
    }


def parse_gerber(text):
    """Summarise one Gerber layer: file function, apertures and flashes."""
    text = text.replace("\r", "")
    if "%MOMM" in text:
        units, scale = "mm", 1.0
    elif "%MOIN" in text:
        units, scale = "inch", 25.4
    else:
        return {"parsed": False, "reason": "the file does not declare its units (%MOMM or %MOIN)"}
    fmt = GERBER_FORMAT_RE.search(text)
    apertures = {}
    for match in GERBER_APERTURE_RE.finditer(text):
        dcode, shape = int(match.group(1)), match.group(2)
        params = (match.group(3) or "").split("X")
        size = None
        try:
            if shape in ("C", "P"):
                size = [round(float(params[0]) * scale, 4)] * 2
            elif shape in ("R", "O") and len(params) >= 2:
                size = [round(float(params[0]) * scale, 4), round(float(params[1]) * scale, 4)]
        except ValueError:
            size = None
        apertures[dcode] = {"shape": shape, "size_mm": size}

    def coordinate(raw):
        if fmt is None:
            if "." not in raw:
                raise ValueError(f"coordinate {raw} has no decimal point and the file has no %FS format")
            return float(raw) * scale
        mode = "leading" if fmt.group(1) in ("", "L") else "trailing"
        return _scaled_number(raw, scale, mode, int(fmt.group(2)), int(fmt.group(3)))

    function = GERBER_FUNCTION_RE.search(text)
    flashes, draws, current, polarity = [], 0, None, "D"
    x = y = 0.0
    try:
        # Extended blocks (%...%) can span lines and end right before the next
        # data statement, so walk the file block by block instead of splitting
        # on "*" alone.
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
                polarity = "D"
    except ValueError as exc:
        return {"parsed": False, "reason": str(exc)}
    kind, side = (function.group(1).lower(), (function.group(2) or "").lower()) if function else ("", "")
    return {
        "parsed": True,
        "units": units,
        "file_function": kind,
        "side": side,
        "apertures": apertures,
        "flashes": flashes,
        "draws": draws,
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


def _inside(flash, rect, sign):
    """Is the flash centre inside an axis-aligned rectangle?"""
    return (rect["x1"] - POSITION_TOLERANCE_MM <= flash["x"] <= rect["x2"] + POSITION_TOLERANCE_MM and
            rect["y1"] - POSITION_TOLERANCE_MM <= sign * flash["y"] <= rect["y2"] + POSITION_TOLERANCE_MM)


def _pad_rect(pad):
    """Bounding rectangle of a pad, allowing for its rotation."""
    angle = abs(float(pad.get("rot") or 0)) % 180
    w, h = float(pad["w"]), float(pad["h"])
    if 45 <= angle < 135:
        w, h = h, w
    return {"x1": pad["x"] - w / 2, "y1": pad["y"] - h / 2, "x2": pad["x"] + w / 2, "y2": pad["y"] + h / 2}


def _y_sign(flashes, points):
    """KiCad writes fabrication files with Y negated. Count the flashes that
    line up with board positions under each sign and return the better one."""
    best, best_count = -1, 0
    for sign in (-1, 1):
        count = 0
        for px, py in points:
            for flash in flashes:
                if abs(flash["x"] - px) <= POSITION_TOLERANCE_MM and abs(flash["y"] - sign * py) <= POSITION_TOLERANCE_MM:
                    count += 1
                    break
        if count > best_count:
            best, best_count = sign, count
    return best, best_count


def audit_layers(fab, names, exclude_refs=(), pin_in_paste_refs=(), board=None):
    """Drill, paste and mask measurements for the files in a fab directory.

    `board` is the pcbnew layer data of the board the outputs came from: pads,
    vias and courtyards. Without it the geometric checks are skipped.
    """
    fab = Path(fab)
    problems, notes = [], []
    drills, layers = [], {}
    for name in sorted(n for n in names if n.lower().endswith(".drl")):
        try:
            parsed = parse_drill((fab / name).read_text(errors="replace"))
        except OSError as exc:
            problems.append(f"{name}: could not be read ({exc})")
            continue
        if not parsed["parsed"]:
            problems.append(f"{name}: drill file not parsed: {parsed['reason']}")
            drills.append({"file": name, "parsed": False, "reason": parsed["reason"]})
            continue
        entry = {"file": name, "parsed": True}
        entry.update({key: parsed[key] for key in ("units", "plated", "holes", "slots", "tools")})
        drills.append(entry)
        name_non_plated = "npth" in name.lower()
        if parsed["plated"] is True and name_non_plated:
            problems.append(f"{name}: the file name says non-plated but the header says plated")
        if parsed["plated"] is False and not name_non_plated:
            problems.append(f"{name}: the header says non-plated but the file name does not")

    vias = (board or {}).get("vias") or []
    pads = (board or {}).get("pads") or []
    courtyards = (board or {}).get("courtyards") or {}
    plated_tools = [t for d in drills if d.get("plated") for t in d["tools"]]
    via_tools = [t for t in plated_tools if (t.get("function") or "").lower() == "viadrill"]
    if not via_tools and plated_tools:
        notes.append("drill files do not mark which tools drill vias, so every plated tool size is listed")
    drill_summary = {
        "files": [{k: d[k] for k in ("file", "units", "plated", "holes", "slots")} for d in drills if d.get("parsed")],
        "holes_plated": sum(d["holes"] for d in drills if d.get("parsed") and d.get("plated")),
        "holes_non_plated": sum(d["holes"] for d in drills if d.get("parsed") and d.get("plated") is False),
        "holes_plating_unknown": sum(d["holes"] for d in drills if d.get("parsed") and d.get("plated") is None),
        "via_drill_sizes_mm": sorted({t["diameter_mm"] for t in (via_tools or plated_tools)}),
        "smallest_plated_hole_mm": min((t["diameter_mm"] for t in plated_tools), default=None),
    }
    for size in sorted({v["drill"] for v in vias}):
        if not any(abs(t["diameter_mm"] - size) < 0.011 for t in plated_tools):
            problems.append(f"board has vias drilled {size:g} mm but no plated drill tool of that size")
    if vias and not plated_tools:
        notes.append("no parsed plated drill file to compare with the board's vias")

    for name in sorted(n for n in names if n.lower().endswith((".gbr", ".gtp", ".gbp", ".gts", ".gbs"))):
        try:
            parsed = parse_gerber((fab / name).read_text(errors="replace"))
        except OSError as exc:
            problems.append(f"{name}: could not be read ({exc})")
            continue
        if not parsed["parsed"]:
            if _looks_like_layer(name):
                problems.append(f"{name}: Gerber not parsed: {parsed['reason']}")
            continue
        role = layer_role(name, parsed)
        if role:
            layers[role] = {"file": name, "flashes": parsed["flashes"], "apertures": parsed["apertures"]}

    def smallest(layer):
        sizes = [a["size_mm"][0] for f in layer["flashes"] if not f["clear"]
                 for a in [layer["apertures"].get(f["aperture"])] if a and a["size_mm"]]
        return min(sizes, default=None)

    layer_summary = {role: {"file": layer["file"],
                            "apertures": len(layer["apertures"]),
                            "flashes": sum(1 for f in layer["flashes"] if not f["clear"]),
                            "smallest_aperture_mm": smallest(layer)}
                     for role, layer in sorted(layers.items())}
    paste_summary = {role: layer_summary[role] for role in layer_summary if role.startswith("paste")}
    mask_summary = {role: layer_summary[role] for role in layer_summary if role.startswith("mask")}

    geometric = {"checked": False}
    if not pads and not vias:
        notes.append("board data unavailable: paste and mask positions were not compared with the board "
                     "(pass the board file and a Python with pcbnew)")
    elif layers:
        sign, aligned = _y_sign([f for l in layers.values() for f in l["flashes"]],
                                [(p["x"], p["y"]) for p in pads] + [(v["x"], v["y"]) for v in vias])
        flashes_total = sum(len(l["flashes"]) for l in layers.values())
        if aligned == 0:
            notes.append("no aperture in the paste or mask layers lines up with a board position, "
                         "so the positions were not compared")
        else:
            geometric["checked"] = True
            geometric["board_positions_with_aperture"] = aligned
            geometric["flashes_total"] = flashes_total
            geometric["y_is_negated_in_outputs"] = sign == -1
            paste_hits = {}
            for role, layer in layers.items():
                if not role.startswith("paste"):
                    continue
                for pad in pads:
                    if pad.get("attr") != "smd" or pad.get("layer") is None:
                        continue
                    side = "front" if pad["layer"] == "F.Cu" else "back"
                    if role != f"paste_{side}":
                        continue
                    rect = _pad_rect(pad)
                    if any(not f["clear"] and _inside(f, rect, sign) for f in layer["flashes"]):
                        paste_hits.setdefault(pad["ref"], []).append(pad["pad"])
            for ref in sorted(set(exclude_refs)):
                for pad in sorted(set(paste_hits.get(ref, []))):
                    problems.append(f"paste aperture under hand-soldered module {ref} pad {pad}")
            for ref in sorted(set(pin_in_paste_refs)):
                for pad in pads:
                    if pad["ref"] != ref or pad.get("attr") != "smd" or pad.get("layer") is None:
                        continue
                    side = "front" if pad["layer"] == "F.Cu" else "back"
                    layer = layers.get(f"paste_{side}")
                    if layer and pad["pad"] not in paste_hits.get(ref, []):
                        problems.append(f"{layer['file']}: no paste aperture under connector {ref} pad {pad['pad']}")
            exposed = []
            for side in ("front", "back"):
                if f"mask_{side}" not in layers and any(side in (v.get("mask_sides") or []) for v in vias):
                    notes.append(f"no {side} solder-mask layer in the package: "
                                 f"via tenting on the {side} was not checked")
            for via in vias:
                sides = []
                for side in via.get("mask_sides") or []:
                    layer = layers.get(f"mask_{side}")
                    if layer and any(not f["clear"] and
                                     abs(f["x"] - via["x"]) <= POSITION_TOLERANCE_MM and
                                     abs(f["y"] - sign * via["y"]) <= POSITION_TOLERANCE_MM
                                     for f in layer["flashes"]):
                        sides.append(side)
                if sides:
                    exposed.append({"x": via["x"], "y": via["y"], "size_mm": via["size"], "sides": sides})
            for item in exposed:
                for ref, box in courtyards.items():
                    if not box or ref not in set(exclude_refs):
                        continue
                    x1, y1, x2, y2 = box
                    if x1 - POSITION_TOLERANCE_MM <= item["x"] <= x2 + POSITION_TOLERANCE_MM \
                            and y1 - POSITION_TOLERANCE_MM <= item["y"] <= y2 + POSITION_TOLERANCE_MM:
                        problems.append(f"exposed via under hand-soldered module {ref} at "
                                        f"({item['x']:g}, {item['y']:g}) mm")
            geometric["vias"] = len(vias)
            geometric["vias_exposed"] = len(exposed)
            geometric["vias_exposed_front"] = sum(1 for e in exposed if "front" in e["sides"])
            geometric["vias_exposed_back"] = sum(1 for e in exposed if "back" in e["sides"])
            geometric["exposed_via_positions"] = sorted(
                {f"({e['x']:g}, {e['y']:g})" for e in exposed})[:40]

    return {
        "drills": drill_summary,
        "paste_layers": paste_summary,
        "mask_layers": mask_summary,
        "via_tenting": geometric,
        "notes": notes,
        "problems": problems,
    }
