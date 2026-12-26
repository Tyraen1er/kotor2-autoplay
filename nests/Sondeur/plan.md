# Plan — Sondeur

1. Verifier sur un vrai ecran que la mesure `screen_change` delimite bien la zone utile malgre l'animation de fond (brume, modele 3D) et ajuster `CHANGE_CELL_PCT` au besoin.
2. Regler la tolerance de reconnaissance des ecrans (`UIKnowledge.threshold`) sur des captures reelles de sous-ecrans (caracteristiques, competences, dons).
3. Apres les premieres explorations live, examiner `logs/runtime/ui_knowledge.json` : corriger les conclusions fausses du modele et decider d'une validation (confirmation par 2 essais avant d'injecter la connaissance).
