# Definition

Specialiste Mistral a contexte isole dedie aux regles d20 Odyssey et D20 Overhaul, journaux de combat, pouvoirs, competences et montee de niveau.

## Lasting features

- [x] Detecter le ruleset actif (`D20_Overhaul` / `TSLRCM` / `Vanilla`) depuis `Override/`.
- [x] Interroger les tables `.2da` du jeu (`Override` prioritaire sur BIF) avec resolution FR via `dialog.tlk`.
- [x] Analyser les journaux `combat_log.txt` et `feedback_log.txt` (`cp1252`).
- [x] Simuler exactement un echange d20 (probabilite de touche, menace, critique, miss, DPR).
- [x] Planifier un build complet de creation de personnage KotOR 2 a 30 points d'attributs exacts (`plan_character_creation_build`).
- [x] Planifier les choix de montee de niveau (`plan_levelup_choices`) : attribut prioritaire si niveau multiple de 4, competences, dons et pouvoirs.

## Working rules

- Rester en lecture seule stricte sur l'installation KotOR 2, `D20_Overhaul_KotOR_2` et les sauvegardes.
- Toujours decoder `dialog.tlk`, `combat_log.txt` et `feedback_log.txt` en `cp1252` (`errors="replace"`).
- Verifier les regles dans les tables `.2da` avant toute affirmation sur un don, pouvoir ou objet.
- Tenir compte des particularites Odyssey (plafond `+10` CA dons/effets, heartbeat `6,8 s`, double-comptage `GetTotalDamageDealt()`).

## One-off tasks

- Valider `detect_active_ruleset`, `query_game_2da("feat", search="ataru")`, `analyze_combat_and_feedback_logs`, `simulate_d20_exchange` et `plan_levelup_choices` avec `python -B`.
