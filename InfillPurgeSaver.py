import os
import sys
import re
import zipfile
import shutil
import tempfile
import threading
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False


def process_gcode_lines(lines, safety_prime_mm=12.0, allow_inner_walls=False):
    layers = []
    current_layer = []
    for line in lines:
        if line.startswith("; CHANGE_LAYER") and current_layer:
            layers.append(current_layer)
            current_layer = [line]
        else:
            current_layer.append(line)
    if current_layer:
        layers.append(current_layer)

    original_purge_mm = 0.0
    total_purge_saved_mm = 0.0
    swap_layers_modified = 0
    processed_lines = []

    target_features = ["Sparse infill", "Internal solid infill"]
    if allow_inner_walls:
        target_features.append("Inner wall")

    for layer in layers:
        has_swap = any(re.match(r"^M620\s+S\d+", l.strip()) for l in layer)
        if not has_swap:
            processed_lines.extend(layer)
            continue

        target_e = 0.0
        in_target = False
        for l in layer:
            s = l.strip()
            if s.startswith("; FEATURE:"):
                in_target = any(feat in s for feat in target_features)
            elif in_target and s.startswith("G1 ") and " E" in s:
                m = re.search(r"E([-+]?\d*\.?\d+)", s)
                if m:
                    val = float(m.group(1))
                    if val > 0:
                        target_e += val

        in_swap_block = False
        layer_orig_purge = 0.0
        for l in layer:
            s = l.strip()
            if re.match(r"^M620\s+S\d+", s):
                in_swap_block = True
            elif s.startswith("M621"):
                in_swap_block = False
            elif in_swap_block and s.startswith("G1 ") and " E" in s and " X" not in s and " Y" not in s:
                m = re.search(r"E([-+]?\d*\.?\d+)", s)
                if m and float(m.group(1)) > 0:
                    layer_orig_purge += float(m.group(1))

        original_purge_mm += layer_orig_purge

        if target_e <= 0.5 or layer_orig_purge <= 0:
            processed_lines.extend(layer)
            continue

        remaining_budget = target_e
        prime_kept = 0.0
        in_swap_block = False
        layer_saved = 0.0
        new_layer = []

        for l in layer:
            s = l.strip()
            if re.match(r"^M620\s+S\d+", s):
                in_swap_block = True
                new_layer.append(l)
                continue
            elif s.startswith("M621"):
                in_swap_block = False
                new_layer.append(l)
                continue

            if in_swap_block and s.startswith("G1 ") and " E" in s and " X" not in s and " Y" not in s:
                m = re.search(r"E([-+]?\d*\.?\d+)", s)
                if m:
                    e_val = float(m.group(1))
                    if e_val > 0 and remaining_budget > 0:
                        if prime_kept < safety_prime_mm:
                            needed_prime = safety_prime_mm - prime_kept
                            if e_val <= needed_prime:
                                prime_kept += e_val
                                new_layer.append(l)
                                continue
                            else:
                                purgeable = e_val - needed_prime
                                prime_kept = safety_prime_mm
                                saved_here = min(purgeable, remaining_budget)
                                remaining_budget -= saved_here
                                layer_saved += saved_here
                                final_e = e_val - saved_here
                                updated = re.sub(r"E[-+]?\d*\.?\d+", f"E{final_e:.4f}", l, count=1)
                                new_layer.append(updated)
                                continue

                        if e_val <= remaining_budget:
                            remaining_budget -= e_val
                            layer_saved += e_val
                            new_layer.append(f"; [InfillPurgeSaver] Rerouted {e_val:.2f}mm purge into infill\n")
                            continue
                        else:
                            reduced_e = e_val - remaining_budget
                            layer_saved += remaining_budget
                            remaining_budget = 0.0
                            updated = re.sub(r"E[-+]?\d*\.?\d+", f"E{reduced_e:.4f}", l, count=1)
                            new_layer.append(updated)
                            continue

            new_layer.append(l)

        if layer_saved > 0:
            total_purge_saved_mm += layer_saved
            swap_layers_modified += 1

        header_block = []
        priority_blocks = []
        other_blocks = []
        current_feature_name = None
        current_feature_lines = []

        for l in new_layer:
            s = l.strip()
            if s.startswith("; FEATURE:"):
                if current_feature_name is not None:
                    if any(feat in current_feature_name for feat in target_features):
                        priority_blocks.extend(current_feature_lines)
                    else:
                        other_blocks.extend(current_feature_lines)
                current_feature_name = s
                current_feature_lines = [l]
            else:
                if current_feature_name is None:
                    header_block.append(l)
                else:
                    current_feature_lines.append(l)

        if current_feature_name is not None:
            if any(feat in current_feature_name for feat in target_features):
                priority_blocks.extend(current_feature_lines)
            else:
                other_blocks.extend(current_feature_lines)

        processed_lines.extend(header_block + priority_blocks + other_blocks)

    orig_g = original_purge_mm * 0.00298
    saved_g = total_purge_saved_mm * 0.00298
    new_g = max(0.0, orig_g - saved_g)

    return processed_lines, {
        "orig_mm": original_purge_mm,
        "saved_mm": total_purge_saved_mm,
        "orig_g": orig_g,
        "new_g": new_g,
        "saved_g": saved_g,
        "layers_modified": swap_layers_modified,
    }


