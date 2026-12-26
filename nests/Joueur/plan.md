# Plan — Joueur

1. Maintenir le prompt compact `documentation/prompt_mistral.md` et le manuel `documentation/manuel_jeu_llm.md`.
2. Utiliser `content/stuck_detector.py` pour surveiller la télémétrie, les logs et les diffs visuels à chaque pas.
3. Exécuter la boucle `run_player_turn` (`content/player_agent.py`) en mode live ou dry-run.
4. En cas de déclenchement `StuckDetector` ou d'action `escalate`/`blocked`, mettre en pause, capturer en `1024x768` et produire un `HandoffReport` vers `Resolveur`.
5. Valider en session live la règle « clavier d'abord » et l'appel au `Sondeur` (`escalate` avec `suggested_nest: Sondeur`, puis reprise avec la directive de connaissance) sur un menu réel.
