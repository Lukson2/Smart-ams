import hashlib
import os
import random
import sys
import tempfile
import unittest
import zipfile

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
from printer_sim import bleeds, block, config, layer, replay, start, swap  # noqa: E402
from purge_core import (MIN_PURGE_MM, process_3mf, process_gcode_lines,  # noqa: E402
                        process_raw_gcode_in_place)


def walls(x):
    return block("Inner wall", x, 10, 8) + block("Outer wall", x, 30, 8)


def infill(x, mm=60):
    return block("Sparse infill", x, 60, mm)


THREE_SWAPS = (start() + layer() + infill(0) + walls(0) + swap(1) + infill(50) + walls(50)
               + swap(2) + infill(100) + walls(100) + swap(3) + infill(150) + walls(150))


class SafetyCase(unittest.TestCase):
    def check(self, lines, **options):
        """Run the tool and assert everything that must hold for any input."""
        before, issues_before = replay(lines)
        out, stats = process_gcode_lines(lines, **options)
        after, issues_after = replay(out)
        # Same lines, same order, same filament, place, height and amount.
        self.assertEqual([p[:8] for p in before], [p[:8] for p in after])
        self.assertEqual(issues_before, issues_after)
        self.assertEqual(len(lines), len(out))
        if not options.get("allow_inner_walls"):
            self.assertEqual(bleeds(after), [])
        return out, stats

    def assertUntouched(self, lines, reason=None, **options):
        out, stats = self.check(lines, **options)
        self.assertEqual(out, lines)
        self.assertEqual(stats["saved_mm"], 0)
        if reason:
            self.assertIn(reason, stats["skipped"])


class ColourOrder(SafetyCase):
    def test_three_swaps_keep_their_filaments_and_save(self):
        _, stats = self.check(THREE_SWAPS)
        self.assertEqual(stats["swaps_trimmed"], 3)
        self.assertAlmostEqual(stats["saved_mm"], 3 * 60 * 0.9, places=2)

    def test_walls_before_infill_is_left_alone(self):
        self.assertUntouched(start() + layer() + walls(0) + infill(0) + swap(1) + walls(50) + infill(50),
                             "no infill printed straight after the swap")

    def test_infill_before_the_swap_does_not_count(self):
        self.assertUntouched(start() + layer() + infill(0, 200) + swap(1) + walls(50))

    def test_infill_of_a_later_swap_does_not_count(self):
        self.assertUntouched(start() + layer() + walls(0) + swap(1) + walls(50) + swap(2) + walls(0) + infill(0))

    def test_infill_on_the_next_layer_does_not_count(self):
        self.assertUntouched(start() + layer() + walls(0) + swap(1) + layer(0.6) + infill(50))

    def test_only_infill_before_the_first_visible_line_counts(self):
        _, stats = self.check(start() + layer() + walls(0) + swap(1) + infill(50, 10) + walls(50) + infill(90, 100))
        self.assertAlmostEqual(stats["saved_mm"], 9, places=2)

    def test_internal_solid_infill_is_treated_as_visible(self):
        self.assertUntouched(start() + layer() + walls(0) + swap(1) + block("Internal solid infill", 50, 60, 60))

    def test_unlabelled_lines_after_a_swap_are_treated_as_visible(self):
        lines = start() + layer() + infill(0) + swap(1) + infill(50)
        last = max(i for i, l in enumerate(lines) if l.startswith("; FEATURE"))
        del lines[last]
        out, _ = process_gcode_lines(lines)
        self.assertEqual(out, lines)

    def test_prime_tower_between_swap_and_infill(self):
        tower = block("Prime tower", 200, 200, 15)
        _, stats = self.check(start() + layer() + walls(0) + swap(1) + tower + infill(50) + walls(50))
        self.assertAlmostEqual(stats["saved_mm"], 54, places=2)

    def test_prime_tower_label_written_before_the_swap(self):
        label = ["; FEATURE: Prime tower\n"]
        tower = [l for l in block("Prime tower", 200, 200, 15) if not l.startswith("; FEATURE")]
        _, stats = self.check(start() + layer() + walls(0) + label + swap(1) + tower + infill(50) + walls(50))
        self.assertAlmostEqual(stats["saved_mm"], 54, places=2)

    def test_random_prints(self):
        features = ["Sparse infill", "Sparse infill", "Inner wall", "Outer wall", "Top surface",
                    "Internal solid infill", "Prime tower", "Support", "Bridge"]
        total = 0
        for seed in range(400):
            rng = random.Random(seed)
            lines, tool = start(), 0
            for n in range(rng.randint(1, 4)):
                lines += layer(0.4 + n * 0.2)
                for _ in range(rng.randint(1, 5)):
                    for _ in range(rng.randint(0, 4)):
                        lines += block(rng.choice(features), rng.randint(0, 200), rng.randint(0, 200),
                                       rng.uniform(1, 150), 0.4 + n * 0.2)
                    tool = rng.choice([t for t in range(4) if t != tool])
                    lines += swap(tool)
            with self.subTest(seed=seed):
                total += self.check(lines, safety_prime_mm=rng.choice([0, 12, 24, 60]))[1]["swaps_trimmed"]
        self.assertGreater(total, 100)


