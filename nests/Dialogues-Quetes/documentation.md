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

`DialogueController(backend, max_turns=15, dry_run=False, driver_adapter=None, save_name="latest", module_hint="", escalate_terminals=False, log_path=None)` :
- charge les quetes actives de la derniere sauvegarde (avec priorite au module courant `module_hint`) via `content/tools.py::inspect_active_quests` et le cache disque `core/kotor_io.py` ;
- observe `game_state`, `ui_mode` et la capture HD `1024x768` (en mode live : court-circuit 0-LLM `telemetry_dev` v3 si texte/options disponibles, sinon `driver.kotor2_driver.capture_crop_hd("full_1024")`, decoupe en memoire `dialogue_npc` et `dialogue_replies` et assemblage JPEG Q88) ;
- est appele automatiquement en live par `Joueur` lors de l'entree en `DIALOGUE_OR_CUTSCENE` (escalade immediate `TERMINAL_OR_PUZZLE_DETECTED` sur `computer_p` si `escalate_terminals=True`, ou vers `Resolveur` si le dialogue persiste apres `max_turns`) ;
- s'arrete des que `ui_mode != "DIALOGUE_OR_CUTSCENE"` avec `status="DIALOGUE_ENDED"` (`turns`, `choices_made`, `ended_ui_mode`) ;
- interroge `backend.chat_json(..., agent_name="Dialogues-Quetes")` attendant `{"thought": "...", "action": "reply"|"advance"|"wait"|"done", "choice": 1..N}` (accepte aussi l'alias `action="choose"`) ;
- **validation stricte des bornes (`choice`)** : extrait `known_count` depuis `dlg_replies` / `replies` / `dlg_reply_count` / `reply_count` ; exige `1 <= choice <= min(known_count, 9)` lorsque `known_count > 0`, ou `1 <= choice <= 9` en mode degrade Vision pure (`known_count == 0`). Tout choix hors borne est refuse (`choice_out_of_bounds`, zero touche emise vers le pilote/adaptateur, erreur explicite injectee dans `HISTORIQUE RECENT` pour reobservation au tour suivant) ;
- **interruption immediate sur arret utilisateur (P0 #2)** : verifie `_is_stop_requested()` (`STOP_REQUEST_PATH`) au debut de chaque tour, **immediatement apres `_call_backend(...)`** (aucune touche `1..9`, `space` ni clic n'est envoyee si F12/Pause est survenu pendant la reflexion Vision, y compris en mode pilote local sans serveur HTTP `:8081`), juste avant chaque injection clavier/souris dans `_execute_action(...)`, et decoupe toutes les attentes (`wait`, pauses post-action) en tranches interruptibles de `0.05 s`. Intercepte egalement les retours `{"stopped": True}` / `status_code == 423` et exceptions `StoppedByUser` / `HTTP 423` / `STOPPED_BY_USER` / `emergency_stop` pour propager immediatement `{"ok": False, "stopped": True, "status": "STOPPED_BY_USER", ...}` jusqu'au relais sans jamais continuer jusqu'a `MAX_TURNS_REACHED` ;
- suit les choix deja selectionnes par replique moteur (`dlg_speaker` + `dlg_text`) et annote `[déjà essayé]` sur les options repetees ;
- horodate ses evenements internes / JSONL (`log_path`) en ISO-8601 avec fuseau local (`datetime.now().astimezone().isoformat(timespec="seconds")`).
