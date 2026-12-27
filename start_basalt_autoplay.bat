@echo off
setlocal
set "PROJECT_ROOT=%~dp0"
set "BASALT_EXE=D:\Basalt\basalt-v0.10.0-ampere.2-windows-x64\bin\basalt.exe"
set "CONFIG_PATH=%PROJECT_ROOT%config\basalt_autoplay.json"

echo [Kotor2-autoplay] Starting Basalt server with %CONFIG_PATH%
"%BASALT_EXE%" serve --config "%CONFIG_PATH%"
if errorlevel 1 (
    echo.
    echo [ERREUR] Basalt s'est arrete avec le code %errorlevel%.
    pause
)
endlocal
