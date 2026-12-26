@echo off
chcp 65001 >nul
setlocal
title KotOR 2 Autoplay - Lanceur Rapide
cd /d "%~dp0"

echo ============================================================
echo   KotOR 2 Autoplay (Mistral 5 Nano / Basalt + Driver v2.2)
echo   Arret propre immediat a tout moment : touche F12 ou Pause
echo ============================================================
echo.

echo [1/3] Verification du serveur pilote bureau (127.0.0.1:8081)...
python -B -c "import requests, sys; sys.exit(0 if requests.get('http://127.0.0.1:8081/health', timeout=2).status_code == 200 else 1)" 2>nul
if not errorlevel 1 goto :driver_ok

echo   -^> Lancement de start_driver_server.bat...
start "KotOR 2 Driver (8081)" cmd /c "%~dp0start_driver_server.bat"
set /a D_TRIES=0

:wait_driver
timeout /t 1 /nobreak >nul
python -B -c "import requests, sys; sys.exit(0 if requests.get('http://127.0.0.1:8081/health', timeout=2).status_code == 200 else 1)" 2>nul
if not errorlevel 1 goto :driver_ok
set /a D_TRIES+=1
if %D_TRIES% GEQ 30 goto :driver_fail
goto :wait_driver

:driver_fail
echo [ERREUR] Le serveur pilote bureau n'a pas repondu sur :8081.
pause
exit /b 1

:driver_ok
echo   -^> Pilote bureau PRET sur http://127.0.0.1:8081
echo.

echo [2/3] Verification de Basalt / Mistral 5 Nano (127.0.0.1:8080)...
python -B -c "import requests, sys; sys.exit(0 if requests.get('http://127.0.0.1:8080/health', timeout=2).json().get('loaded') else 1)" 2>nul
if not errorlevel 1 goto :basalt_ok

echo   -^> Lancement de start_basalt_autoplay.bat (chargement du modele en cours)...
start "Basalt Mistral 5 Nano (8080)" cmd /c "%~dp0start_basalt_autoplay.bat"
set /a B_TRIES=0

:wait_basalt
timeout /t 3 /nobreak >nul
python -B -c "import requests, sys; r = requests.get('http://127.0.0.1:8080/health', timeout=2).json(); p = r.get('percent'); print(f'   ... chargement Basalt ({p}%%)' if p is not None else '   ... attente Basalt', flush=True); sys.exit(0 if r.get('loaded') else 1)" 2>nul
if not errorlevel 1 goto :basalt_ok
set /a B_TRIES+=1
if %B_TRIES% GEQ 100 goto :basalt_fail
goto :wait_basalt

:basalt_fail
echo [ERREUR] Basalt n'a pas fini de charger dans les 5 minutes.
pause
exit /b 1

:basalt_ok
echo   -^> Basalt Mistral 5 Nano PRET sur http://127.0.0.1:8080
echo.

echo [3/3] Que veux-tu lancer ?
echo   [1] Nouvelle partie + creation de personnage puis campagne autonome continue
echo   [2] Continuer / jouer la partie en cours (campagne continue)
echo   [3] Diagnostic systeme uniquement (autoplay.py doctor)
echo   [4] Demander l'arret propre d'une campagne en cours (autoplay.py stop)
echo.
set /p CHOICE="Choix [1/2/3/4, defaut=1] : "
if "%CHOICE%"=="" set CHOICE=1

if "%CHOICE%"=="1" goto :run_new_game
if "%CHOICE%"=="2" goto :run_continue
if "%CHOICE%"=="3" goto :run_doctor
if "%CHOICE%"=="4" goto :run_stop
echo Choix invalide : %CHOICE%
goto :end

:run_new_game
echo.
echo --- Lancement Nouvelle partie + Creation de personnage ---
python -B autoplay.py new-game
if errorlevel 1 goto :end
echo.
echo --- Creation terminee : passage a la boucle de jeu autonome continue ---
python -B autoplay.py run --continuous --goal "Explorer, dialoguer et progresser dans KotOR 2"
goto :end

:run_continue
echo.
echo --- Lancement boucle de jeu autonome continue ---
python -B autoplay.py run --continuous --goal "Explorer, dialoguer et progresser dans KotOR 2"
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
