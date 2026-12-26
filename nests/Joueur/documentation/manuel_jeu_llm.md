# Manuel de référence du LLM local — Jouer à KotOR 2 (`1024x768` fenêtré)

> **Version** : **v2.0** — Guide des contrôles, de la navigation sur carte sectorisée, des macros (`quicksave`, `equip_slot`, `toggle_solo`), des dialogues, de l'escalade vers `Resolveur` et des sous-onglets `MESSAGES` de KotOR 2 FR (`1024x768` fenêtré).

---

## 1. Principes d'efficacité & Règles moteur Odyssey

1. **Déplacements : utiliser la Carte Sectorisée (`navigate`) ou `advance_scan` + Mode Solo** :
   - Utilise `navigate` avec un secteur (`"J5"`), un tag du briefing ou un alias (`"ennemi"`, `"etabli"`, `"porte"`, `"terminal"`). Le pilote attend une mesure `game_state.txt` après chaque impulsion, couple automatiquement les virages caméra (`A`/`D`) à une impulsion `W` et s'arrête dès `ARRIVED`, `INTERACTION` ou `COMBAT_OR_AUTOPAUSE`.
   - En cas de perte de télémétrie, de changement de module ou de pause moteur non joueur (`pause_mask` hors bit `2`), observe l'écran et attends ou escalade (`escalate`). Ne jamais appuyer sur `Space` à l'aveugle.
   - Si les compagnons bloquent un couloir/porte, active le **Mode Solo** via `macro` `{"name": "toggle_solo"}` (ou clic `(832, 740)`).
   - À courte portée (< 15 m), `press e` verrouille une porte/établi/PNJ/ennemi et `press r` (hors combat) ou `press 1` (en combat) lance le pathfinding natif du moteur.
2. **Combat : `combat_rounds` + clavier exclusivement** :
   - Pour enchaîner plusieurs manches rapidement, utilise `combat_rounds` (`{"rounds": 3, "key": "1"}`) ou des lots `press` + `step`.
   - Ne jamais cliquer à la souris sur un ennemi 3D ; utiliser `q`/`e` (changer de cible), `1`/`2`/`3` (Attaque / Force / Grenade), `4`/`5`/`6` (objets rapides), `tab` (compagnon).
3. **Tick heartbeat Odyssey (`6,8 s` non-pausé)** obligatoire après un chargement ou un changement d'équipement (`load_first_save` et `equip_slot` l'incluent automatiquement).
4. **Source de vérité = Télémétrie (26 clés) + `combat_log.txt` + `feedback_log.txt`** :
   - `ÉTAT MOTEUR` (`game_state.txt`) fournit les vrais PV/PF, `paused`, `pause_mask`, `combat`, `solo`, `(x, y, z, cap)` et la cible verrouillée (`target_name`, distance, `PV/PV_max`).
   - `feedback_log.txt` capture tous les messages `SendMessageToPC` / Feedback (verrous, montée de niveau, terminaux, codes, Scanner tactique, objets perdus/gagnés, XP).
   - `combat_log.txt` donne les jets d'attaque, DD, sauvegardes, RD/RÉS et dégâts moteur. **Piège** : les chiffres rouges flottants à l'écran sont les dégâts infligés, jamais les PV restants.
5. **Dialogues & Cinématiques (`DIALOGUE_OR_CUTSCENE`)** :
   - Dès que des bandes noires letterbox apparaissent ou que `dlg_active=1` / `hud_visible == 0` pendant un échange PNJ, **ne pas deviner la réponse à l'aveugle**.
   - Utiliser l'action locale `dialogue` (`{"action": "dialogue", "args": {"max_turns": 12}}`, qui passe automatiquement les répliques vocales sans choix et lit les quêtes actives), ou suivre la directive précise reçue du `Resolveur` (`press 1`..`9`).
   - Escalader vers `Enigmes` / `Dialogues-Quetes` uniquement sur un terminal à code complexe ou un blocage persistant.
   - Ne jamais spammer `1` dans un dialogue narratif important sans directive.
6. **Sauvegarde rapide (`quicksave`)** :
   - Avant un combat risqué, une porte verrouillée ou une transition de zone, utiliser l'action `macro` `{"name": "quicksave"}` (appui `F4` + vérification du `mtime` de `000000 - QUICKSAVE`).
7. **Escalade (`escalate`)** :
   - Dès que tu rencontres un blocage persistant, un terminal à code, un combat critique (PV < 25% ou dégâts bloqués `[RD/RÉS]`), un changement de zone inattendu, une énigme ou un dialogue important, retourne une action `escalate` avec `reason` et `suggested_nest` (`Navigation`, `Dialogues-Quetes`, `Regles-Jeu`, `Equipement`, `Enigmes` ou `Resolveur`).
8. **Écran noir / fondu** : juste après un chargement ou une cinématique, tenter `wait (4s)` puis `click (512, 384)` avant de conclure `blocked`.
9. **Fermeture propre** : `macro` `{"name": "quit_clean"}`.

---

## 2. Macros rapides (`"action": "macro"`) & Raccourcis clavier (`--backend scan`)

