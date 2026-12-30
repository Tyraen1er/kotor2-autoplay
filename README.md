# Kotor2-autoplay

Orchestrateur séquentiel multi-nids pour jouer automatiquement à **Star Wars: Knights of the Old Republic II — The Sith Lords** avec un seul modèle local **Mistral-5-Nano-Preview-MXFP4** servi par **Basalt v0.10.0**.

## Architecture séquentielle (1 agent actif à la fois)

Pour préserver la RAM et la VRAM, un seul agent Mistral s'exécute à la fois, protégé par un verrou atomique (`logs/runtime/active_mistral_agent.lock`). Par défaut (`isolate_processes=True`), chaque tour de relais s'exécute dans son propre sous-processus Python (`python -B -m core.run_nest_agent`) qui se termine complètement avant le suivant, libérant 100 % de sa mémoire.

Les échanges entre nids sont consignés dans des rapports Markdown + JSON (`logs/sessions/<session_id>/reports/XXXX_<from>_to_<to>.md`), reflétés dans `logs/runtime/latest_report.md` et `logs/runtime/relay_status.json`.

## Les 9 nids référencés dans `ALL_NESTS`

| Nid | Rôle |
| --- | --- |
| `Organisateur` | Gestion du projet et architecture. Aucun appel de jeu à Mistral pour ce rôle. |
| `Joueur` | Exécute un objectif, rapporte son résultat ou l’obstacle et maintient les contrôles du jeu |
| `Resolveur` | Planifie la progression, insère les détours, vérifie les résultats et consulte les spécialistes |
| `Sondeur` | Centre de réflexion : devant un écran ou un menu inconnu, teste les touches au clavier, mesure leur effet et mémorise ses conclusions |
| `Enigmes` | Spécialiste puzzles et terminaux (ex. codes, séquences, énigmes de Peragus/Nar Shaddaa) |
| `Regles-Jeu` | Spécialiste règles D20 KotOR 2 (jets, dons, pouvoirs de Force, combat) |
| `Equipement` | Spécialiste inventaire, établis, améliorations et équipement de l'équipe |
| `Navigation` | Spécialiste modules, cartes, transitions de zones et déblocage de déplacements |
| `Dialogues-Quetes` | Spécialiste journaux de quêtes, dialogues, alignement et influence |

## Campagne continue et répartition des décisions

Les choix 1 et 2 de `launch_all.bat` activent `--continuous`. Au premier tour, le Joueur observe l'écran, la télémétrie et les repères locaux. Il adresse `PLAN_REQUIRED` au Résolveur. La mission et les objectifs en réserve restent dans `logs/sessions/<id>/objectives.json`. Le premier élément de `stack` est actif. Une nouvelle session commence sans pile. Le rechargement d'une sauvegarde invalide le plan.

Le [protocole du Résolveur](nests/Resolveur/documentation/planification.md) permet de préparer jusqu'à quatre objectifs par réponse, avec huit en réserve au total. `replace` reconstruit le plan, `insert` intercale des prérequis, `resume` garde la tâche en cours et `confirm` valide une réussite déclarée en citant une preuve. Un plan mal formé déclenche une demande de correction. La pile existante reste intacte si la correction échoue.

Exemple de détour possible dans l'Ebon Hawk

1. Le Joueur tente d'utiliser une console. Il signale le manque constaté d'un programme d'intrusion.
2. Le Résolveur demande le coût à Enigmes et peut vérifier le contenu d'une sauvegarde auprès d'Equipement. Il insère la fouille d'un contenant identifié avant la console.
3. Une arrivée à proximité confirme seulement le trajet. Le Résolveur vérifie le butin avant de reprendre l'objectif suspendu. Une sauvegarde antérieure au ramassage ne suffit pas à exclure l'objet.

Le [Joueur](nests/Joueur/documentation/execution.md) reçoit la tâche courante, son critère, les faits utiles à l'écran et les trois derniers essais locaux. Une action est vérifiée à la fois. Si la carte identifie une instance unique, le pilote peut effectuer le trajet, cibler avec E et interagir avec R après contrôle des coordonnées. La mention `pilot` dans `player_actions.jsonl` distingue ces gestes des décisions du modèle. En cas d'ambiguïté, le Joueur retrouve la décision.

