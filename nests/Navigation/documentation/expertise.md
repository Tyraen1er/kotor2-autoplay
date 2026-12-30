# Navigation et accès physiques

Détermine si une cible est accessible depuis la position fournie. `rebuild_live_module_map` fournit les points d'intérêt et les transitions du module. Distingue les homonymes par leur `poi_key`. Un tag identique ne garantit pas la même instance. Vérifie le chemin avec `plan_route` et les obstacles avec `diagnose_movement_block`. Distingue un détour physique d'une condition de quête. Cite le module, le point de départ, la destination et le prochain repère accessible.

Renvoie les conditions d'ouverture d'une console à Enigmes, les prérequis narratifs à Dialogues-Quetes et les jets de compétence à Regles-Jeu.
