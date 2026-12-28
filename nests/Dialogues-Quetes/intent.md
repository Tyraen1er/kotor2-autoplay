# Definition

Specialiste Mistral a contexte isole dedie a la lecture HD des dialogues, au journal de quetes (global.jrl/PARTYTABLE) et a la progression narrative.

## Lasting features

- [x] Lire les quetes actives d'une sauvegarde (`PARTYTABLE.res`) et resoudre leurs intitules/etapes depuis `global.jrl` et `dialog.tlk` en lecture seule via `content/tools.py`.
- [x] Rechercher des repliques et choix de dialogue dans les archives `.dlg` d'un module (`Modules/{mod}.rim`, `{mod}_s.rim`, `{mod}_dlg.erf`, `Override`).
- [x] Capturer les zones HD de dialogue (`dialogue_npc`, `dialogue_replies`) via le driver local lorsqu'il est actif, avec repli propre hors ligne.
- [x] Piloter une sequence complete de dialogue via `DialogueController` (`content/dialogue_controller.py`) en lisant les quetes actives et en repondant via un backend Mistral JSON jusqu'a sortie de `DIALOGUE_OR_CUTSCENE`, avec interruption immediate `STOPPED_BY_USER` sur arret utilisateur et validation stricte des bornes de choix.
- [ ] Valider un cycle complet d'escalade narrative `Joueur -> Resolveur -> Dialogues-Quetes -> Resolveur -> Joueur`.

## Working rules

- Ne jamais modifier `D:\SteamLibrary\steamapps\common\Knights of the Old Republic II` ni les sauvegardes de reference `000000..000008`.
- Toujours utiliser `sys.dont_write_bytecode = True` et l'encodage `cp1252` (`errors="replace"`) lors des lectures brutes de ressources.
- Horodater tout journal JSONL du nid en ISO-8601 avec fuseau local (`datetime.now().astimezone().isoformat(timespec="seconds")`).
- Garder les conclusions destinees au `Resolveur` concises et conformes au schema JSON de `documentation/prompt_mistral.md`.
- Ne jamais laisser de fichier parasite ni de `__pycache__` a la racine du nid.

## One-off tasks

- Brancher un resume des variables `SWVarTable` critiques lorsqu'un blocage de quete depend d'un drapeau global precis.
