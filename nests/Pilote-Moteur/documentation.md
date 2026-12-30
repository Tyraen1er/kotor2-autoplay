# Documentation — Pilote-Moteur

Ce nid d'ingenierie Trieste est l'unique source de verite pour la couche bas niveau Windows, DirectInput, vision/diff, telemetrie `telemetry_dev` v3, cartes sectorisees et preparation de sauvegarde jetable (`driver/` et `core/kotor_io.py`). Il n'est **pas** un agent Mistral appele pendant le jeu (`ALL_NESTS`).

## Fichiers couverts

- `driver/kotor2_driver.py` : facade publique (re-export 100 % compatible + CLI `argparse`). Unifie `sys.modules["kotor2_driver"]` et `sys.modules["driver.kotor2_driver"]` sur le meme objet module.
  - `driver/_win32_input.py` : DPI awareness, `SCANCODES`, `SendInput` Win32/DirectInput, bureau virtuel multi-ecran (`_move_cursor_abs`), gestion fenetres, interruption immediate (`StoppedByUser`, `is_stop_requested`, `interruptible_sleep`) et wrappers HTTP `:8081` (`resolve_remote_url(..., require_server=...)`, `do_*`, `do_capture` remontant explicitement le detail JSON sur HTTP 404).
  - `driver/_vision_ui.py` : captures `mss`, crops HD, `detect_ui_mode`, `locate_popup_ok_1024`, `screen_change`, sonde clavier (`probe_key`) et planche-contact (`scan_list_titles`).
  - `driver/_telemetry.py` : suivi incremental `combat_log.txt` / `feedback_log.txt` et lecture temps reel `game_state.txt` (`telemetry_dev` v3).
  - `driver/_macros_nav.py` : `smart_step`, `heartbeat`, `navigate_to`, `advance_and_scan`, `run_combat_rounds`, `scale_coords_1024`, `read_save_last_module` et macros UI interruptibles (`run_ui_macro`, dont `quicksave` confirme par nouvelle ecriture de `SAVEGAME.sav` + 2 lectures stables).
