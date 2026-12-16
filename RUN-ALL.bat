@echo off
setlocal
cd /d "%~dp0"
echo ======================================================================
echo   Pi Legion Setup - One-Click Runner
echo ======================================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0RUN-ALL.ps1" %*
set EXITCODE=%ERRORLEVEL%
echo.
if %EXITCODE% EQU 0 (
    echo [DONE] RUN-ALL completed successfully.
) else if %EXITCODE% EQU 10 (
    echo [ACTION REQUIRED] Follow the manual step shown above, then double-click RUN-ALL.bat again.
) else (
    echo [ERROR] RUN-ALL exited with code %EXITCODE%. See output above.
)
echo.
pause
exit /b %EXITCODE%
