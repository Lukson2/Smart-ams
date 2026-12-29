"""Purge trimming for Bambu Studio G-code.

Nothing is ever moved. The only edit is shortening flush moves inside a filament
change, and only when the slicer already prints enough hidden sparse infill, in
the new filament, straight after that change. The old colour left in the nozzle
then ends up in that infill. Anything unrecognised leaves the change untouched.
"""
import hashlib
import math
import os
import re
import tempfile
import zipfile
from collections import Counter

# Bambu's profiles push the first 23.7 mm as one stage: it clears the stub of
# old filament between the cutter and the nozzle. Never trim into it.
MIN_PURGE_MM = 23.7
# Only this share of the infill is relied on to absorb old colour.
INFILL_MARGIN = 0.9
FILAMENT_AREA = math.pi / 4 * 1.75 ** 2
GRAMS_PER_MM = 0.00298

_SWAP_START = re.compile(r"^M620\s+S(\d+)")
_SWAP_END = re.compile(r"^M621\s+S\d+")
_MOVE = re.compile(r"^G[0-3](?=\s)")
_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
_E_WORD = re.compile(r"E\s*[-+]?(?:\d+\.?\d*|\.\d+)")
_CONFIG = re.compile(r"^; (flush_\w+|grab_length) = (.*)$")


def _numbers(text):
    try:
        return [float(v) for v in re.split(r"[,;]", text) if v.strip()]
    except ValueError:
        return []


def _expected_purge_mm(config, old, new):
    """Full flush the slicer would use for this colour pair, or None if unknown."""
    matrix = _numbers(config.get("flush_volumes_matrix", ""))
    multiplier = _numbers(config.get("flush_multiplier", ""))
    grab = _numbers(config.get("grab_length", "0"))
    n = math.isqrt(len(matrix))
    if n * n != len(matrix) or len(multiplier) != 1 or len(grab) != 1:
        return None  # includes multi-nozzle printers, which need one matrix per nozzle
    if old is None or old >= n or new >= n or old == new:
        return None
    return matrix[old * n + new] * multiplier[0] / FILAMENT_AREA - grab[0]


class _Swap:
    def __init__(self, old, new):
        self.old, self.new = old, new
        self.sections = []  # one list of (line index, mm) per FLUSH_START..FLUSH_END
        self.infill_mm = 0.0


def _scan(lines, allowed):
    """Return (swaps, config). Swaps in the start and end G-code are left out."""
    config, swaps = {}, []
    tool = None
    in_print = relative_e = in_change = in_flush = False
    swap = None       # the change being read
    leading = None    # the change whose directly following infill is being counted
    feature = None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith(";"):
            if s.startswith("; CHANGE_LAYER"):
                in_print, leading = True, None
            elif s.startswith("; FEATURE:"):
                feature = s[len("; FEATURE:"):].strip()
            elif s.startswith("; FLUSH_START") and swap:
                in_flush = True
                swap.sections.append([])
            elif s.startswith("; FLUSH_END"):
                in_flush = False
            else:
                m = _CONFIG.match(s)
                if m:
                    config[m.group(1)] = m.group(2).strip()
            continue
        code = s.split(";", 1)[0].strip()
        m = _SWAP_START.match(code)
        if m:
            new = int(m.group(1))
            leading, in_change, in_flush = None, True, False
            swap = _Swap(tool, new) if in_print and relative_e and new < 255 else None
            tool = new if new < 255 else None
        elif _SWAP_END.match(code):
            if swap:
                swaps.append(swap)
            leading, swap, in_change, in_flush = swap, None, False, False
            # The slicer writes a label only when the feature changes, so an old
            # label says nothing about what follows, except inside the tower.
            if feature != "Prime tower":
                feature = None
        elif code.startswith("M82"):
            relative_e, swap, leading = False, None, None
        elif code.startswith("M83"):
            relative_e = True
        elif _MOVE.match(code):
            words = dict(_WORD.findall(code[2:]))
            e = float(words.get("E", 0))
            if e <= 0:
                continue
            travels = "X" in words or "Y" in words
            if in_change:
                if in_flush and swap and not travels and "Z" not in words:
                    swap.sections[-1].append((i, e))
            elif leading and travels and feature != "Prime tower":
                if feature in allowed:
                    leading.infill_mm += e
                else:
                    leading = None  # first line that could be seen: stop counting
    return swaps, config


