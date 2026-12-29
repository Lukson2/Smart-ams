# InfillPurgeSaver for Bambu Lab AMS (v1.1)

**Turn AMS color-swap poop into your model's hidden infill—automatically every time you click Slice.**

InfillPurgeSaver is a lightweight desktop plugin for Bambu Studio (X1C, P1S, P1P, A1, A1 Mini) that cuts multicolor purge waste ("poop") by routing transition filament strictly into your model's internal infill—while keeping your outer walls clean.

## 1-Time Setup (Zero Extra Steps Per Print!)
1. Download **`InfillPurgeSaver.exe`** from the **[Releases](../../releases)** tab and put it in a permanent folder (e.g., `C:\Tools\InfillPurgeSaver.exe`).
2. Double-click **`InfillPurgeSaver.exe`** once and click the green **"Copy Script Path"** button.
3. Open **Bambu Studio**:
   - Turn on the **Advanced** toggle next to *Process*.
   - Go to **Process -> Others -> Post-processing Scripts**.
   - Paste the copied path into the box and save your process preset!

**That's it!** Every time you click **Slice Plate** in Bambu Studio, InfillPurgeSaver runs silently in half a second, routes the purge into your infill, and shows the updated preview right inside Bambu Studio—no exporting or dragging files required.

*(Prefer manual control? You can still drag and drop any `.gcode.3mf` file directly onto the window to inspect Before/After gram savings).*

## Recommended Slicer Settings
- **Wall loops:** **3 or 4** (prevents dark infill from shadowing through light outer walls).
- **Sparse infill density:** **20–35%** (Gyroid or Grid works great).

## How to Build the `.exe` From Source
1. Extract this folder anywhere on Windows.
2. Double-click **`build_exe.bat`**.
3. Grab **`InfillPurgeSaver.exe`** from the `dist/` folder.
