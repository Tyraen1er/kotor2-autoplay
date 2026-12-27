# Definition

Maintenir et modulariser le pilote bas niveau Windows/DirectInput, le serveur HTTP :8081, la calibration UI 1024x768, l'extraction walkmesh PyKotor et l'interface telemetry_dev v3 du moteur Odyssey.

## Lasting features

- [x] Injection clavier/souris compatible DirectInput (`SendInput` hardware scancodes) et bureau virtuel multi-ecran DPI-aware (`SetProcessDpiAwareness(2)`, `MOUSEEVENTF_VIRTUALDESK`).
- [x] Serveur pilote HTTP local (`127.0.0.1:8081`) sur le bureau interactif Windows avec surveillance globale des touches `F12` et `Pause` pour l'arret propre d'urgence (`HTTP 423`, relachement des touches et mise en pause securisee).
- [x] Lecture temps reel de `game_state.txt` (`telemetry_dev` v3 : coordonnees, pause, combat, dialogues `dlg_*`, equipe `party*`), `combat_log.txt` et `feedback_log.txt`.
- [x] Detection fiable du mode d'interface (`MAIN_MENU`, `LOADING`, `DIALOGUE_OR_CUTSCENE`, `CHARGEN`, `HUD_INGAME`, `MODAL_GUI`), planche-contact clavier sans LLM (`scan_list_titles`) et macros UI auto-scalees (`new_game`, `select_feat`, `recommended_feat`, `dismiss_popup`, `quicksave`, `equip_slot`, `load_first_save`).
- [x] Extraction dynamique de cartes walkmesh sectorisees via PyKotor (`driver/sector_map.py`) et navigation par impulsions sans LLM (`navigate_to`, `advance_and_scan`).
- [ ] Decoupage interne de `driver/kotor2_driver.py` en sous-modules thematiques (`win32_input`, `vision_ui`, `telemetry_logs`, `navigation_macros`) tout en conservant 100 % des re-exports publics pour la compatibilite ascendante.

## Working rules

- Toujours executer Python avec `-B` (`sys.dont_write_bytecode = True`) : aucun dossier `__pycache__` dans le depot.
- Ne jamais modifier les sauvegardes utilisateur `cloudsaves/50430446/000000..000008` ; utiliser exclusivement `000099 - TEST_AUTO` pour les tests d'ecriture.
- Sur le moteur Odyssey, ne jamais deplacer le curseur souris hors d'un bouton dans la meme frame que `MOUSEEVENTF_LEFTUP` (laisser >= 0.35 s a 1.2 s avant de garer le curseur).
- Toute nouvelle coordonnee UI `1024x768` doit passer par `menu_click` (ou mise a l'echelle proportionnelle `client_size`) pour supporter les autres tailles de fenetre.

## One-off tasks

- Extraire progressivement les sous-modules de `driver/kotor2_driver.py` (~2 650 lignes) derriere une facade `kotor2_driver.py` sans casser les imports existants ni le serveur `:8081` a chaud.