| Rapport du Joueur | Traitement par le Résolveur |
| --- | --- |
| `OBJECTIVE_REACHED` | `verified=true` indique une preuve du pilote liée à l'identifiant courant. Une déclaration `done` du modèle reste à vérifier. |
| `OBJECTIVE_BLOCKED` | Maintenir l'objectif pendant l'enquête et envisager un détour. Trois tranches sans validation imposent une réévaluation. |
| `INTERRUPTION` | Réexaminer la situation après un changement de zone, un combat, une conversation, un indice du journal ou une reprise de sauvegarde. |
| `CONTINUE` | Reprendre la même tâche à la tranche suivante. |

Le Résolveur peut transmettre directement l'objectif déjà préparé si le résultat est vérifié et le HUD contrôlable dans le bon module. Son rapport porte alors `automatic=true`. Cela évite une inférence. Les preuves mécaniques portent sur la distance à une instance précise (2,2 m), l'ouverture ciblée d'une console, la fin du combat ou l'arrivée dans le module demandé. L'apparition du terminal laisse son utilisation à vérifier.

### Consultations spécialisées

Chaque spécialiste et le Sondeur chargent leur propre `documentation/expertise.md`. Une question métier est autonome. Seuls les champs utiles au domaine et, sur demande, l'image sont transmis au modèle. Chaque résultat d'outil est limité à 5 000 caractères dans son contexte. Le rapport technique conserve la sortie complète. Le Sondeur dispose des essais faits sur son écran.

Un nid peut renvoyer `OUT_OF_SCOPE` avec `reason`, `suggested_nest` et une `question` reformulée. Le Résolveur vérifie le destinataire, le type d'écran, les nids déjà sollicités et le quota de l'incident (trois consultations par défaut). Le renvoi compte dans le quota. Un renvoi circulaire ou indisponible revient au Résolveur pour arbitrage. Le Sondeur est réservé aux menus inconnus. Organisateur assure la gestion du projet.

### Mémoire et décisions du Joueur

Hors campagne, les appels autonomes conservent leurs directives et leurs lots d'actions. En campagne, le Résolveur conserve le plan et le Joueur ne voit que les effets de son objectif courant. Les faits de campagne et les quêtes restent disponibles pour le Résolveur.

- Dans `logs/sessions/<id>/campaign_memory.json`, Le Joueur conserve l’intention du pas et les effets mesurés. Hors campagne il gère aussi son sous-objectif et son hypothèse. Les observations, les cinq derniers essais et les informations du journal issues des sauvegardes automatiques vérifiées restent séparés. Une nouvelle session repart à zéro. Un rechargement détecté invalide ce contexte. Les connaissances d'interface et les tactiques restent dans leurs mémoires habituelles.
- Dans `player_actions.jsonl`, `action_done` indique l'exécution d'une commande. Le champ `expected_result` décrit l'effet final d'un lot de six actions au maximum, par exemple cibler avec `e` puis interagir avec `r`. Un changement d'écran, de zone ou de combat peut interrompre le lot. Un lot incomplet ne compte pas comme un échec de l'effet attendu.
- L'événement `effect` consigne le verdict au pas suivant, y compris au tour suivant. Un effet peut être confirmé immédiatement (`observed`). En pause, les effets du monde restent en attente (`pending`) tant qu'aucune reprise n'est constatée. Le compteur Windows `tick` avance même en pause. Un `step` peut faire avancer le monde pour vérifier la même tentative, un `wait` ne lève pas la pause. Deux résultats négatifs consécutifs (`not_observed`) déclenchent un rapport au Resolveur. Une mesure insuffisante (`unknown`) ne compte pas comme un échec.
- Le Sondeur peut proposer une `procedure` issue de ses 1 à 3 derniers essais consécutifs sur un même menu. Seules les flèches et Tab sont admises. Le Joueur ou le contrôleur de création demande explicitement son identifiant. Le pilote compare le mode et la signature visuelle avant et après chaque touche. Un écart, une absence de changement ou un arrêt utilisateur interrompt la séquence. Le serveur renvoie la capture après la touche sur demande (`include_after` sur `/probe`). Le Sondeur et le rejeu la réutilisent. Avec un ancien serveur, une capture supplémentaire reste possible.

### Pause et consoles

Sur le HUD, `pause_mask=2` correspond à la pause joueur. Le pilote la rétablit avant une longue réflexion. Une demande Espace, seule ou suivie d’une attente, devient un unique `step` de deux secondes au maximum si la pause joueur est confirmée. L’événement `resume_as_step` trace la conversion. Le verdict `world_resumed [observed]` exige une reprise constatée par le pilote ou une avancée du compteur moteur `unpaused_samples`. Une interaction déjà en attente conserve son propre critère de réussite.

