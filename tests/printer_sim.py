"""Synthetic Bambu-style G-code plus a small replay simulator.

The simulator shares no code with purge_core. It replays a file and reports
what the nozzle would do: which filament each line is printed with, where, and
how much un-flushed old colour is still in the nozzle at that moment.

The filament-change block follows the P1S/X1 change_filament_gcode shipped in
Bambu Studio's profiles. It is NOT a capture from a real slice.
"""
import re

AREA = 2.405  # mm2, 1.75 mm filament
WORD = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")


def config(n=4, volume=280, **extra):
    m = ",".join("0" if a == b else str(volume) for a in range(n) for b in range(n))
    cfg = {"flush_into_infill": 0, "flush_into_objects": 0, "flush_into_support": 1,
           "flush_multiplier": 1, "flush_volumes_matrix": m, "grab_length": 0}
    cfg.update(extra)
    return ["; CONFIG_BLOCK_START\n"] + [f"; {k} = {v}\n" for k, v in cfg.items()] + ["; CONFIG_BLOCK_END\n"]


def swap(tool, volume=280, spill=2):
    """Filament change flushing `volume` mm3 in two stages, then the spill top-up."""
    total = volume / AREA
    first = min(total, 60.0)
    out = [f"M620 S{tool}A\n", "M204 S9000\n", "G1 Z3.4 F1200\n", "G1 X70 F21000\n", "M106 P1 S0\n",
           "G1 X20 Y50 F21000\n", "G1 Y-3\n", f"T{tool}\n", "M400\n", "G92 E0\n",
           "; FLUSH_START\n", "M109 S240\n", "G1 E23.7 F523 ; do not need pulsatile flushing for start part\n"]
    for _ in range(4):
        out += [f"G1 E{(first - 23.7) * .02:.5f} F50\n", f"G1 E{(first - 23.7) * .23:.5f} F523\n"]
    out += ["; FLUSH_END\n", "G1 E-2 F1800\n", "G1 E2 F300\n"]
    rest = total - first
    if rest > 1:
        out += ["; FLUSH_START\n"]
        for _ in range(5):
            out += [f"G1 E{rest * .18:.5f} F523\n", f"G1 E{rest * .02:.5f} F50\n"]
        out += ["; FLUSH_END\n", "G1 E-2 F1800\n", "G1 E2 F300\n"]
    out += ["; FLUSH_START\n", "M109 S220\n", f"G1 E{spill} F523 ;Compensate for filament spillage\n", "; FLUSH_END\n",
            "M400\n", "G92 E0\n", "G1 E-2 F1800\n", "M106 P1 S255\n", "G1 X165 F15000; wipe and shake\n",
            "G1 Y256\n", "G1 Z3.4 F3000\n", "M204 S10000\n", f"M621 S{tool}A\n"]
    return out


def block(feature, x, y, mm, z=0.4, seg=5):
    """Travel in, un-retract, print `mm` of filament as `feature`, retract."""
    out = [f"G1 X{x} Y{y} F30000\n", f"G1 Z{z}\n", "G1 E2 F1800\n", f"; FEATURE: {feature}\n",
           "; LINE_WIDTH: 0.45\n", "G1 F9000\n"]
    for i in range(seg):
        out.append(f"G1 X{x + 10 * (i % 2 == 0)} Y{y + i + 1} E{mm / seg:.5f}\n")
    return out + ["G1 E-2 F1800\n"]


def start(cfg=None):
    return ["; HEADER_BLOCK_START\n", "; BambuStudio 02.00.00.00\n", "; HEADER_BLOCK_END\n"] + (
        config() if cfg is None else cfg) + ["M83 ; relative E\n", "M620 S0A\n", "T0\n", "G1 E20 F523\n", "M621 S0A\n"]


def layer(z=0.4):
    return ["; CHANGE_LAYER\n", f"; Z_HEIGHT: {z}\n", "; LAYER_HEIGHT: 0.2\n"]


def replay(lines, needed=280 / AREA):
    """Return (prints, issues). prints: (tool, feature, x0, y0, x1, y1, z, e, debt)."""
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    tool, feature, retracted, debt = None, None, 0.0, 0.0
    in_change = False
    prints, issues = [], []
    for raw in lines:
        s = raw.strip()
        if s.startswith("; FEATURE:"):
            feature = s[10:].strip()
        code = s.split(";")[0].strip()
        if code.startswith("M620 S"):
            in_change = True
        elif code.startswith("M621"):
            in_change = False
        elif re.fullmatch(r"T\d+", code):
            new = int(code[1:])
            if tool is not None and new != tool:
                debt = needed
            tool = new
        elif re.match(r"G[0-3] ", code):
            w = {k: float(v) for k, v in WORD.findall(code[2:])}
            old = dict(pos)
            for a in "XYZ":
                pos[a] = w.get(a, pos[a])
            e = w.get("E", 0.0)
            moved = (old["X"], old["Y"]) != (pos["X"], pos["Y"])
            if e < 0:
                retracted -= e
            elif e > 0:
                push = max(0.0, e - retracted) if not moved else e
                if moved and retracted > 0.01:
                    issues.append(f"prints while {retracted:.1f} mm retracted: {feature}")
                if not moved:
                    retracted = max(0.0, retracted - e)
                if moved and not in_change:
                    prints.append((tool, feature, old["X"], old["Y"], pos["X"], pos["Y"], pos["Z"], e, round(debt, 3)))
                debt = max(0.0, debt - push)
    return prints, issues


HIDDEN = ("Sparse infill", "Prime tower")


def bleeds(prints):
    """Visible (or near-surface) lines printed while old colour is still in the nozzle."""
    return [p for p in prints if p[8] > 0.05 and p[1] not in HIDDEN]
