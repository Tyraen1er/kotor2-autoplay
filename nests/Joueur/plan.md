# Plan — Joueur

1. Valider en session live complète une transition de zone avec promotion `AutoSaveManager` confirmée (`SAVEGAME.sav` neuf, double lecture stable, `LASTMODULE` vérifié) et rechargement de contrôle.
2. Vérifier en session live sur Péragus (`101per`) le ciblage par `poi_key` des portes homonymes `peragusdoor1`, la coupure immédiate de lot après échec `navigate` et l'abandon `stale_decision_discarded` lors d'une ouverture de dialogue pendant l'inférence Vision.
3. Valider en session live une escalade complète `Joueur -> Resolveur` (et `Joueur -> Sondeur` sur menu non élucidé) avec retour de directive courte (`<= 12` lignes) et validation empirique dans `TacticsMemory`.
