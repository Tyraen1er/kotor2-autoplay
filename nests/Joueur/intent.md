# Definition

Agent Mistral principal qui pilote KotOR 2 en autonomie via telemetrie, vision et pilote bureau, et se met en arret des qu'une difficulte ou anomalie est detectee.

## Lasting features

- [x] Piloter la boucle pause-pas, combat et navigation locale via driver/kotor2_driver.py
- [x] Detecter automatiquement les 8 conditions de blocage via StuckDetector (dont chargement hors-partie / creation de personnage)
- [x] Injecter uniquement la directive du Resolveur (<= 12 lignes) sans dump d'inventaire ni 2DA
- [x] Creer des sauvegardes nommees regulieres et non ecrasees (`000100+` dans KotOR 2) a chaque changement de lieu (hors chargement de sauvegarde) et par intervalle sur, via AutoSaveManager
- [x] Piloter la creation de personnage autonome (Nouvelle partie, build, saisie du nom, entree en jeu) via CharacterCreationController
- [ ] Favoriser systematiquement les entrees clavier (Entree, fleches, chiffres, saisie de texte) plutot que de simuler des clics souris
- [ ] Centre de reflexion secondaire, appelable par Mistral, pour qu'il determine lui-meme les obstacles et leur solution : ecran inconnu -> tester une touche (ex. fleche droite) -> comparer la capture avant/apres -> conclure l'effet de la touche -> enregistrer la donnee pour la reutiliser si l'ecran reapparait
- [ ] Valider une session live complete avec escalade propre vers Resolveur

## Working rules

- Mistral doit faire un maximum de travail par lui-meme
- Ne jamais appeler de dump d'inventaire, de 2DA ou de recherche web dans le contexte du Joueur
- Ne jamais appuyer sur Space a l'aveugle sans verifier game_state.txt
- Toujours mettre le jeu en pause sure avant de retourner ESCALATE
- Utiliser quicksave (macro F4) avant les transitions ou combats majeurs
- Respecter strictement la limite de 12 lignes pour la directive injectee depuis Resolveur

## One-off tasks

- Mettre en place les tests unitaires dry-run du StuckDetector et de player_agent
