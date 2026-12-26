# Documentation — Dialogues-Quetes

## Role

Le nid `Dialogues-Quetes` est un specialiste Mistral a contexte isole charge de :
- lire le journal de quetes actif (`PARTYTABLE.res` + `global.jrl` + `dialog.tlk` FR) ;
- rechercher des repliques/choix dans les fichiers `.dlg` d'un module ;
- demander une capture HD de la zone dialogue (`dialogue_npc` / `dialogue_replies`) si le driver local est actif.

## Outils (`content/tools.py`)

Execution CLI (sans bytecode) :

```powershell
python -B nests/Dialogues-Quetes/content/tools.py --list
python -B nests/Dialogues-Quetes/content/tools.py --call inspect_active_quests --args '{"save_name": "avant-combat"}'
python -B nests/Dialogues-Quetes/content/tools.py --call search_module_dialogues --args '{"module_name": "103per", "query": "", "max_results": 10}'
python -B nests/Dialogues-Quetes/content/tools.py --call capture_dialogue_hd --args '{}'
```

Pour les appels `pykotor` hors environnement global, utiliser `.venv\Scripts\python.exe` de `D20_Overhaul_KotOR_2`.

## Controleur autonome (`content/dialogue_controller.py`)

`DialogueController(backend, max_turns=15, dry_run=False, driver_adapter=None, save_name="latest", module_hint="")` :
- charge les quetes actives de la derniere sauvegarde (avec priorite au module courant `module_hint`) via `content/tools.py::inspect_active_quests` et le cache disque `core/kotor_io.py` ;
- observe `game_state`, `ui_mode` et la capture HD `1024x768` (en mode live : appelle `driver.kotor2_driver.capture_crop_hd("full_1024")`, decoupe en memoire `dialogue_npc` et `dialogue_replies` et les assemble en JPEG Q88) ;
- est appele automatiquement en live par `Joueur` lors de l'entree en `DIALOGUE_OR_CUTSCENE` (et s'escalade vers `Resolveur` uniquement si le dialogue/terminal persiste apres `max_turns`) ;
- s'arrete des que `ui_mode != "DIALOGUE_OR_CUTSCENE"` avec un resume JSON (`status="DIALOGUE_ENDED"`, `turns`, `choices_made`, `ended_ui_mode`) ;
- interroge `backend.chat_json(..., agent_name="Dialogues-Quetes")` attendant `{"thought": "...", "action": "reply"|"advance"|"wait"|"done", "choice": 1..9}` ;
- suit les choix déjà sélectionnés par réplique moteur (`dlg_speaker` + `dlg_text`) et annote `[déjà essayé]` sur les options répétées pour éviter les boucles sur les menus PNJ/terminaux à embranchements ;
- execute `reply` (touche `1`..`9`), `advance` (touche `space` ou clic `(512, 384)`), `wait` (pause 1.0 s) ou `done`.