def process_gcode_lines(lines, safety_prime_mm=MIN_PURGE_MM, allow_inner_walls=False):
    allowed = {"Sparse infill"} | ({"Inner wall"} if allow_inner_walls else set())
    swaps, config = _scan(lines, allowed)
    floor = max(MIN_PURGE_MM, safety_prime_mm)
    already_flushing = [k for k in ("flush_into_infill", "flush_into_objects")
                        if any(_numbers(config.get(k, "0")))]

    out = list(lines)
    original = saved = 0.0
    trimmed = 0
    skipped = Counter()
    for swap in swaps:
        purge = sum(e for section in swap.sections for _, e in section)
        original += purge
        # The last section tops up what oozed while cooling, so it always stays.
        moves = [m for section in swap.sections[:-1] for m in section]
        flush = sum(e for _, e in moves)
        expected = _expected_purge_mm(config, swap.old, swap.new)
        if not moves:
            skipped["no recognised flush moves"] += 1
        elif already_flushing:
            skipped["Bambu Studio is already flushing into the model"] += 1
        elif expected is None:
            skipped["flush volume for this colour pair is unknown"] += 1
        elif flush < expected * 0.95:
            skipped["Bambu Studio already shortened this purge"] += 1
        elif swap.infill_mm <= 0:
            skipped["no infill printed straight after the swap"] += 1
        elif flush <= floor:
            skipped["purge is already at the minimum"] += 1
        else:
            cut = min(flush - floor, swap.infill_mm * INFILL_MARGIN)
            saved += cut
            trimmed += 1
            for i, e in reversed(moves):
                if cut <= 1e-9:
                    break
                here = min(e, cut)
                cut -= here
                # Keep the line, so its feedrate still applies to later moves.
                left = e - here
                word = f"E{left:.5f}" if left >= 0.00001 else "E0"
                out[i] = _E_WORD.sub(word, out[i], count=1)

    return out, {
        "orig_mm": original,
        "saved_mm": saved,
        "orig_g": original * GRAMS_PER_MM,
        "new_g": (original - saved) * GRAMS_PER_MM,
        "saved_g": saved * GRAMS_PER_MM,
        "swaps_total": len(swaps),
        "swaps_trimmed": trimmed,
        "skipped": skipped,
    }


def _process_bytes(data, **options):
    # latin-1 maps every byte to itself, so names in any encoding survive.
    # Split on \n only: splitlines() would also break on some non-ASCII bytes.
    lines = re.findall(r"[^\n]*\n|[^\n]+", data.decode("latin-1"))
    out, stats = process_gcode_lines(lines, **options)
    if stats["saved_mm"] > 0:
        # At the end, because viewers expect the slicer's header on line one.
        out.append(
            f"\n; [InfillPurgeSaver] Trimmed {stats['swaps_trimmed']} of {stats['swaps_total']} swaps | "
            f"Saved {stats['saved_g']:.2f}g ({stats['saved_mm']:.0f}mm) purge waste\n")
    return "".join(out).encode("latin-1"), stats


def _replace_file(path, write):
    """Write beside `path`, then swap it in, so a failure leaves the original."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            write(f)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def process_raw_gcode_in_place(gcode_path, **options):
    with open(gcode_path, "rb") as f:
        data, stats = _process_bytes(f.read(), **options)
    if stats["saved_mm"] > 0:
        _replace_file(gcode_path, lambda f: f.write(data))
    return stats


def process_3mf(input_path, log_cb=None, **options):
    log = log_cb or (lambda msg: None)
    if not os.path.isfile(input_path) or not input_path.lower().endswith(".3mf"):
        raise ValueError("Please provide a valid Bambu Studio .gcode.3mf file.")

    totals = {"skipped": Counter()}
    changed = {}
    with zipfile.ZipFile(input_path) as src:
        names = src.namelist()
        plates = sorted(n for n in names if re.fullmatch(r"Metadata/plate_\d+\.gcode", n))
        if not plates:
            raise ValueError(
                "No sliced G-code found inside this .3mf file!\n\n"
                "Tip: Slice the plate, then use 'Export plate sliced file' in Bambu Studio.")
        for name in plates:
            log(f"Analyzing filament changes in {os.path.basename(name)}...")
            data, stats = _process_bytes(src.read(name), **options)
            for key, value in stats.items():
                if key == "skipped":
                    totals[key].update(value)
                else:
                    totals[key] = totals.get(key, 0) + value
            changed[name] = data
            if name + ".md5" in names:
                digest = hashlib.md5(data).hexdigest()
                upper = src.read(name + ".md5").isupper()
                changed[name + ".md5"] = (digest.upper() if upper else digest).encode()

        base = os.path.splitext(input_path)[0]
        if base.lower().endswith(".gcode"):
            base = base[:-6]
        output_path = f"{base}_infill_saved.gcode.3mf"
        log("Repackaging .gcode.3mf...")

        def write(f):
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as dst:
                for info in src.infolist():
                    dst.writestr(info, changed.get(info.filename, src.read(info)))

        _replace_file(output_path, write)
    return output_path, totals
