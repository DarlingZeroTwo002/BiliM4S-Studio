@echo off
pushd "%~dp0"
echo ============================================
echo   BiliM4S Studio - PyInstaller Build Script
echo ============================================

set "PY_EXE=python"
python --version >nul 2>&1
if errorlevel 1 (
    if exist "E:\python\python.exe" (
        set "PY_EXE=E:\python\python.exe"
    )
)

echo [INFO] Using Python: %PY_EXE%
"%PY_EXE%" -m PyInstaller --noconfirm "BiliM4S_Studio.spec"

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Please check the output above.
) else (
    echo.
    echo [SUCCESS] Standalone executable created at dist\BiliM4S_Studio.exe
)
pause
