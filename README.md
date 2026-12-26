# Kotor2-autoplay

Orchestrateur séquentiel multi-nids pour jouer automatiquement à **Star Wars: Knights of the Old Republic II — The Sith Lords** avec un seul modèle local **Mistral-5-Nano-Preview-MXFP4** servi par **Basalt v0.10.0**.

## Architecture séquentielle (1 agent actif à la fois)

Pour préserver la RAM et la VRAM, un seul agent Mistral s'exécute à la fois, protégé par un verrou atomique (`logs/runtime/active_mistral_agent.lock`). Par défaut (`isolate_processes=True`), chaque tour de relais s'exécute dans son propre sous-processus Python (`python -B -m core.run_nest_agent`) qui se termine complètement avant le suivant, libérant 100 % de sa mémoire.

Les échanges entre nids passent exclusivement par des rapports Markdown + JSON (`logs/sessions/<session_id>/reports/XXXX_<from>_to_<to>.md`), reflétés dans `logs/runtime/latest_report.md` et `logs/runtime/relay_status.json`.

## Les 9 nids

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

## Prérequis & Services

- Lancer Basalt : `start_basalt_autoplay.bat` (utilise `config/basalt_autoplay.json` sur `http://127.0.0.1:8080`).
- Lancer le driver KotOR 2 : `start_driver_server.bat` (écoute sur `http://127.0.0.1:8081`).

## Arrêt propre d'urgence : `F12` ou `Pause/Attn`

À tout moment (le jeu KotOR 2 peut avoir le focus), un appui sur **F12** ou **Pause/Attn** est intercepté par le pilote `:8081` :

1. toute injection clavier/souris est bloquée immédiatement (`HTTP 423`) ;
2. l'action en cours est abandonnée, les touches restées enfoncées sont relâchées et le jeu est remis en pause ;
3. la session en cours se termine proprement (`status: "STOPPED_BY_USER"`). Basalt et le jeu restent ouverts.

Équivalents : bouton Stop du tableau de bord, ou `python -B autoplay.py stop`. Le pilote se réarme automatiquement au prochain `run` / `new-game` (`POST :8081/resume`). Le pilote doit tourner (`start_driver_server.bat` / `launch_all.bat`) pour que les touches soient surveillées.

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
