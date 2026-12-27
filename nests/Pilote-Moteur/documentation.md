# Documentation — Pilote-Moteur

Ce nid d'ingenierie Trieste est l'unique source de verite pour la couche bas niveau Windows, DirectInput, vision/diff, telemetrie `telemetry_dev` v3 et walkmesh (`driver/` et `core/kotor_io.py`). Il n'est **pas** un agent Mistral appele pendant le jeu (`ALL_NESTS`).

## Fichiers couverts

- `driver/kotor2_driver.py` : facade principale (injection Win32/DirectInput, captures `mss`, `detect_ui_mode`, `scan_list_titles`, lecture `game_state.txt` / journaux, navigation walkmesh et macros UI).
- `driver/kotor2_driver_server.py` : serveur HTTP `127.0.0.1:8081` sur le bureau interactif + thread de surveillance clavier global `F12` / `Pause` (`GetAsyncKeyState`).
- `driver/sector_map.py` : extraction walkmesh `.wok`/`.are`/`.git` via PyKotor et grille sectorisee.
- `driver/basalt_vision.py` : utilitaires image/encodage pour Basalt Vision.
- `core/kotor_io.py` : lecture binaire rapide `.tlk`, `.2da`, `.jrl`, `.ifo` et patching `savenfo.res`.

## Invariants critiques Windows & Moteur Odyssey (appris en live)

1. **Multi-ecran 4K & DPI 150 %** :
   - `_enable_dpi_awareness()` (`SetProcessDpiAwareness(2)`) doit s'executer **des l'import** de `kotor2_driver.py` (avant tout appel `GetSystemMetrics` ou `mss`, car `mss.mss()` bascule silencieusement le processus en DPI-aware).
   - `_move_cursor_abs()` doit normaliser sur le **bureau virtuel** (`SM_XVIRTUALSCREEN..SM_CYVIRTUALSCREEN`) avec le flag `MOUSEEVENTF_VIRTUALDESK` (`0x4000`). Sans ce flag, Windows clampe tout clic destine au 2e ecran (`x >= 3840`) sur le bord droit de l'ecran principal (`x = 3839`).
2. **Timing de clic Odyssey (annulation de hit-test)** :
   - Le moteur GUI Odyssey verifie que le curseur est **encore dans le rectangle du bouton** lors de la frame jeu qui traite `LEFTUP`. Deplacer le curseur (ex. parking en `(40, 40)`) `0 ms` apres `LEFTUP` annule le clic ! Toujours attendre `>= 0.35 s` (`1.2 s` sur `new_game`) avant de deplacer le curseur.
3. **Popups et boutons KotOR 2 sans focus clavier** :
   - Menu principal (`MAIN_MENU`) : ignore `Enter` ; clic souris requis (`(620, 355)` / `(620, 345)` en `1024x768`).
   - Ecran Dons (`feats`) : `Enter` clique `OK` (alerte si `DONS RESTANTS > 0`), `right` passe au rang II (colonne 2) et n'ajoute **jamais** le don ; seul le clic sur *Ajouter/Choisir Don* `(708, 618)` (`macro("select_feat")`) ajoute le don.
   - Notifications didacticielles HUD en jeu : leur bouton `[ OK ]` a une **bordure blanche** (aucun focus clavier, `Enter` est ignore et `Esc` ouvre *Options*) ; utiliser `macro("dismiss_popup")` qui clique `(500, 573)`.
4. **Compatibilite a chaud avec `:8081`** :
   - `run_ui_macro()` et `scan_list_titles()` composent leurs actions via `do_click`, `do_press` et `do_capture` (routes elementaires deja exposees par `:8081`), ce qui permet d'ajouter ou d'ajuster une macro sans redemarrer `kotor2_driver_server.py`.