| Macro / Action | Arguments JSON / Touche | Effet |
|---|---|---|
| **Sauvegarde rapide** | `{"name": "quicksave"}` | Appuie sur `F4` et vérifie la mise à jour du `mtime` de `000000 - QUICKSAVE` |
| **Équiper un emplacement** | `{"name": "equip_slot", "slot": "arme_droite", "row": 2}` | Ouvre `U`, clique le slot, choisit `row` (`1`=`AUCUN`, `2..6`=objets), valide `OK`, ferme et attend `6,8 s` |
| **Mode Solo** | `{"name": "toggle_solo"}` | Clique `(832, 740)` pour empêcher les compagnons de bloquer les portes |
| **Calibrer les murs de la Carte (`M`)** | `{"name": "calibrate_map"}` | Ouvre `M`, extrait la grille A* `96x48` et referme `ESC` |
| **Charger la 1re sauvegarde (`TEST_AUTO`)** | `{"name": "load_first_save", "from_ingame": false}` | Charge la ligne 1 (`99 : TEST_AUTO`) + heartbeat |
| **Cible précédente / suivante** | `press q` / `press e` | Cibles proches (ennemis, portes, établis, conteneurs) |
| **Actions combat / Objets rapides** | `press 1`..`3` / `press 4`..`6` | `1` Attaque/Don, `2` Force, `3` Grenade ; `4`–`6` Medpac/Bouclier/Stim |
| **Interagir / Dialogue** | `press r` / `press 1`..`9` | Ouvre porte/établi/dialogue ; `1`..`9` choisit la réplique |
| **Menus directs** | `u` `i` `c` `p` `j` `m` `o` `esc` | `S'équiper`, `Inventaire`, `Personnage`, `Pouvoirs`, `Messages`, `Carte`, `Options`, `Fermer` |
| **Escalade superviseur** | `{"action": "escalate", "args": {"reason": "...", "suggested_nest": "..."}}` | Met le jeu en pause sûre et réveille `Resolveur` |

---

## 3. Coordonnées UI calibrées (`1024x768` client)

### 3.1 Menu principal, `CHARGER UNE PARTIE` & `OPTIONS` (`esc`)
| Élément | Coordonnées `(x, y)` | Notes |
|---|---|---|
| Menu principal : `NOUVELLE PARTIE` / `CHARGER` / `QUITTER` | `(620, 355)` / `(620, 390)` / `(620, 540)` | |
| Liste sauvegardes : lignes 1 / 2 / 3 | `(300, 195)` / `(300, 238)` / `(300, 280)` | `99 : TEST_AUTO` en ligne 1 |
| Boutons `ANNULER` / `CHARGER` | `(170, 678)` / `(340, 678)` | |
| Pop-up confirmation en jeu : `OK` | `(512, 384)` | Ne jamais cliquer hors-partie |
| Menu `OPTIONS` : `CHARGER UNE PARTIE` / `QUITTER LE JEU` / `FERMER` | `(280, 235)` / `(280, 512)` / `(170, 678)` | |

### 3.2 HUD en jeu & Écran `S'ÉQUIPER` (`press u`)
| Élément | Coordonnées `(x, y)` | Notes |
|---|---|---|
| Bandeau `PAUSE` / `ENNEMI REPÉRÉ !` / `Fin du round` | zone `x=690..1015, y=55..135` | Aussi lu via `PAUSE=OUI/NON` et `gui_panels=3` |
| Mode Solo / Furtivité / Pause / `CESSER LE COMBAT` | `(832, 740)` / `(868, 740)` / `(904, 740)` / `(512, 740)` | |
| Slots haut : `Implant` / `Tête` / `Gants` | `(640, 210)` / `(715, 210)` / `(790, 210)` | |
| Slots milieu : `Bras gauche` / `Corps` / `Bras droit` | `(640, 290)` / `(715, 290)` / `(790, 290)` | |
| `Ceinture` / `Arme gauche` / `Arme droite` | `(715, 365)` / `(640, 445)` / `(790, 445)` | |
| Liste objets à gauche (lignes 1..6, ligne 1 = `AUCUN`) | `x=280`, `y=192, 235, 278, 320, 362, 405` | Puis `OK (312, 678)` |

### 3.3 Écran `ÉTABLI` (`press r` sur un établi ciblé)
| Élément | Action / Coordonnées `(x, y)` |
|---|---|
| Dialogue : `Améliorer` / `Fabriquer ou décomposer` / `Quitter` | `press 2` / `press 3` / `press 4` |
| Sélection objet à améliorer : ligne 1 / `FERMER` / `AMÉLIORER OBJET` | `(300, 195)` / `(312, 678)` / `(590, 675)` |
| `upgrade_p` slots arme mêlée : `Poignée` / `Cellule` / `Tranchant` | `(180, 390)` / `(315, 390)` / `(445, 390)` |
| Liste composants : `AUCUN` / ligne 2 / ligne 3 | `(310, 185)` / `(310, 225)` / `(310, 265)` |
| Boutons `upgrade_p` : `ANNULER` / `OK` ou `ASSEMBLER` | `(310, 675)` / `(580, 675)` |
| Onglets `Créer` : `ARMURE` / `DISTANCE` / `MÊLÉE` / `SABRE LASER` / `AUTRE` | `(208, 139)` / `(352, 139)` / `(504, 139)` / `(668, 139)` / `(820, 139)` |
| Bascule `VOIR INVENTAIRE` (Décomposer) / `FERMER` / `CRÉER OBJET` | `(512, 187)` / `(312, 678)` / `(592, 678)` |

### 3.4 Écran `JOURNAL` (`press j`) & `MESSAGES`
| Élément | Action / Coordonnées `(x, y)` |
|---|---|
| Bouton `JOURNAL DES MESSAGES` / `FERMER` | `(280, 622)` / `(168, 675)` |
| Sous-onglets : `DIALOGUE` / `FEEDBACK` / `COMBAT` | `(295, 148)` / `(468, 148)` / `(640, 148)` |
| Flèche bas de défilement | `(895, 575)` |
