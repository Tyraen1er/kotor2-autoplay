# Plan — Regles-Jeu

## Objectifs
- Documenter les regles Odyssey d20 et les particularites D20 Overhaul (`documentation/regles_odyssey_d20.md`).
- Fournir des outils de verification `.2da`, d'analyse des logs de combat/feedback et de calcul exact d20 (`content/tools.py`).

## Etapes
1. Appeler `detect_active_ruleset` pour savoir si `D20_Overhaul` / `TSLRCM` / `Vanilla` est actif.
2. Consulter `query_game_2da` pour confirmer les valeurs exactes d'un don, pouvoir, arme ou objet.
3. Analyser les journaux recents avec `analyze_combat_and_feedback_logs`.
4. Quantifier un choix tactique ou un duel avec `simulate_d20_exchange`.