class PurgeAmount(SafetyCase):
    def test_never_goes_below_the_floor(self):
        lines = start() + layer() + walls(0) + swap(1) + infill(50, 5000) + walls(50)
        for asked, floor in ((0, MIN_PURGE_MM), (12, MIN_PURGE_MM), (50, 50)):
            _, stats = self.check(lines, safety_prime_mm=asked)
            spill = 2
            self.assertAlmostEqual(stats["orig_mm"] - stats["saved_mm"], floor + spill, places=2)

    def test_unretracts_and_spill_top_up_stay(self):
        lines = start() + layer() + walls(0) + swap(1) + infill(50, 5000) + walls(50)
        out, _ = self.check(lines)
        for kept in ("G1 E2 F300\n", "G1 E-2 F1800\n", "G1 E2 F523 ;Compensate for filament spillage\n"):
            self.assertEqual(lines.count(kept), out.count(kept))

    def test_studio_flush_into_infill_is_not_counted_twice(self):
        for key in ("flush_into_infill", "flush_into_objects"):
            self.assertUntouched(start(config(**{key: 1})) + layer() + walls(0) + swap(1) + infill(50),
                                 "Bambu Studio is already flushing into the model")

    def test_purge_already_shortened_by_studio(self):
        self.assertUntouched(start(config(volume=280)) + layer() + walls(0) + swap(1, volume=200) + infill(50),
                             "Bambu Studio already shortened this purge")

    def test_unknown_setups_are_left_alone(self):
        body = layer() + walls(0) + swap(1) + infill(50)
        reason = "flush volume for this colour pair is unknown"
        self.assertUntouched(start([]) + body, reason)
        self.assertUntouched(start(config(flush_multiplier="1,1", grab_length="0,0")) + body, reason)
        no_markers = [l for l in start() + body if "FLUSH_" not in l]
        self.assertUntouched(no_markers, "no recognised flush moves")

    def test_absolute_extrusion_is_left_alone(self):
        lines = [l.replace("M83", "M82") for l in THREE_SWAPS]
        self.assertEqual(process_gcode_lines(lines)[0], lines)

    def test_start_and_end_changes_are_left_alone(self):
        self.assertUntouched(start() + swap(1) + layer() + infill(0) + ["M620 S255\n", "T255\n", "M621 S255\n"])

    def test_leading_dot_and_arc_moves_count(self):
        arc = ["; FEATURE: Sparse infill\n", "G1 E2 F1800\n", "G1 X5 Y5 E.5\n", "G3 X9 Y9 I1 J1 E.5\n", "G1 E-2 F1800\n"]
        _, stats = self.check(start() + layer() + walls(0) + swap(1) + arc)
        self.assertAlmostEqual(stats["saved_mm"], 0.9, places=3)

    def test_inner_walls_only_when_asked(self):
        lines = start() + layer() + walls(0) + swap(1) + block("Inner wall", 50, 10, 30) + block("Outer wall", 50, 30, 8)
        self.assertUntouched(lines)
        after = replay(self.check(lines, allow_inner_walls=True)[0])[0]
        self.assertEqual({p[1] for p in bleeds(after)}, {"Inner wall"})


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_raw_gcode_keeps_header_bytes_and_line_endings(self):
        path = os.path.join(self.dir, "a.gcode")
        name = "; name: \u010daj\x85\r\n".encode() + b"; \xff\xfe\r\n"
        data = "".join(THREE_SWAPS).replace("\n", "\r\n").encode()
        with open(path, "wb") as f:
            f.write(data + name)
        self.assertGreater(process_raw_gcode_in_place(path)["saved_mm"], 0)
        with open(path, "rb") as f:
            out = f.read()
        self.assertTrue(out.startswith(b"; HEADER_BLOCK_START\r\n"))
        self.assertIn(name, out)

    def test_raw_gcode_with_nothing_to_save_is_not_rewritten(self):
        path = os.path.join(self.dir, "a.gcode")
        data = "".join(start() + layer() + walls(0)).encode()
        with open(path, "wb") as f:
            f.write(data)
        process_raw_gcode_in_place(path)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), data)

    def test_3mf_checksum_is_updated_and_the_rest_kept(self):
        path = os.path.join(self.dir, "a.gcode.3mf")
        gcode = "".join(THREE_SWAPS).encode()
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("[Content_Types].xml", "<x/>")
            z.writestr("Metadata/plate_1.gcode", gcode)
            z.writestr("Metadata/plate_1.gcode.md5", hashlib.md5(gcode).hexdigest().upper())
            z.writestr("Metadata/plate_1.png", b"\x89PNG")
        out, stats = process_3mf(path)
        self.assertEqual(stats["swaps_trimmed"], 3)
        with zipfile.ZipFile(path) as a, zipfile.ZipFile(out) as b:
            self.assertEqual(a.namelist(), b.namelist())
            new = b.read("Metadata/plate_1.gcode")
            self.assertNotEqual(new, gcode)
            self.assertEqual(b.read("Metadata/plate_1.gcode.md5").decode(), hashlib.md5(new).hexdigest().upper())
            self.assertEqual(b.read("Metadata/plate_1.png"), b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
