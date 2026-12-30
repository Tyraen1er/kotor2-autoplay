@echo off
chcp 65001 >nul
setlocal
title KotOR 2 Autoplay - Lanceur Rapide
cd /d "%~dp0"

echo ============================================================
echo   KotOR 2 Autoplay (Mistral 5 Nano / Basalt + Driver v2.3)
echo   Arret propre immediat a tout moment : touche F12 ou Pause
echo ============================================================
echo.
echo Que veux-tu lancer ?
echo   [1] Nouvelle partie + creation de personnage puis campagne autonome continue
echo   [2] Continuer / jouer la partie en cours (campagne continue)
echo   [3] Diagnostic systeme uniquement (autoplay.py doctor)
echo   [4] Demander l'arret propre d'une campagne en cours
echo.
set /p CHOICE="Choix [1/2/3/4, defaut=1] : "
if "%CHOICE%"=="" set CHOICE=1

if "%CHOICE%"=="3" goto :run_doctor
if "%CHOICE%"=="4" goto :run_stop
if "%CHOICE%"=="1" goto :ensure_services
if "%CHOICE%"=="2" goto :ensure_services
echo Choix invalide : %CHOICE%
goto :end

:ensure_services
python -B launcher.py begin
if errorlevel 1 goto :end
powershell.exe -NoProfile -NonInteractive -Command "$apps = @(Get-Process -Name 'NVIDIA Broadcast' -ErrorAction SilentlyContinue); if ($apps.Count) { Write-Host 'Fermeture de NVIDIA Broadcast pour liberer la VRAM...'; Stop-Process -InputObject $apps -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 500; if (Get-Process -Name 'NVIDIA Broadcast' -ErrorAction SilentlyContinue) { exit 1 } }; exit 0"
if errorlevel 1 echo [ATTENTION] Fermeture de NVIDIA Broadcast non confirmee. Verifier la VRAM.
echo [1/2] Verification du serveur pilote bureau (127.0.0.1:8081)...
set /a D_TRIES=0
python -B -c "import requests; requests.get('http://127.0.0.1:8081/health', timeout=2)" 2>nul
if not errorlevel 1 goto :check_driver

echo   -^> Lancement de start_driver_server.bat...
start "KotOR 2 Driver (8081)" cmd /c "%~dp0start_driver_server.bat"

:wait_driver
timeout /t 1 /nobreak >nul
:check_driver
python -B -c "import sys, autoplay; sys.exit(0 if autoplay._check_driver_server_ready()[0] else 1)" 2>nul
if not errorlevel 1 goto :driver_ok
set /a D_TRIES+=1
if %D_TRIES% GEQ 30 goto :driver_fail
goto :wait_driver

:driver_fail
python -B launcher.py driver_fail
echo [ERREUR] Verifier le serveur :8081, le bureau interactif et la surveillance F12/Pause.
pause
exit /b 1

:driver_ok
echo   -^> Pilote bureau PRET sur http://127.0.0.1:8081
echo.

echo [2/2] Verification de Basalt / Mistral 5 Nano (127.0.0.1:8080)...
python -B -c "import requests, sys; r = requests.get('http://127.0.0.1:8080/health', timeout=2); sys.exit(0 if r.status_code == 200 and r.json().get('loaded') is True else 1)" 2>nul
if not errorlevel 1 goto :basalt_ok

python -B -c "import requests, sys; sys.exit(0 if requests.get('http://127.0.0.1:8080/health', timeout=2).status_code == 200 else 1)" 2>nul
if not errorlevel 1 (
    echo   -^> Serveur Basalt deja actif : attente de la fin du chargement du modele...
    set /a B_TRIES=0
    goto :wait_basalt
)

echo   -^> Lancement de start_basalt_autoplay.bat (chargement du modele en cours)...
start "Basalt Mistral 5 Nano (8080)" cmd /c "%~dp0start_basalt_autoplay.bat"
set /a B_TRIES=0

:wait_basalt
timeout /t 3 /nobreak >nul
python -B -c "import requests, sys; resp = requests.get('http://127.0.0.1:8080/health', timeout=2); r = resp.json(); p = r.get('percent'); print(f'   ... chargement Basalt ({p}%%)' if p is not None else '   ... attente Basalt', flush=True); sys.exit(0 if resp.status_code == 200 and r.get('loaded') is True else 1)" 2>nul
if not errorlevel 1 goto :basalt_ok
set /a B_TRIES+=1
if %B_TRIES% GEQ 100 goto :basalt_fail
goto :wait_basalt

:basalt_fail
python -B launcher.py basalt_fail
echo [ERREUR] Basalt n'a pas fini de charger dans les 5 minutes.
pause
exit /b 1

:basalt_ok
echo   -^> Basalt Mistral 5 Nano PRET sur http://127.0.0.1:8080

if "%CHOICE%"=="1" goto :run_new_game
if "%CHOICE%"=="2" goto :run_continue
goto :end

:run_new_game
echo.
echo --- Lancement Nouvelle partie + Creation de personnage ---
python -B launcher.py new-game
if "%ERRORLEVEL%"=="3" (
    echo.
    echo [INFO] Une partie est deja ouverte dans KotOR 2 ^(ALREADY_IN_GAME^).
    echo        Utilise le choix [2] pour continuer la partie en cours, ou reviens au menu principal du jeu.
    goto :end
)
if errorlevel 1 goto :end
echo.
echo --- Creation terminee : passage a la boucle de jeu autonome continue ---
python -B launcher.py run --continuous --goal "Explorer, dialoguer et progresser dans KotOR 2"
goto :end

:run_continue
echo.
echo --- Lancement boucle de jeu autonome continue (lancement auto KotOR 2 si ferme) ---
python -B launcher.py run --continuous --auto-launch --goal "Explorer, dialoguer et progresser dans KotOR 2"
if "%ERRORLEVEL%"=="4" (
    echo.
    echo [INFO] Impossible de lancer ou charger KotOR 2 ^(GAME_NOT_RUNNING^).
    echo        Verifie que Steam/KotOR 2 demarre correctement ou utilise le choix [1] pour une nouvelle partie.
)
goto :end

:run_doctor
echo.
python -B autoplay.py doctor
goto :end

:run_stop
echo.
python -B autoplay.py stop
goto :end

:end
echo.
pause
endlocal
