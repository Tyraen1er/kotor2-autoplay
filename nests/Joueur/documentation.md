# Documentation — Joueur

## Rôle
`Joueur` est l'exécutant temps réel de `Kotor2-autoplay`. Il pilote KotOR 2 via `driver/kotor2_driver.py` (télémétrie `game_state.txt`, journaux `cp1252`, vision Basalt) et escalade immédiatement vers `Resolveur` dès qu'un blocage est détecté.

## Contenu du nid
- `documentation/manuel_jeu_llm.md` : manuel de référence des commandes, macros (`quicksave`, `toggle_solo`, `equip_slot`, `calibrate_map`), dialogues et escalade.
- `documentation/prompt_mistral.md` : `SYSTEM_PROMPT` invariant et compact imposant le JSON strict.
- `content/stuck_detector.py` : classe `StuckDetector` implémentant les 7 déclencheurs d'arrêt (avec paramètre `grace_active` pendant l'application initiale d'une directive `Resolveur`).
- `content/player_agent.py` : fonction `run_player_turn(...) -> HandoffReport` (boucle temps réel JPEG 768px / texte rapide en combat, décompte `directive_ttl_steps`, feedback automatique `TacticsMemory.mark_outcome` et `UIKnowledge.record_failure`, plafond `Sondeur` persistant par session, délégation live aux contrôleurs de dialogue et de level-up, captures d'escalade dans `logs/sessions/<session_id>/shots/` et `logs/runtime/latest_shot.png`).
- `content/auto_save.py` : sauvegardes nommées `000100+` sans écrasement (avec option `max_periodic_saves` pour purger uniquement les anciennes sauvegardes périodiques au-delà d'un seuil).
- `content/chargen_controller.py`, `content/levelup_controller.py`, `content/combat_tactics.py`, `content/npc_tracker.py`, `content/exploration_tracker.py` : contrôleurs dédiés création de personnage, montée de niveau (`UIKnowledge`, `Sondeur`, `repeat` sur `press`, `POST /scroll`, arrêt `F12`/`Pause`), combat tactique multi-compagnons (`party1`/`party2`, détection `PARTY_WIPED`, mémoire `combat_lessons` par ennemi `[RD/RÉS]`), suivi PNJ et mémoire d'exploration par module (secteurs visités, contenants fouillés, verrous connus).
