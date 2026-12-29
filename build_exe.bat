@echo off
title InfillPurgeSaver EXE Builder (v1.1)
echo ============================================
echo  Building InfillPurgeSaver.exe (Dual-Mode)
echo ============================================
echo.
python -m pip install --upgrade pip pyinstaller tkinterdnd2
echo.
pyinstaller --onefile --noconsole --collect-all tkinterdnd2 --name InfillPurgeSaver InfillPurgeSaver.py
echo.
if exist "dist\InfillPurgeSaver.exe" (
    echo SUCCESS! Your standalone EXE is ready in the 'dist' folder.
    explorer dist
) else (
    echo BUILD FAILED. Make sure Python is installed and added to PATH.
)
pause
