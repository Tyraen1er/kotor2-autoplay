# Documentation — Resolveur

## Rôle
En campagne, le Résolveur gère la mission et la pile par session. Il arbitre les résultats du Joueur et peut consulter cinq experts métier ou le Sondeur. Voir [planification](documentation/planification.md) et [protocole de campagne](../../README.md#campagne-continue-et-répartition-des-décisions). Un renvoi OUT_OF_SCOPE revient toujours ici, dans le budget du même incident. Hors campagne, le Résolveur assure le triage ponctuel des blocages.

## Contenu du nid
- `documentation/prompt_mistral.md` : protocole de triage, catalogue des 5 nids spécialisés et schémas JSON stricts (`consult_nest`, `resume_player`, `escalate_human`).
- `content/solver_agent.py` : fonction `run_solver_turn(...) -> HandoffReport` (exploite le texte pur `telemetry_dev` v3 sans prefill Vision sur les dialogues/terminaux `dlg_active=1`, refuse de consulter `Sondeur` en `HUD_INGAME` ou deux fois sur le même incident, et mémorise/réinjecte les solutions validées via [core/tactics_memory.py](../../core/tactics_memory.py)).
