# Documentation — Equipement

## Fichiers
- [prompt_mistral.md](documentation/prompt_mistral.md) : system prompt invariant pour le specialiste Mistral.
- [tools.py](content/tools.py) : outils Python exposes via `TOOLS_REGISTRY` (`inspect_save_equipment_and_inventory`, `recommend_loadout`, `build_equip_macro_plan`), alignes sur [core/kotor_io.py](../../core/kotor_io.py) (`EQUIP_SLOTS_1024` a droite `x=640..790`, sauvegarde `"latest"` priorisant le module actif `module_hint`, cache disque `baseitems.2da` + `dialog.tlk`).