- `driver/kotor2_driver_server.py` : serveur HTTP `127.0.0.1:8081` sur le bureau interactif + thread de surveillance clavier global `F12` / `Pause` (`GetAsyncKeyState`, `_STOP_LOCK`, `hotkey_watcher_active` dans `/health`, `HTTP 423` sur toute sequence interrompue).
- `driver/sector_map.py` : extraction de cartes sectorisees `.are`/`.git`/`.ifo` via PyKotor, calibration Carte (`M`), planification A*, cles d'instance stables `poi_key`, resolution stricte exact vs partiel avec `exclude_keys`/`substituted`/`ambiguous_candidates`, et chemin dynamique `KOTOR2_AREA_MAP_PATH`.
- `driver/prepare_save.py` : clonage et patching securise (`savenfo.res`, `PARTYTABLE.res`, `SAVEGAME.sav`) exclusivement sur le slot jetable `000099 - TEST_AUTO` (`_assert_safe_target`).
- `driver/basalt_vision.py` : utilitaires capture (DPI-aware en mode autonome) et encodage HTTP pour Basalt Vision.
- `core/kotor_io.py` : lecture binaire read-only et caches disque `.tlk`, `.2da`, `.jrl`, `read_save_last_module` + `resolve_kotor_save_dir` (priorite au `LASTMODULE` lisible sur le nom du dossier), constantes `EQUIP_SLOTS_1024` et `capture_driver_crop_hd`.
- `tests/test_pilote_moteur.py` : tests unitaires dedies au perimetre (multi-ecran/DPI, scaling & macros UI, timing Odyssey, P0 #1 `quicksave`/`LASTMODULE`, P0 #2 arret immediat, P1 #4 homonymes/`KOTOR2_AREA_MAP_PATH`, P1 #8 `require_server`, garde-fou `prepare_save`).

## Architecture de la facade

Les sous-modules `_win32_input`, `_vision_ui`, `_telemetry` et `_macros_nav` resolvent les appels inter-modules et constantes patchables (`GAME_STATE_FILE`, `STOP_REQUEST_PATH`, `do_click`, `do_press`, `read_game_state`, `user32`, etc.) via la facade `_facade()` (`sys.modules["driver.kotor2_driver"]`). Cela garantit que tout monkeypatch sur `kotor2_driver` ou `driver.kotor2_driver` reste transparent.

## Invariants critiques Windows & Moteur Odyssey (appris en live)

1. **Multi-ecran 4K & DPI 150 %** :
   - `_enable_dpi_awareness()` (`SetProcessDpiAwareness(2)`) doit s'executer **des l'import** de `kotor2_driver.py` (avant tout appel `GetSystemMetrics` ou `mss`, car `mss.mss()` bascule silencieusement le processus en DPI-aware).
   - `_move_cursor_abs()` doit normaliser sur le **bureau virtuel** (`SM_XVIRTUALSCREEN..SM_CYVIRTUALSCREEN`) avec le flag `MOUSEEVENTF_VIRTUALDESK` (`0x4000`). Sans ce flag, Windows clampe tout clic destine au 2e ecran (`x >= 3840`) sur le bord droit de l'ecran principal (`x = 3839`).
2. **Timing de clic Odyssey (annulation de hit-test)** :
   - Le moteur GUI Odyssey verifie que le curseur est **encore dans le rectangle du bouton** lors de la frame jeu qui traite `LEFTUP`. Deplacer le curseur (ex. parking en `(40, 40)`) `0 ms` apres `LEFTUP` annule le clic ! Toujours attendre `>= 0.35 s` (`1.2 s` sur `new_game`) avant de deplacer le curseur.
3. **Popups et boutons KotOR 2 sans focus clavier** :
   - Menu principal (`MAIN_MENU`) : ignore `Enter` ; clic souris requis (`(620, 355)` / `(620, 345)` en `1024x768`).
   - Ecran Dons (`feats`) : `Enter` clique `OK` (alerte si `DONS RESTANTS > 0`), `right` passe au rang II (colonne 2) et n'ajoute **jamais** le don ; seul le clic sur *Ajouter/Choisir Don* `(708, 618)` (`macro("select_feat")`) ajoute le don.
   - Notifications HUD et popups didacticielles centrées en jeu : leur bouton unique `[ OK ]` (bordure blanche ou cyan, hauteur variable `y ≈ 400` sur une notification d'1 ligne type « Nouvelle entrée dans le journal » jusqu'à `y ≈ 445..573` sur un grand tutoriel, parfois empilées) n'a pas de focus clavier en `HUD_INGAME` (`Enter` est ignoré et `Esc` ouvre *Options*) ; `macro("dismiss_popup")` localise le rectangle réel du bouton via `locate_popup_ok_1024` (en rejetant les boîtes à 2 boutons `[ OK ] / [ ANNULER ]`) et ferme jusqu'à 3 popups empilées d'affilée (repli `(500, 573)` hors capture live).
4. **Compatibilite a chaud avec `:8081`** :
   - `run_ui_macro()` et `scan_list_titles()` composent leurs actions via `do_click`, `do_press` et `do_capture` (routes elementaires deja exposees par `:8081`), ce qui permet d'ajouter ou d'ajuster une macro sans redemarrer `kotor2_driver_server.py`.

## Navigation et caméra

Les cartes de schéma 2 conservent les alias d’objets et les pièces de la zone. Le pilote lit les faces praticables WOK depuis l’installation. Une surface connue qui ne fournit aucun passage donne `ROUTE_BLOCKED`. Le pilote ne coupe pas en ligne droite dans ce cas. Le graphe historique reste disponible en l’absence de surface.

En v5, valider le relevé entier, le tick final et la fraîcheur avant toute commande. Un cap caméra valide est exprimé en milliradians dans le repère du monde. La pause manuelle invalide le cap. Pour un panorama, lever uniquement cette pause, vérifier les nouvelles mesures et rétablir la pause si le contrôle est toujours sûr. F12 et Pause/Attn ont priorité. Les rotations passent par les commandes A et D, sans écriture mémoire. La calibration s’effectue sur les déplacements angulaires mesurés. Vérifications hors jeu avec `python -B -m unittest tests.test_spatial tests.test_objectives`.
