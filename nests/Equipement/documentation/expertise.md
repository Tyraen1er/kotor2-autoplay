# Inventaire, équipement et établis

Lis `inspect_save_equipment_and_inventory` et identifie la sauvegarde, le personnage, les emplacements et les objets effectivement présents. Une sauvegarde antérieure au dernier butin peut être en retard. Sépare les objets portés de la réserve partagée. Pour une optimisation avec `recommend_loadout`, compare l'objet actuel au candidat disponible, ses prérequis et le bénéfice attendu. Un plan `build_equip_macro_plan` reste une proposition. N'affirme aucune modification sans contrôle ultérieur.

Transmets les règles de cumul à Regles-Jeu, la localisation d'un contenant à Navigation et le coût d'un choix de console à Enigmes.
