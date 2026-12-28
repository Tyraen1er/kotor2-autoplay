# Handoff — Dialogues-Quetes

## Correctifs livres (rapport externe P0 #2)

1. **Interruption immediate sur arret utilisateur (`content/dialogue_controller.py`)** :
   - Ajout de `_is_stop_requested()` (sur `STOP_REQUEST_PATH` de `core.paths`, compatible isolation monkeypatch) et `_interruptible_sleep(..., step=0.05)`.
   - Verification au debut de chaque tour, **immediatement apres `_call_backend(...)`** (zero touche ni clic envoye a l'adaptateur ou au pilote local si l'arret est demande pendant l'appel Mistral Vision), avant chaque injection clavier/clic dans `_execute_action(...)`, et pendant toute attente `wait` / pause inter-action.
   - Interception des retours `stopped == True` / `status_code == 423` et des exceptions `StoppedByUser` / `HTTP 423` / `STOPPED_BY_USER` / `emergency_stop` (y compris suppression du repli `do_click` sur erreur d'arret dans `advance`), avec propagation immediate de `{"ok": False, "stopped": True, "status": "STOPPED_BY_USER", ...}` sans jamais boucler jusqu'a `MAX_TURNS_REACHED`.
2. **Validation stricte des bornes de `choice`** :
   - Extraction de `known_count` via `_extract_known_replies(gs)` (`dlg_replies`, `replies`, `dlg_reply_count`, `reply_count`).
   - Verification `1 <= choice <= min(known_count, 9)` si `known_count > 0`, et `1 <= choice <= 9` sinon (supportant `action="reply"` comme `action="choose"` ou `choice` seul).
   - Refus strict hors borne (`choice_out_of_bounds`, horodatage ISO-8601 avec fuseau) sans aucune touche invalide ni `space` emise, avec trace explicite dans `HISTORIQUE RECENT` pour le tour suivant.