Le mode `TERMINAL` reconnaît les deux panneaux de la console même lorsque le HUD cesse de publier des relevés. Le Joueur relit les options après chaque réponse. La macro `dismiss_popup` exige un bouton OK détecté.

## Navigation et panorama à 360°

Le pilote charge les surfaces praticables WOK des pièces du module avec PyKotor et Shapely 2. Il vérifie chaque segment, privilégie une marge de 52 cm et essaie ensuite 32 puis 16 cm. Le calcul est plan et statique. Des étages superposés, des portes et des acteurs peuvent encore exiger un détour. Les cartes anciennes sont régénérées. Les identifiants des objets sauvegardés et des modèles d’origine restent utilisables lorsque la correspondance est unique.

La variante D20 `combat_log_all` + `telemetry_dev_v5` (commit `54b4f1e`) fournit le cap de la caméra en exploration. La v4 garde la navigation par orientation du leader. Installer Shapely 2 dans l’environnement Python du lanceur et vérifier les dépendances avec `python -B autoplay.py doctor`. Le patch v5 ne crée aucun raccourci clavier. Le pilote règle la durée des touches A et D et contrôle l’angle obtenu à partir des mesures du moteur.

Commandes de diagnostic à utiliser hors campagne, avec la fenêtre du jeu au premier plan sur le HUD d’exploration v5.

```powershell
python -B driver/kotor2_driver.py camera --steps -1
python -B driver/kotor2_driver.py camera --heading 90
python -B driver/kotor2_driver.py camera --panorama logs/panorama.png
```

Un pas positif vise 45° vers la gauche. Le panorama vise huit caps espacés de 45° avec une tolérance de 4° et revient au cap initial si le contrôle est conservé. Le jeu avance durant la prise de vues. Le pilote peut lever puis rétablir la pause manuelle. Une interruption, un changement de scène, une perte de focus ou un cap invalide interrompent le balayage.

En campagne, chaque trajet produit un événement `navigation_trace` dans le fichier de session `player_actions.jsonl`. Il conserve les itinéraires et les mesures après les frappes. Un délai dépassé ou une dérive peut déclencher une planche `shots/panorama_*.png` si la caméra a fourni des mesures valides. Une seule image est alors transmise à Navigation via le Résolveur. Si la prise de vues échoue, l’événement `panorama_error` en indique la raison et la capture simple reste disponible.

## Reprendre une partie

Le choix 2 de `launch_all.bat` vérifie d’abord la fenêtre puis le panneau actif. Il démarre Steam si nécessaire. Au menu principal, il ouvre la liste des sauvegardes. Si la liste est déjà ouverte hors partie, il reprend directement à cette étape. Il charge la première ligne et attend deux mesures du personnage avant de lancer les nids. Une partie déjà active reste en cours. F12 et Pause/Attn interrompent aussi cette préparation.

Le pilote reconnaît les panneaux natifs `mainmenu_p`, `saveload_p` et `loadscreen_p`. Il vérifie la progression des compteurs. Depuis le correctif D20 `54b4f1e`, les panneaux sont mesurés même sans frappe. L’ancienne v5 (`5E4ACFB9…`) peut rester figée. Lancer `python -B autoplay.py doctor` pour identifier la version installée.

Si la reprise s’interrompt avant le premier relais, le moniteur affiche le motif. Consulter `logs/runtime/startup.jsonl` pour retrouver le lancement par identifiant, l’état de la fenêtre, les panneaux rencontrés et les compteurs du moteur. Les anciens rapports de campagne peuvent dater d’un essai précédent.

## Disposition Windows et suivi des nids

Les choix 1 et 2 de `launch_all.bat` replacent les trois terminaux sur l’écran du jeu et ouvrent le suivi sur l’autre écran. Le jeu et Trieste gardent leurs propres fenêtres. Les choix 3 et 4 restent indépendants. Pour ajuster la disposition, modifier `config/window_layout.json`. Chaque rectangle donne la position horizontale, la position verticale, la largeur et la hauteur en pixels physiques par rapport à la zone de travail de référence. Le lanceur reconnaît les fenêtres par leur titre exact et ignore les doublons. Il faut trois fenêtres de terminal distinctes.

