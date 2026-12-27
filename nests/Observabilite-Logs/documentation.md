# Documentation — Observabilite-Logs

Ce nid d'ingenierie Trieste centralise l'observabilite, le diagnostic post-run, la rotation des dossiers `logs/sessions/` et le controle de sante des memoires auto-apprises par les agents Mistral (`logs/runtime/`). Il n'est **pas** un agent Mistral runtime (`ALL_NESTS`).

## Structure des journaux et memoires du projet

- `logs/sessions/<YYYYMMDD_HHMMSS_ffffff>/` : session de campagne orchestrateur (`timeline.jsonl`, `player_actions.jsonl`, `autosave_state.json`, `exploration_tracker.json`, `reports/*.md`, `shots/*.png`).
- `logs/sessions/chargen_<YYYYMMDD_HHMMSS>/` : session de creation de personnage (`chargen.jsonl`, `chargen_result.json`).
- `logs/sessions/chargen_<YYYYMMDD_HHMMSS>_step<N>/` (ou `levelup_*`) : sous-session d'exploration clavier du `Sondeur` (`sondeur.jsonl`).
- `logs/runtime/ui_knowledge.json` : memoire persistante d'interface ecrite par le `Sondeur` (`core/ui_knowledge.py`, signature `32x24` sur crop central hors bordure, `MATCH_THRESHOLD = 4.5`, hysteresis de bascule `>= 11.0`).
- `logs/runtime/tactics_memory.json` : memoire tactique et lecons de combat (`core/tactics_memory.py`, cycle `pending -> verified/failed`).
- `logs/runtime/relay_status.json` & `latest_report.md` : etat courant du verrou Basalt et dernier rapport de relais.

## Outils fournis par ce nid

1. **Tableau de bord Trieste** : `nests/Observabilite-Logs/app/index.html` (bouton d'application sur le canevas Trieste, lecture directe via `/.trieste/project/...` et nettoyage en un clic via `app/actions/prune_logs.mjs`).
2. **CLI de maintenance** :
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py status` : inventaire des sessions, bilan du dernier run live et diagnostic de pollution eventuelle des memoires JSON.
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py prune --keep-live 12` : supprime les sessions de test unitaire (`test_*`, `chargen_*` mock a `0.0s`) et les tres vieilles sessions au-dela du quota conserve.
