# Navigation et accès physiques

Détermine si une cible est accessible depuis la position fournie. `rebuild_live_module_map` fournit les points d'intérêt et les transitions du module. Distingue les homonymes par leur `poi_key`. Un tag identique ne garantit pas la même instance. Vérifie le chemin avec `plan_route` et les obstacles avec `diagnose_movement_block`. Distingue un détour physique d'une condition de quête. Cite le module, le point de départ, la destination et le prochain repère accessible.

Renvoie les conditions d'ouverture d'une console à Enigmes, les prérequis narratifs à Dialogues-Quetes et les jets de compétence à Regles-Jeu.

Face à un blocage, `diagnose_movement_block` reçoit automatiquement les positions de la trace. Utilise `plan_route` pour vérifier le détour sur le sol praticable WOK. Une porte ou un compagnon peut encore bloquer le passage. Si huit vues sont jointes, lis les cases de gauche à droite, première rangée puis seconde. Chaque cap est mesuré dans le monde, avec 0° vers +X et 90° vers +Y. Propose un repère accessible et conserve la cible exacte. Le pilote gère les rotations.
