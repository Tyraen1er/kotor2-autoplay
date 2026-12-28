# Plan — Sondeur

1. Terminé le 28/12/2026. La suite couvre l’attribution des touches à l’écran de départ, les captures manquantes et l’interdiction d’Entrée sur les menus sensibles.
2. Verifier sur un vrai ecran que la mesure `screen_change` delimite bien la zone utile malgre l'animation de fond (brume, modele 3D) et ajuster `CHANGE_CELL_PCT` au besoin.
3. Regler la tolerance de reconnaissance des ecrans (`UIKnowledge.threshold`) sur des captures reelles de sous-ecrans (caracteristiques, competences, dons).
4. Apres les premieres explorations live, examiner `logs/runtime/ui_knowledge.json` : corriger les conclusions fausses du modele et decider d'une validation (confirmation par 2 essais avant d'injecter la connaissance).
5. Re-sonder `screen_006` (menu des sauvegardes) : marque `stale` le 28/12/2026 apres retrait des touches heritees de `screen_005` ; sa re-exploration devra se faire sans `enter` (ecran sensible).
