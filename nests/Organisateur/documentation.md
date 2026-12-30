# Documentation — Organisateur (KotOR 2 Autoplay)

## 1. Architecture globale

Le projet repose sur **un nid de gestion et huit rôles de jeu** (`ALL_NESTS` dans `core/paths.py`) partageant un unique serveur d'inférence local **Basalt-Ampere v0.10.0** (`D:\Basalt\basalt-v0.10.0-ampere.2-windows-x64\bin\basalt.exe`) servant `D:\Basalt\models\Mistral-5-Nano-Preview-MXFP4.basalt` (`http://127.0.0.1:8080`, `slots=1`), complétés par **2 nids Trieste d'ingénierie** (`Pilote-Moteur` et `Observabilite-Logs`).

- **Exclusion mutuelle RAM/VRAM** : un verrou fichier exclusif (`logs/runtime/active_mistral_agent.lock`, géré par `core/basalt_manager.py::SingleAgentLock` avec vérification de PID vivant) garantit qu'un seul agent Mistral tourne à tout instant. En mode production, `core/relay.py` exécute chaque nid dans un sous-processus Python court (`python -B -m core.run_nest_agent ...`) qui se termine après avoir écrit son rapport Markdown.
- **Configuration Basalt dédiée** : [config/basalt_autoplay.json](../../config/basalt_autoplay.json) (`max-context: 32768`, `kv: "int8"`, `vision: "dynamic"`, `spec: 4`, `vram-reserve-mib: 1024` (ne pas augmenter sur cette carte de 10 Go : à `2300`, Basalt refuse de charger le modèle, `not enough device memory for the expert tier` ; à `1024` il signale ~1,2 Go de VRAM manquants pour les buffers de prompt et les lit en fenêtres de décodage, soit 45-60 s par appel — c'est une limite de la carte, pas de la configuration), `ram-reserve-mib: 2048` (valeur par défaut de Basalt ; à `4096`, la garde RAM coupait les requêtes en `HTTP 500` dès que KotOR 2 et les sous-processus prenaient ~780 MiB après le chargement du modèle), `prompt-cache: 8`, `resident-budget-gib: 33`), validée par `basalt.exe config check` et `basalt.exe doctor`.
- **Pont Python unifié & Cache `pykotor`** : [core/paths.py](../../core/paths.py) active `sys.dont_write_bytecode = True` et injecte `C:\Users\emman\Desktop\dev\D20_Overhaul_KotOR_2\.venv\Lib\site-packages` dans `sys.path`. [core/kotor_io.py](../../core/kotor_io.py) centralise les constantes UI `EQUIP_SLOTS_1024` (slots à droite `x=640..790`), la résolution de sauvegarde active (`resolve_kotor_save_dir("latest", module_hint=...)`), les captures PNG HD du driver (`:8081/capture_crop`) et un cache JSON sur disque (`logs/runtime/cache/`) pour `dialog.tlk`, `baseitems.2da` et `global.jrl` (invalidation par taille + `mtime_ns`), évitant de reparser 12 Mo à froid dans chaque sous-processus spécialiste.
- Le client Basalt demande l’effort `max`, 4 096 tokens pour le Joueur, la création et les montées de niveau, et 8 192 pour les spécialistes et le Résolveur. Les captures Vision sont des PNG de 1 024 pixels de large au maximum.

## 2. Carte des 9 nids

| Nid | Rôle | Outils / Entrée principale |
| --- | --- | --- |
| `Organisateur` | Gouvernance globale, configuration, suivi | [app/index.html](app/index.html), `autoplay.py` |
| `Joueur` | Boucle temps réel KotOR 2 + `StuckDetector` | `nests/Joueur/content/player_agent.py`, `driver/` |
| `Resolveur` | Pile d’objectifs, arbitrage et consultation des spécialistes `<= 12 lignes` | `nests/Resolveur/content/solver_agent.py` |
| `Sondeur` | Centre de réflexion : élucide les commandes d'un écran inconnu au clavier (touche testée, mesure avant/après, conclusion mémorisée) | [nests/Sondeur/documentation.md](../Sondeur/documentation.md), `nests/Sondeur/content/probe_agent.py`, `core/ui_knowledge.py` |
| `Enigmes` | Énigmes, terminaux, codes, logique/math | `nests/Enigmes/content/tools.py` (`inspect_module_dialogs`, `solve_math_or_logic`, `capture_puzzle_hd`) |
| `Regles-Jeu` | Règles d20, tables `.2da`, journaux combat/feedback | `nests/Regles-Jeu/content/tools.py` (`detect_active_ruleset`, `query_game_2da`, `analyze_combat_and_feedback_logs`, `simulate_d20_exchange`) |
| `Equipement` | Inventaire, stats PJ, scoring loadout, plan `1024x768` | `nests/Equipement/content/tools.py` (`inspect_save_equipment_and_inventory`, `recommend_loadout`, `build_equip_macro_plan`) |
| `Navigation` | Carte multi-modules `.rim`/`.sav`, pathfinding A\*/Dijkstra | `nests/Navigation/content/tools.py` (`rebuild_live_module_map`, `plan_route`, `diagnose_movement_block`) |
| `Dialogues-Quetes` | Quêtes (`PARTYTABLE`/`global.jrl`), dialogues `.dlg`, captures HD | `nests/Dialogues-Quetes/content/tools.py` (`inspect_active_quests`, `search_module_dialogues`, `capture_dialogue_hd`) |
| `Pilote-Moteur` *(ingénierie)* | Pilote Win32/DirectInput, DPI/multi-écran, `:8081`, walkmesh, `telemetry_dev` v3 | [nests/Pilote-Moteur/documentation.md](../Pilote-Moteur/documentation.md), `driver/`, `core/kotor_io.py` |
| `Observabilite-Logs` *(ingénierie)* | Audit/rotation des sessions JSONL, santé des mémoires Mistral, tableau de bord Trieste | [nests/Observabilite-Logs/documentation.md](../Observabilite-Logs/documentation.md), [app/index.html](../Observabilite-Logs/app/index.html), `log_maintenance.py` |

## 3. Protocole de relais séquentiel (`kotor2-relay/v1`)

1. Organisateur gère le projet. En campagne, le Joueur envoie son observation initiale au Résolveur qui maintient la pile dans `objectives.json`. La boucle et ses preuves sont détaillées dans le [protocole de campagne](../../README.md#campagne-continue-et-répartition-des-décisions).
2. Chaque nid écrit son rapport dans `logs/sessions/<session_id>/reports/<seq:04d>_<emetteur>_to_<destinataire>.md` (résumé Markdown + bloc final JSON `kotor2-relay/v1`), recopié vers `logs/runtime/latest_report.md` et reflété dans `logs/runtime/relay_status.json`.
3. Le Résolveur attribue un seul objectif au Joueur. Les spécialistes reçoivent une question de leur domaine et peuvent décliner via `OUT_OF_SCOPE`. Les réorientations respectent le quota de trois consultations par incident.
4. `logs/sessions/<session_id>/timeline.jsonl` trace les événements `agent_start` / `agent_end` avec PID et horodatage pour auditer l'exclusion mutuelle.
5. Le Sondeur vérifie les commandes d’un menu inconnu. En campagne le Résolveur décide de le consulter. Un HUD ou un terminal identifié exclut ce type de sondage. Les essais ponctuels des contrôleurs de création restent disponibles.
6. **Borne anti-boucle** : `solver_agent.motif_repetition` compte les escalades du `Joueur` de même motif dans la session (mots significatifs communs, sans accents). Dès 2, le `Resolveur` est prié de changer de stratégie. À 3, il ne peut plus consulter le même spécialiste : il est orienté vers le `Sondeur` si l'écran est inconnu et que le `Sondeur` n'a pas encore essayé, sinon la session s'arrête en `BLOCKED` vers `Organisateur` (intervention humaine).

## 4. Commandes utiles

- **Arrêt d'urgence clavier (`F12` / `Pause`)** : `driver/kotor2_driver_server.py` (v2.3) surveille globalement `VK_F12` (`0x7B`) et `VK_PAUSE` (`0x13`) via `GetAsyncKeyState` toutes les 50 ms (actif même sous focus DirectInput KotOR 2). Dès l'appui (ou via `POST :8081/stop` / bouton Stop de [app/index.html](app/index.html) / `autoplay.py stop`), il écrit `logs/runtime/stop.request` et renvoie `HTTP 423` sur toute nouvelle injection clavier/souris jusqu'au réarmement (`POST :8081/resume`, automatique au lancement suivant de `autoplay.py run` / `new-game`).
- **Mise en sécurité après arrêt (même serveur, thread `k2-stop-finalize`)** : le résultat est lisible dans `GET :8081/health` → `stop_finalize`. Enchaînement : attendre au plus `4 s` la fin de l'injection en cours (compteur `active_inputs` posé par `do_POST` sur les routes d'entrée) → `release_all_inputs()` (key-up de toutes les touches de `SCANCODES` + boutons souris) → **une seule** tentative de pause (`Space`) si le jeu est en jeu, HUD visible, hors pause moteur. Ces entrées sont émises directement par le pilote, pas par les routes bloquées ; un `/resume` pendant l'attente annule la suite. Effet de bord : la pause remet la fenêtre du jeu au premier plan.
- F12 ou Pause/Attn interrompt le relais avec `STOPPED_BY_USER`. En campagne, une réussite locale revient au Résolveur. Une impasse documentée peut terminer le relais avec `BLOCKED` pour examen humain.
- **Lancement rapide en 1 clic** : `launch_all.bat` (démarre automatiquement le pilote `:8081`, Basalt `:8080` avec budget RAM 33 Go, attend qu'ils soient prêts, puis propose Nouvelle partie + jeu autonome, Continuer, ou Doctor)
- Diagnostic complet : `python -B autoplay.py doctor`
- Validation Basalt : `D:\Basalt\basalt-v0.10.0-ampere.2-windows-x64\bin\basalt.exe doctor --config config\basalt_autoplay.json`
- Démarrer Basalt / pilote bureau : `start_basalt_autoplay.bat` et `start_driver_server.bat`
- Lancer la boucle : `python -B autoplay.py run --continuous --goal "..."` (ou `--backend mock --dry-run`)
- Arrêter proprement une session en cours : `python -B autoplay.py stop`
- Lancer une nouvelle partie + création de personnage : `python -B autoplay.py new-game --archetype sentinel_balanced --name Exile`
- Interroger un nid isolé : `python -B autoplay.py ask-nest Equipement --question "..."`
- Suite de tests : `python -B -m unittest discover -s tests -v`

## 5. Sauvegardes automatiques & Création de personnage

- **Sauvegardes nommées régulières (`nests/Joueur/content/auto_save.py`)** : `AutoSaveManager` persiste le module courant dans `logs/sessions/<session_id>/autosave_state.json`. À chaque changement de lieu réel (`cur_mod != last_module`) ou après un intervalle sûr (`600 s` / `25 pas`), il capture l'état moteur via `F4` puis promeut immédiatement la sauvegarde en un **nouveau slot nommé dédié (`000100+`)** directement dans `cloudsaves\50430446\` (`000100 - AUTO_<module>_<horodatage>`, `SAVEGAMENAME` / `SAVENUMBER` / `TIMESTAMP` mis à jour dans `savenfo.res` via `pykotor`) — **sans jamais écraser aucune sauvegarde existante** (`000002..000008`, `000099` ni les `000100+` précédentes). Le premier module observé et tout chargement de sauvegarde (`mark_save_loaded()` sur `load_first_save`) ne déclenchent **jamais** de sauvegarde.
- **Journaux de session (`logs/sessions/<session_id>/`)** : `timeline.jsonl` (relais), `reports/` (rapports), `shots/` (captures d'escalade), `player_actions.jsonl` (Joueur : `decision` = réponse de Mistral avec durée de l'appel, `action` / `action_done` / `action_error`, `backend_error`, `stop`), `sondeur.jsonl` (Sondeur : `start`, `screen`, `probe`, `learned`, `resolved`, `end`). La création de personnage a sa propre session `chargen_<horodatage>/` : `chargen.jsonl` (evenements `start`, `launch_game`, `step`, `main_menu_shortcut`, `decision`, `action`, `action_error`, `done_refused`, `ingame_ready`, `max_steps_reached`, `stop`, `backend_error`) et `chargen_result.json`. Une erreur du backend (ex. `HTTP 500` de Basalt) est journalisée et réessayée ; 3 échecs consécutifs donnent un résultat propre `status: "BACKEND_ERROR"` au lieu d'une exception.
- **Création de personnage** : `nests/Joueur/content/chargen_controller.py` + `Regles-Jeu::plan_character_creation_build` : génère un build valide à 30 points d20 (`sentinel_balanced`, `guardian_melee`, `consular_force`), lance `new_game`, pilote les écrans en `1024x768` et saisit le nom via `do_type_text` (`POST /type_text`, `SCANCODES` enrichi de `backspace`/`lshift`/`minus`). Le `done` du modèle n'est accepté que si la télémétrie confirme l'entrée en jeu (`fresh` + `ingame` + `leader_valid`) ; sinon le pas continue jusqu'à `MAX_STEPS_REACHED` (code de sortie 1, `launch_all.bat` ne lance alors pas la campagne). Une erreur d'injection est journalisée (`action_error`) et n'interrompt plus la création.

## 6. Invariants et pièges connus

- **Racine des nids Trieste** : ne jamais laisser de `__pycache__` ou de scripts hors `content/` à la racine de `nests/<Nom>/` ; toujours utiliser `python -B`.
- **Sauvegardes KotOR 2** : `cloudsaves\50430446\000000..000008` en lecture seule stricte ; clonage de test uniquement sur `000099 - TEST_AUTO`.
- **Encodage** : `game_state.txt`, `combat_log.txt`, `feedback_log.txt` et `dialog.tlk` FR sont en `cp1252`.
- **Jeu de référence** : `D:\SteamLibrary\steamapps\common\Knights of the Old Republic II\swkotor2.exe` (SHA-256 `8773379564F223F433909E5A763BE19C6AAA3E49EDFDD57ABEFD12E90FE2FE35`, `combat_log_all` + `telemetry_dev` v3 exposant les 26 clés v2 + `party_count`/`party1_*`/`party2_*` + `dlg_active`/`dlg_speaker`/`dlg_text`/`dlg_reply_count`/`dlg_reply_1..9` pour `dialog_p` et `computer_p`).