def process_raw_gcode_in_place(gcode_path, safety_prime_mm=12.0, allow_inner_walls=False):
    with open(gcode_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    new_lines, stats = process_gcode_lines(
        lines,
        safety_prime_mm=safety_prime_mm,
        allow_inner_walls=allow_inner_walls,
    )

    summary_comment = (
        f"; [InfillPurgeSaver] Modified {stats['layers_modified']} swap layers | "
        f"Saved {stats['saved_g']:.2f}g ({stats['saved_mm']:.0f}mm) purge waste\n"
    )
    new_lines.insert(0, summary_comment)

    with open(gcode_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)

    return stats


def process_3mf(input_path, safety_prime_mm=12.0, allow_inner_walls=False, log_cb=None):
    if not os.path.isfile(input_path) or not input_path.lower().endswith(".3mf"):
        raise ValueError("Please provide a valid Bambu Studio .gcode.3mf file.")

    temp_dir = tempfile.mkdtemp()
    try:
        if log_cb:
            log_cb(f"Extracting {os.path.basename(input_path)}...")
        with zipfile.ZipFile(input_path, "r") as zf:
            zf.extractall(temp_dir)

        metadata_dir = os.path.join(temp_dir, "Metadata")
        gcode_files = sorted([
            f for f in os.listdir(metadata_dir)
            if f.startswith("plate_") and f.endswith(".gcode")
        ]) if os.path.exists(metadata_dir) else []

        if not gcode_files:
            raise ValueError(
                "No sliced G-code found inside this .3mf file!\n\n"
                "Tip: Use the '1-Click Slicer Plugin' mode above so you never have to export files manually."
            )

        totals = {"orig_mm": 0.0, "saved_mm": 0.0, "orig_g": 0.0, "new_g": 0.0, "saved_g": 0.0, "layers_modified": 0}

        for gf in gcode_files:
            if log_cb:
                log_cb(f"Analyzing toolchanges in {gf}...")
            gpath = os.path.join(metadata_dir, gf)
            with open(gpath, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()

            new_lines, stats = process_gcode_lines(
                lines,
                safety_prime_mm=safety_prime_mm,
                allow_inner_walls=allow_inner_walls,
            )
            for k in totals:
                totals[k] += stats[k]

            with open(gpath, "w", encoding="utf-8") as f:
                f.writelines(new_lines)

        base, _ = os.path.splitext(input_path)
        if base.endswith(".gcode"):
            base = base[:-6]
        output_path = f"{base}_infill_saved.gcode.3mf"

        if log_cb:
            log_cb("Repackaging modified .gcode.3mf...")
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root_dir, _, files in os.walk(temp_dir):
                for file in files:
                    full_path = os.path.join(root_dir, file)
                    rel_path = os.path.relpath(full_path, temp_dir)
                    zf.write(full_path, rel_path)

        return output_path, totals
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def get_exe_path():
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return os.path.abspath(__file__)


class PurgeSaverApp:
    def __init__(self, root):
        self.root = root
        self.root.title("InfillPurgeSaver v1.1 - 1-Click Bambu AMS Waste Reducer")
        self.root.geometry("580x620")
        self.root.resizable(False, False)
        self.root.configure(bg="#181A1B")

        self.last_output_path = None
        self.allow_inner_var = tk.BooleanVar(value=False)

        self._build_ui()

        if HAS_DND:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self.on_drop)

        if len(sys.argv) > 1 and os.path.exists(sys.argv[1]) and sys.argv[1].lower().endswith(".3mf"):
            self.root.after(200, lambda: self.start_processing(sys.argv[1]))

    def _build_ui(self):
        bg = "#181A1B"
        card_bg = "#222526"
        accent = "#00AE42"
        text_fg = "#F2F2F2"
        muted_fg = "#9EA4A8"

        header = tk.Frame(self.root, bg=bg)
        header.pack(fill="x", padx=22, pady=(16, 8))

        tk.Label(
            header, text="InfillPurgeSaver", font=("Segoe UI", 18, "bold"),
            bg=bg, fg=text_fg
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Reroutes AMS color-swap poop into hidden infill automatically on every slice.",
            font=("Segoe UI", 9), bg=bg, fg=muted_fg
        ).pack(anchor="w", pady=(2, 0))

        # CARD 1: 1-Click Slicer Plugin Setup (Zero Extra Steps!)
        plugin_frame = tk.Frame(self.root, bg=card_bg, highlightbackground=accent, highlightthickness=1)
        plugin_frame.pack(fill="x", padx=22, pady=6)

        tk.Label(
            plugin_frame,
            text="RECOMMENDED: 1-Time Bambu Studio Plugin Setup (Zero Extra Steps)",
            font=("Segoe UI", 9, "bold"), bg=card_bg, fg=accent
        ).pack(anchor="w", padx=14, pady=(10, 4))

        steps_text = (
            "1. Click 'Copy Script Path' below.\n"
            "2. In Bambu Studio: turn on Advanced -> Process -> Others -> Post-processing Scripts.\n"
            "3. Paste the path & save preset. Now every time you click 'Slice Plate', it runs automatically!"
        )
        tk.Label(
            plugin_frame, text=steps_text, font=("Segoe UI", 8.5),
            bg=card_bg, fg=text_fg, justify="left"
        ).pack(anchor="w", padx=14, pady=(0, 8))

        path_row = tk.Frame(plugin_frame, bg=card_bg)
        path_row.pack(fill="x", padx=14, pady=(0, 12))

        self.script_cmd_var = tk.StringVar(value=self._build_cli_command())
        path_entry = tk.Entry(
            path_row, textvariable=self.script_cmd_var, font=("Consolas", 8.5),
            bg="#121415", fg=muted_fg, relief="flat", readonlybackground="#121415", state="readonly"
        )
        path_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))

        self.copy_btn = tk.Button(
            path_row, text="Copy Script Path", font=("Segoe UI", 9, "bold"),
            bg=accent, fg="white", activeforeground="white", activebackground="#009438",
            relief="flat", cursor="hand2", padx=14, pady=4, command=self.copy_script_path
        )
        self.copy_btn.pack(side="right")

        # Settings Card (Applies to both Plugin CLI arguments & Manual Drag-and-Drop)
        settings_frame = tk.Frame(self.root, bg=card_bg, highlightbackground="#383C3E", highlightthickness=1)
        settings_frame.pack(fill="x", padx=22, pady=6)

        row1 = tk.Frame(settings_frame, bg=card_bg)
        row1.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(
            row1, text="Nozzle Prime Safety Buffer (mm):",
            font=("Segoe UI", 9, "bold"), bg=card_bg, fg=text_fg
        ).pack(side="left")
        self.prime_val_label = tk.Label(
            row1, text="12 mm (Recommended)", font=("Segoe UI", 9), bg=card_bg, fg=accent
        )
        self.prime_val_label.pack(side="right")

        self.prime_slider = tk.Scale(
            settings_frame, from_=0, to=25, orient="horizontal",
            bg=card_bg, fg=text_fg, highlightthickness=0, troughcolor="#181A1B",
            activebackground=accent, showvalue=False, command=self._on_setting_change
        )
        self.prime_slider.set(12)
        self.prime_slider.pack(fill="x", padx=14, pady=(0, 4))

        chk = tk.Checkbutton(
            settings_frame,
            text="Also allow flushing into Inner Walls (more savings, requires 3+ wall loops)",
            variable=self.allow_inner_var,
            font=("Segoe UI", 8.5),
            bg=card_bg, fg=muted_fg, selectcolor="#181A1B",
            activebackground=card_bg, activeforeground=text_fg,
            command=lambda: self._on_setting_change(self.prime_slider.get())
        )
        chk.pack(anchor="w", padx=12, pady=(0, 8))

        # CARD 2: Optional Manual Drag & Drop Test
        drop_frame = tk.Frame(self.root, bg=card_bg, highlightbackground="#383C3E", highlightthickness=1)
        drop_frame.pack(fill="x", padx=22, pady=6)

        drop_label = (
            "OR Manual Test: Drop a sliced .gcode.3mf here (or click to browse)"
            if HAS_DND else
            "OR Manual Test: Click to select a sliced .gcode.3mf file"
        )
        self.drop_btn = tk.Button(
            drop_frame,
            text=drop_label,
            font=("Segoe UI", 9.5, "bold"),
            bg="#2C3032",
            fg=text_fg,
            activebackground="#383C3E",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            pady=12,
            command=self.browse_file,
        )
        self.drop_btn.pack(fill="x", padx=12, pady=10)

        # Before / After Results Dashboard
        stats_frame = tk.Frame(self.root, bg=card_bg, highlightbackground="#383C3E", highlightthickness=1)
        stats_frame.pack(fill="x", padx=22, pady=6)

        cols = tk.Frame(stats_frame, bg=card_bg)
        cols.pack(fill="x", padx=14, pady=8)

        self.orig_var = tk.StringVar(value="-- g")
        self.new_var = tk.StringVar(value="-- g")
        self.saved_var = tk.StringVar(value="-- g (0%)")

        for title, var, color in [
            ("Original Poop", self.orig_var, "#E06C75"),
            ("New Poop", self.new_var, "#E5C07B"),
            ("Total Saved", self.saved_var, accent),
        ]:
            box = tk.Frame(cols, bg=card_bg)
            box.pack(side="left", expand=True, fill="x")
            tk.Label(box, text=title, font=("Segoe UI", 8), bg=card_bg, fg=muted_fg).pack()
            tk.Label(box, textvariable=var, font=("Segoe UI", 12, "bold"), bg=card_bg, fg=color).pack()

        # Log Box
        self.log_text = tk.Text(
            self.root, height=3, bg="#121415", fg=muted_fg,
            font=("Consolas", 8.5), relief="flat", padx=10, pady=6, state="disabled"
        )
        self.log_text.pack(fill="x", padx=22, pady=(4, 8))
        self.log("Ready! Copy the script path into Bambu Studio for automatic slicing.")

        # Bottom Action Buttons
        btn_row = tk.Frame(self.root, bg=bg)
        btn_row.pack(fill="x", padx=22, pady=(0, 14))

        self.open_folder_btn = tk.Button(
            btn_row, text="Open Output Folder", font=("Segoe UI", 9, "bold"),
            bg="#2C3032", fg=text_fg, relief="flat", padx=12, pady=6,
            state="disabled", command=self.open_output_folder
        )
        self.open_folder_btn.pack(side="left")

        self.open_bambu_btn = tk.Button(
            btn_row, text="Preview in Bambu Studio", font=("Segoe UI", 9, "bold"),
            bg="#2C3032", fg=accent, relief="flat", padx=12, pady=6,
            state="disabled", command=self.open_in_bambu
        )
        self.open_bambu_btn.pack(side="right")

    def _build_cli_command(self):
        exe = get_exe_path()
        prime = int(self.prime_slider.get()) if hasattr(self, "prime_slider") else 12
        inner_flag = " --inner" if (hasattr(self, "allow_inner_var") and self.allow_inner_var.get()) else ""
        if getattr(sys, "frozen", False):
            return f'"{exe}" --prime {prime}{inner_flag}'
        return f'"{sys.executable}" "{exe}" --prime {prime}{inner_flag}'

    def _on_setting_change(self, val):
        v = int(float(val))
        tag = " (Recommended)" if 10 <= v <= 15 else (" (Risky)" if v < 5 else "")
        self.prime_val_label.config(text=f"{v} mm{tag}")
        self.script_cmd_var.set(self._build_cli_command())

    def copy_script_path(self):
        cmd = self._build_cli_command()
        self.root.clipboard_clear()
        self.root.clipboard_append(cmd)
        self.copy_btn.config(text="Copied!")
        self.log("Copied command to clipboard! Paste into Bambu Studio -> Others -> Post-processing Scripts.")
        self.root.after(2000, lambda: self.copy_btn.config(text="Copy Script Path"))

    def log(self, msg):
        self.log_text.config(state="normal")
        self.log_text.insert("end", f"> {msg}\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def browse_file(self):
        path = filedialog.askopenfilename(
            title="Select Bambu Studio Sliced .gcode.3mf File",
            filetypes=[("Bambu Sliced 3MF", "*.gcode.3mf *.3mf")]
        )
        if path:
            self.start_processing(path)

    def on_drop(self, event):
        raw = event.data.strip()
        if raw.startswith("{") and raw.endswith("}"):
            raw = raw[1:-1]
        self.start_processing(raw)

    def start_processing(self, file_path):
        self.drop_btn.config(state="disabled", text="Processing G-code...")
        prime = self.prime_slider.get()
        allow_inner = self.allow_inner_var.get()

        def worker():
            try:
                out_path, stats = process_3mf(
                    file_path,
                    safety_prime_mm=prime,
                    allow_inner_walls=allow_inner,
                    log_cb=lambda m: self.root.after(0, lambda: self.log(m)),
                )
                self.root.after(0, lambda: self._on_success(out_path, stats))
            except Exception as err:
                msg = str(err)
                self.root.after(0, lambda: self._on_error(msg))

        threading.Thread(target=worker, daemon=True).start()

    def _on_success(self, out_path, stats):
        self.last_output_path = out_path
        orig_g = stats["orig_g"]
        new_g = stats["new_g"]
        saved_g = stats["saved_g"]
        pct = (saved_g / orig_g * 100.0) if orig_g > 0 else 0.0

        self.orig_var.set(f"{orig_g:.1f} g")
        self.new_var.set(f"{new_g:.1f} g")
        self.saved_var.set(f"{saved_g:.1f} g ({pct:.0f}%)")

        self.log(f"Modified {stats['layers_modified']} swap layers. Saved {saved_g:.1f}g ({stats['saved_mm']:.0f}mm)!")
        self.log(f"Saved: {os.path.basename(out_path)}")

        self.drop_btn.config(
            state="normal",
            text="OR Manual Test: Drop another .gcode.3mf here" if HAS_DND else "OR Manual Test: Select Another .gcode.3mf"
        )
        self.open_folder_btn.config(state="normal")
        self.open_bambu_btn.config(state="normal")

    def _on_error(self, err_msg):
        first_line = err_msg.splitlines()[0] if err_msg else "Unknown error"
        self.log(f"ERROR: {first_line}")
        self.drop_btn.config(
            state="normal",
            text="OR Manual Test: Drop a sliced .gcode.3mf here" if HAS_DND else "OR Manual Test: Select a sliced .gcode.3mf"
        )
        messagebox.showerror("Processing Error", err_msg)

    def open_output_folder(self):
        if self.last_output_path and os.path.exists(self.last_output_path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_output_path)])

    def open_in_bambu(self):
        if self.last_output_path and os.path.exists(self.last_output_path):
            os.startfile(self.last_output_path)


def run_cli_postprocessor(args):
    # Bambu Studio passes the temporary .gcode file path as the final argument
    gcode_file = None
    prime_mm = 12.0
    allow_inner = False

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--prime" and i + 1 < len(args):
            try:
                prime_mm = float(args[i + 1])
            except ValueError:
                pass
            i += 2
            continue
        elif arg == "--inner":
            allow_inner = True
            i += 1
            continue
        elif os.path.isfile(arg) and arg.lower().endswith(".gcode"):
            gcode_file = arg
        i += 1

    if gcode_file:
        process_raw_gcode_in_place(
            gcode_file,
            safety_prime_mm=prime_mm,
            allow_inner_walls=allow_inner,
        )
        return True
    return False


if __name__ == "__main__":
    # Silent background mode when triggered by Bambu Studio's Post-processing Scripts
    if len(sys.argv) > 1 and run_cli_postprocessor(sys.argv[1:]):
        sys.exit(0)

    # Interactive UI mode when double-clicked by the user
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    app = PurgeSaverApp(root)
    root.mainloop()
