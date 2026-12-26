# Documentation — Navigation

## Role

Le nid `Navigation` est un specialiste Mistral a contexte isole charge de :
- reconstruire une carte sectorisee de n'importe quel module KotOR 2 via [driver/sector_map.py](../../driver/sector_map.py) en fusionnant automatiquement l'etat dynamique de la derniere sauvegarde active (`SAVEGAME.sav` -> `<module>.sav`, filtrant les ennemis deja tues `CurrentHitPoints <= 0` et l'etat des portes) ;
- calculer un itineraire multi-waypoints entre deux positions ou vers un POI/secteur/porte ;
- diagnostiquer les situations de blocage spatial (stagnation, oscillation, obstruction confirmee par les coordonnees `party1`/`party2` de `telemetry_dev` v3).

## Outils (`content/tools.py`)

Execution CLI (sans bytecode) :

```powershell
python -B nests/Navigation/content/tools.py --list
python -B nests/Navigation/content/tools.py --call rebuild_live_module_map --args '{"module_name": "005EBO"}'
python -B nests/Navigation/content/tools.py --call plan_route --args '{"target": "door"}'
python -B nests/Navigation/content/tools.py --call diagnose_movement_block --args '{"positions_xy": [[0,0],[0.1,0.1]], "solo_mode": false}'
```

Pour les appels `pykotor` hors environnement global, utiliser l'interpreteur `.venv\Scripts\python.exe` de `D20_Overhaul_KotOR_2`.

## Sorties

- Carte temporaire : `%TEMP%\kotor2_area_map.json`
- Prompt systeme invariant : `documentation/prompt_mistral.md`