La carte affiche les huit nids de jeu, le dernier relais en bleu, le nid actif en jaune et la durée de la requête Mistral lorsqu’elle est en cours. Les objectifs suivent l’ordre de la pile. La mémoire et la capture correspondent aux dernières mesures disponibles. Le moniteur ne sollicite ni le modèle ni le pilote. Il n’envoie aucun message Trieste.

- Le rouge indique un échec ou la disparition du processus. L’orange indique une demande d’arrêt, un arrêt volontaire ou la fin de la campagne. L’écran de fin reste visible jusqu’au prochain lancement ou à la fermeture de la fenêtre.
- Le violet indique que le moniteur ne fournit plus de signal depuis huit secondes. Une longue requête Mistral ne déclenche pas cette alerte.
- Fermer la fenêtre laisse la campagne continuer. Dans Trieste, ouvrir l’application d’Organisateur puis **Réseau des nids** et autoriser la lecture du projet. Avec un seul écran, cette vue reste disponible sans fenêtre automatique.

Le suivi utilise Python 3.11, psutil, Pillow et le Chromium de Playwright avec l’accélération graphique désactivée. Le moniteur écrit `logs/runtime/monitor.json` et consigne ses erreurs dans `logs/runtime/monitor.log`. Les appels directs à `autoplay.py` restent indépendants du suivi.

## Perception et coûts

Le client Basalt demande à Mistral l’effort de raisonnement `max`. Les plafonds initiaux, réflexion comprise, sont de 4 096 tokens pour le Joueur, la création et les montées de niveau, et de 8 192 pour les spécialistes. Le délai de lecture HTTP est de 30 minutes. Les captures Vision sont encodées en PNG avec une largeur maximale de 1 024 pixels. Ces réglages favorisent la qualité au prix de décisions potentiellement plus longues.

Le Joueur envoie l'image à chaque décision d'exploration confiée à Mistral. La création de personnage utilise également Vision. Le texte seul est réservé à un combat actif sur un HUD stable, en pause joueur, avec une cible valide, des données fraîches et de nouvelles lignes de combat. Un rappel visuel a lieu au premier pas puis tous les quatre pas. Mistral peut demander l'image ou le manuel complet en une seule relance.

Les événements `decision` de `player_actions.jsonl` et `chargen.jsonl` contiennent `vision`, `backend_s` et `profile`. Les demandes de complément sont tracées séparément dans `context_requested`. Le profil utilise les compteurs de la réponse HTTP. Les différences de `prompt_ms`, `decode_ms` et `reused` du fichier de totaux sont incluses si une unique requête est attribuable. `KOTOR2_ALWAYS_VISION=1` force l'image pour le Joueur et la création. L'OCR local est désactivé par défaut. `KOTOR2_OCR=1` active les indices de Tesseract s'il est installé, avec priorité aux données françaises.

### Mesure hors jeu sur Fixe-RTX3080, 28 décembre 2026

Sur deux décisions texte de 1 475 tokens chacune, le temps de lecture de Basalt a été de 36,3 puis 32,0 secondes avec le contexte habituel de 32 768 tokens. Avec un contexte de 12 288 tokens, les mêmes entrées ont pris 35,7 puis 32,2 secondes à lire. Les deux configurations ont signalé un manque de mémoire vidéo pour les buffers de prompt et zéro token réutilisé. Ce petit échantillon justifie de conserver le contexte actuel. Ces mesures excluent la génération des réponses et ne prédisent pas le débit en partie.

### Télémétrie du HUD

Le lecteur accepte le format `telemetry_dev` v3 existant. Le projet D20 propose aussi la variante facultative `telemetry_dev_v4`, exclusive de `telemetry_dev`. Le pilote reconnaît automatiquement les deux formats. Le choix du producteur se fait lors de la construction du binaire.

La v4 écrit `telemetry_version=4` et termine chaque relevé par `snapshot_tick`, égal au `tick` initial. Le pilote rejette un relevé v4 incomplet. En jeu, `unpaused_samples` compte les relevés où `pause_mask=0`. Sa variation signale une reprise entre deux observations en pause. Ce compteur ne mesure ni une durée ni le nombre de tours de combat. Quand la cible est valide, `target_id` permet de vérifier son identité dans la zone. Pendant un échange, `dlg_kind` distingue un dialogue (1) d'un terminal (2).

### Menus hors HUD

