# Plan — Equipement

## Objectifs
- Lire fidelement l'etat d'equipement et d'inventaire depuis `SAVEGAME.sav` via `pykotor` (`content/tools.py`).
- Proposer un classement deterministe des meilleurs objets pour le style (`melee`/`ranged`/`force`) et le type de degats entrant (`energy`/`physical`/`ion`/`sonic`).
- Fournir les coordonnees `1024x768` de l'ecran d'equipement (`U`) pour les macros.

## Etapes
1. Charger la sauvegarde demandee avec `inspect_save_equipment_and_inventory`.
2. Calculer le loadout recommande avec `recommend_loadout`.
3. Produire le plan de clics `1024x768` avec `build_equip_macro_plan` si un changement est decide.
