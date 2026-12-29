# InfillPurgeSaver for Bambu Lab AMS (v1.2)

InfillPurgeSaver shortens the filament-change purge ("poop") when Bambu Studio already prints enough hidden infill straight after the change. The old color left in the nozzle goes into that infill instead of the chute.

> **Not yet proven on a printer.** v1.2 is tested with synthetic G-code only. Check the result in a G-code viewer and start with a small test print.
> **Do not print files made with v1.1.** It could print walls in the wrong filament.

## What it does and does not do
- It never moves anything. Every line prints in the slicer's order, with the slicer's filament.
- It only counts **sparse infill** in the **new filament**, printed **after the swap and before anything visible** on that layer.
- It always keeps at least 24 mm of purge per swap, plus the final top-up after cooling.
- It leaves a swap alone when it is unsure: unknown flush volumes, multi-nozzle printers, or a purge Bambu Studio already shortened.
- **With walls printed before infill, it saves little or nothing.** Set the wall/infill order to print infill first to give it something to use.

Bambu Studio has its own option, [flush into objects' infill](https://wiki.bambulab.com/en/software/bambu-studio/reduce-wasting-during-filament-change), which does a similar job inside the slicer. Use one or the other. If the built-in option is on, this tool changes nothing.

Avoid transparent filament, because mixed-color infill can show through.

## 1-Time Setup (Zero Extra Steps Per Print!)
1. Download **`InfillPurgeSaver.exe`** from the **[Releases](../../releases)** tab and put it in a permanent folder (e.g., `C:\Tools\InfillPurgeSaver.exe`).
2. Double-click **`InfillPurgeSaver.exe`** once and click the green **"Copy Script Path"** button.
3. Open **Bambu Studio**:
   - Turn on the **Advanced** toggle next to *Process*.
   - Go to **Process -> Others -> Post-processing Scripts**.
   - Paste the copied path into the box and save your process preset!

Every time you click **Slice Plate** in Bambu Studio, InfillPurgeSaver runs silently on the sliced G-code. The preview may still show the original, so check the exported file. A line at the end of the G-code says how many swaps were trimmed.

*(Prefer manual control? You can still drag and drop any `.gcode.3mf` file directly onto the window to see the before/after grams and why any swaps were left alone).*

## Recommended Slicer Settings
- **Wall loops:** **3 or 4** (prevents dark infill from shadowing through light outer walls).
- **Sparse infill density:** **20–35%** (Gyroid or Grid works great).
- **Wall/infill order:** infill first.

## How to Build the `.exe` From Source
1. Extract this folder anywhere on Windows.
2. Double-click **`build_exe.bat`**.
3. Grab **`InfillPurgeSaver.exe`** from the `dist/` folder.

## Tests
`python -m unittest discover -s tests` needs only Python. The tests replay synthetic G-code through a small printer simulator and compare filament, position and amount for every printed line.
