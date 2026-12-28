# Kotor2-autoplay

Orchestrateur séquentiel multi-nids pour jouer automatiquement à **Star Wars: Knights of the Old Republic II — The Sith Lords** avec un seul modèle local **Mistral-5-Nano-Preview-MXFP4** servi par **Basalt v0.10.0**.

## Architecture séquentielle (1 agent actif à la fois)

Pour préserver la RAM et la VRAM, un seul agent Mistral s'exécute à la fois, protégé par un verrou atomique (`logs/runtime/active_mistral_agent.lock`). Par défaut (`isolate_processes=True`), chaque tour de relais s'exécute dans son propre sous-processus Python (`python -B -m core.run_nest_agent`) qui se termine complètement avant le suivant, libérant 100 % de sa mémoire.

Les échanges entre nids passent exclusivement par des rapports Markdown + JSON (`logs/sessions/<session_id>/reports/XXXX_<from>_to_<to>.md`), reflétés dans `logs/runtime/latest_report.md` et `logs/runtime/relay_status.json`.

## Les 9 nids du relais Mistral (`ALL_NESTS`)

| Nid | Rôle |
| --- | --- |
| `Organisateur` | Supervision globale, architecture et pilotage de session |
| `Joueur` | Boucle temps réel (vision + actions driver KotOR 2), escalade au `Resolveur` en cas de blocage |
| `Resolveur` | Diagnostique les blocages, consulte les spécialistes et renvoie une directive bornée au `Joueur` |
| `Sondeur` | Centre de réflexion : devant un écran ou un menu inconnu, teste les touches au clavier, mesure leur effet et mémorise ses conclusions |
| `Enigmes` | Spécialiste puzzles et terminaux (ex. codes, séquences, énigmes de Peragus/Nar Shaddaa) |
| `Regles-Jeu` | Spécialiste règles D20 KotOR 2 (jets, dons, pouvoirs de Force, combat) |
| `Equipement` | Spécialiste inventaire, établis, améliorations et équipement de l'équipe |
| `Navigation` | Spécialiste modules, cartes, transitions de zones et déblocage de déplacements |
| `Dialogues-Quetes` | Spécialiste journaux de quêtes, dialogues, alignement et influence |

## Les 2 nids Trieste de support et d'ingénierie (`SUPPORT_NESTS`)

Ces deux nids ne sont pas invoqués dans la boucle de relais Mistral pendant le jeu ; ils structurent la maintenance et l'observabilité du projet sur le canevas Trieste :

| Nid | Rôle |
| --- | --- |
| `Pilote-Moteur` | Pilote bas niveau Windows/DirectInput (`driver/`), serveur `:8081`, calibration UI `1024x768`, walkmesh PyKotor et `telemetry_dev` v3 |
| `Observabilite-Logs` | Audit/rotation des journaux de sessions (`log_maintenance.py`), intégrité des mémoires Mistral et tableau de bord web Trieste (`nests/Observabilite-Logs/app/index.html`) |

## Prérequis, Chemins Configurables & Services

- Chemins surchargeables par variables d'environnement (`core/paths.py`) : `KOTOR2_DIR`, `KOTOR2_EXE`, `KOTOR2_CLOUDSAVES_DIR`, `BASALT_DIR`, `BASALT_EXE`, `BASALT_MODEL_PATH`, `BASALT_CONFIG_PATH`, `BASALT_URL`, `KOTOR2_DRIVER_URL`, `D20_REFERENCE_REPO`, `D20_VENV_SITE_PACKAGES`, `KOTOR2_AREA_MAP_PATH`, `KOTOR2_LOGS_DIR`.
- Lancer Basalt : `start_basalt_autoplay.bat` (utilise `config/basalt_autoplay.json` sur `http://127.0.0.1:8080`).
- Lancer le driver KotOR 2 : `start_driver_server.bat` (écoute sur `http://127.0.0.1:8081`).

## Arrêt propre d'urgence : `F12` ou `Pause/Attn`

À tout moment (le jeu KotOR 2 peut avoir le focus), un appui sur **F12** ou **Pause/Attn** est intercepté par le pilote `:8081` :

1. Le pilote bloque les commandes de jeu et renvoie `HTTP 423` pour les entrées interrompues.
2. Il relâche les touches. Si la télémétrie confirme un HUD contrôlable et un jeu en cours, il tente une seule mise en pause. Le résultat figure dans `stop_finalize` sur `/health`.
3. Le relais rend `STOPPED_BY_USER`. Basalt et le jeu restent ouverts.

Le bouton Stop du tableau de bord et `python -B autoplay.py stop` demandent aussi l’arrêt. Le signal persiste jusqu’au réarmement d’une nouvelle session réelle. Une simulation ne le retire jamais.

Le lancement de `run` et `new-game` vérifie le bureau interactif et la surveillance F12/Pause. Un seul lancement réel peut détenir `active_campaign.lock`, même entre deux tours du relais. Une reprise refusée par le pilote interrompt le lancement. L’option explicite `--allow-local-driver` autorise le fonctionnement sans cette surveillance. Redémarrer le pilote après une mise à jour de ses modules.

## Tests isolés

Depuis la racine du dépôt, dans un nouveau processus Python, exécuter `python -B -m unittest discover -s tests -v`. Les tests placent les journaux, les verrous, le signal d’arrêt et la carte temporaire dans un espace privé transmis aux sous-processus. Les simulations d’écriture utilisent des sauvegardes fictives. Certains tests de lecture nécessitent l’installation locale du jeu et PyKotor.

## Commandes `autoplay.py`

```powershell
# Vérifier l'environnement, KotOR 2, Basalt et les 9 nids
python -B autoplay.py doctor

# Démarrer / arrêter Basalt depuis la CLI
python -B autoplay.py start-basalt
python -B autoplay.py stop-basalt

# Lancer la boucle séquentielle (ex. en mode dry-run ou mock)
python -B autoplay.py run --backend http --dry-run --max-hops 6 --max-steps 4
python -B autoplay.py run --backend mock --mock-script path\to\script.json --dry-run

# Interroger directement un nid spécialiste
python -B autoplay.py ask-nest Enigmes --question "Comment resoudre le terminal de Peragus ?" --backend http
```
