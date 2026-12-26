## Open decisions

### NAV-1 — Calibration fine par capture carte (M)

L'itineraire par graphe de waypoints `.git` et portes fonctionne sans capture supplementaire. Faut-il declencher automatiquement une capture de l'ecran Carte (`M`) lorsqu'un module ne contient pas assez de waypoints pour guider un A* fin ?

Option A : rester uniquement sur `.are`/`.git` tant qu'aucun blocage repete n'est signale (recommande, zero interruption d'ecran).
Option B : ouvrir systematiquement la carte (`M`) a chaque changement de module.

## Projects on hold

### Extraction directe du walkmesh BWM/WOK

Importer les triangles praticables `.wok` depuis les ressources du jeu pour remplacer la grille fine image et eviter toute collision residuelle contre les murs fins.
