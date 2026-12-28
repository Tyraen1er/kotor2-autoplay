# Documentation — Observabilite-Logs

Ce nid d'ingenierie Trieste centralise l'observabilite, le diagnostic post-run, la rotation des dossiers `logs/sessions/` et le controle de sante des memoires auto-apprises par les agents Mistral (`logs/runtime/`). Il n'est **pas** un agent Mistral runtime (`ALL_NESTS`).

## Structure des journaux et memoires du projet

- `logs/sessions/<YYYYMMDD_HHMMSS_ffffff>/` : session de campagne orchestrateur (`timeline.jsonl`, `player_actions.jsonl`, `autosave_state.json`, `exploration_tracker.json`, `reports/*.md`, `shots/*.png`).
- `logs/sessions/chargen_<YYYYMMDD_HHMMSS>/` : session de creation de personnage (`chargen.jsonl`, `chargen_result.json`).
- `logs/sessions/chargen_<YYYYMMDD_HHMMSS>_step<N>/` (ou `levelup_*`) : sous-session d'exploration clavier du `Sondeur` (`sondeur.jsonl`).
- `logs/runtime/ui_knowledge.json` : memoire persistante d'interface ecrite par le `Sondeur` (`core/ui_knowledge.py`, signature `32x24` sur crop central hors bordure, `MATCH_THRESHOLD = 4.5`, hysteresis de bascule `>= 11.0`).
- `logs/runtime/tactics_memory.json` : memoire tactique et lecons de combat (`core/tactics_memory.py`, cycle `pending -> verified/failed`).
- `logs/runtime/relay_status.json` & `latest_report.md` : etat courant du verrou Basalt et dernier rapport de relais.

## Baseline materielle normale (GPU 10 Go / Basalt)

- Avec Basalt (`prompt-cache: 8`, `vram-reserve-mib: 1024`), un appel Vision de **120-135 s** au premier pas apres un relais inter-nids correspond au recalcul normal du prefill apres eviction du cache par les autres agents.
- Une occupation VRAM autour de **8.9-9.2 / 10.2 Go** est le regime nominal attendu : ne pas la classer comme anomalie.

## Outils fournis par ce nid

1. **Tableau de bord Trieste** : `nests/Observabilite-Logs/app/index.html` (bouton d'application sur le canevas Trieste, lecture directe via `/.trieste/project/...` et nettoyage en un clic via `app/actions/prune_logs.mjs`).
2. **CLI de maintenance** :
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py status` : inventaire des sessions, bilan du dernier run live et diagnostic de sante des memoires JSON (signatures `32x24` = 768 valeurs, statuts `outcome` avec categorie `unknown`, `combat_lessons` en dict, events `test_*` dans `relay_status.json`).
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py clean-tests [--dry-run]` : ne supprime que les artefacts de tests unitaires identifies avec certitude (`test_*`, `dry_run: true`, `backend_mode == "mock"`, ou `live: false` a `backend_s < 0.05`) ; preserve par defaut tout dossier actif (< 120 s), vide/en cours d'initialisation, tronque ou inconnu.
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py prune --keep-live 12 [--dry-run]` : rotation des sessions live uniquement (plancher strict `>= 10` dans Python, rattachement des sous-sessions `_step*` a leur parent par prefixe/date, preservation de tout dossier protege).
   - `python -B nests/Observabilite-Logs/content/log_maintenance.py clean-runtime [--dry-run]` : purge uniquement les evenements `test_*` de `logs/runtime/relay_status.json`.