La v4 du projet D20 à partir de `3365393` écrit aussi `menu_state.txt` (format 1, CP1252). Le pilote le lit même si `game_state.txt` est vide ou ancien. `read_menu_state()` renvoie un dictionnaire vide en l’absence de menu utilisable. Quand le relevé est valide, `read_game_state()` et les réponses HTTP qui l’exposent contiennent `menu`, `menu_tick` et `menu_age_s`. Le champ `fresh` reste propre au HUD.

Les contrôleurs de création et de montée de niveau, le Joueur, les dialogues et le Sondeur utilisent un résumé du panneau, du focus, des valeurs et bornes, des points restants, des boutons, des alertes ou de l’identifiant du conteneur selon les données disponibles. Le Resolveur et les spécialistes reçoivent le résumé identifié comme observation passée. Une sélection d’indice 0 désigne la première ligne. Un plafond absent reste inconnu.

La lecture rejette les relevés de plus d’une seconde, tronqués, incohérents ou inconnus. Le lecteur vérifie les ticks de début et de fin. Les 200 ms du producteur sont un intervalle minimal entre écritures. En jeu, le fichier peut rester figé pendant les changements d’écran. **Vision reste active dans les menus** et prend le relais sans demande supplémentaire au modèle si le fichier manque ou expire.

Un changement du panneau, du focus ou des valeurs pendant l’inférence invalide la décision. Quand le relevé expire, le pilote vérifie la capture. Il tolère le bruit léger et compare les différences locales pour repérer les chiffres modifiés. En création et en montée, deux captures rapprochées de part et d’autre du calcul permettent d’ignorer les petites animations présentes avant et après. La planche des dons est comparée via la capture du menu d’origine. Les vérifications n’ajoutent aucun appel au modèle.

### Choix du personnage

Le Joueur transmet à Mistral les valeurs observées, les validations envoyées, les sorties de panneau détectées et les étapes encore à vérifier. Les champs facultatifs `choice`, `remaining` et `complete` précisent les choix vus à l’écran, le solde de points et la possibilité de valider. La liste des objectifs reste distincte. Un raccourci essayé ou une touche Entrée ne garantit aucun acquis.

- `logs/runtime/character_progress.json` conserve le profil actif et les observations par niveau après l’entrée en jeu. Les fichiers `character_progress.creation.json` et `character_progress.pending.json` conservent le travail interrompu. Une création depuis le menu principal repart de zéro.
- Le niveau suivant est estimé depuis la dernière confirmation suivie d’un retour au HUD. Le jeu ne fournit pas d’identifiant unique de sauvegarde dans ces relevés. Après un changement manuel de partie, vérifier le profil et le niveau. Une demande explicite de montée peut préciser `archetype` et `current_level`.
- Les compteurs de blocage portent sur les essais sans nouvel état. Revenir aux mêmes valeurs ou alterner deux intitulés ne suffit pas à les réinitialiser indéfiniment. Le Sondeur intervient dans la limite de son budget. La montée dispose de 32 pas par défaut et conserve la limite explicite du demandeur.
- Dans `chargen.jsonl`, consulter `menu_check`, `panel_step`, `observed_choice` et `no_progress`. Les événements `stale_decision_discarded` précisent le motif du rejet. Pour une montée, les événements `levelup` de `player_actions.jsonl` contiennent les contrôles et les choix.

## Les 2 nids Trieste de support et d'ingénierie (`SUPPORT_NESTS`)

Ces deux nids ne sont pas invoqués dans la boucle de relais Mistral pendant le jeu ; ils structurent la maintenance et l'observabilité du projet sur le canevas Trieste :

| Nid | Rôle |
| --- | --- |
| `Pilote-Moteur` | Pilote bas niveau Windows/DirectInput (`driver/`), serveur `:8081`, calibration UI `1024x768`, walkmesh PyKotor et `telemetry_dev` v3 |
| `Observabilite-Logs` | Audit/rotation des journaux de sessions (`log_maintenance.py`), intégrité des mémoires Mistral et tableau de bord web Trieste (`nests/Observabilite-Logs/app/index.html`) |

## Prérequis, Chemins Configurables & Services

Les choix 1 et 2 de `launch_all.bat` ferment les processus `NVIDIA Broadcast.exe` avant la vérification des services pour libérer de la VRAM. Cela peut couper le microphone et la caméra virtuels de Broadcast. Les choix 3 et 4 le laissent ouvert.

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
