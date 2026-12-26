# Definition

Specialiste Mistral a contexte isole dedie a la cartographie dynamique multi-modules (.rim/.sav), au pathfinding A* et au deblocage spatial.

## Lasting features

- [x] Reconstruire la carte sectorisee d'un module KotOR 2 directement depuis `Modules/{module}.rim` et `{module}_s.rim` en lecture seule via `content/tools.py`.
- [x] Planifier un itineraire multi-waypoints entre la position courante et une cible (secteur, tag, POI ou coordonnees) en signalant les portes traversees et verrouillees.
- [x] Diagnostiquer les blocages de deplacement (`SPATIAL_STAGNATION`, `OSCILLATION`, `LIKELY_COMPANION_BLOCK`, `FREE_MOVEMENT`) depuis un historique XY.
- [ ] Valider le cycle d'escalade complet `Joueur -> Resolveur -> Navigation -> Resolveur -> Joueur` en partie reelle sur KotOR 2.

## Working rules

- Ne jamais modifier `D:\SteamLibrary\steamapps\common\Knights of the Old Republic II` ni les sauvegardes de reference `000000..000008`.
- Toujours utiliser `sys.dont_write_bytecode = True` et l'encodage `cp1252` (`errors="replace"`) lors des lectures brutes de ressources.
- Garder les reponses destinees au `Resolveur` concises, factuelles et structurees en JSON conforme a `documentation/prompt_mistral.md`.
- Ne jamais laisser de fichier parasite ni de `__pycache__` a la racine du nid.

## One-off tasks

