@echo off
setlocal
set "PROJECT_ROOT=%~dp0"
cd /d "%PROJECT_ROOT%"

echo [Kotor2-autoplay] Starting KotOR 2 Driver Server on 127.0.0.1:8081
python -B driver\kotor2_driver_server.py --host 127.0.0.1 --port 8081
endlocal
