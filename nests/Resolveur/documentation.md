# Documentation — Resolveur

## Rôle
`Resolveur` est le superviseur réveillé à chaque arrêt (`ESCALATE`) du `Joueur`. Il analyse la situation en HD (`1024x768`), consulte si besoin un ou plusieurs des 5 nids spécialisés, puis rend la main au `Joueur` avec une directive tactique courte (`<= 12` lignes).

## Contenu du nid
- `documentation/prompt_mistral.md` : protocole de triage, catalogue des 5 nids spécialisés et schémas JSON stricts (`consult_nest`, `resume_player`, `escalate_human`).
- `content/solver_agent.py` : fonction `run_solver_turn(...) -> HandoffReport` (exploite le texte pur `telemetry_dev` v3 sans prefill Vision sur les dialogues/terminaux `dlg_active=1`, et mémorise/réinjecte les solutions validées via [core/tactics_memory.py](../../core/tactics_memory.py)).
