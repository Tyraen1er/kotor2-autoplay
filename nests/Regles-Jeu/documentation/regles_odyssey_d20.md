# Regles Odyssey d20 et D20 Overhaul

Synthese compacte des mecaniques du moteur Odyssey de KotOR 2 et des points cles de `D20_Overhaul_KotOR_2`.

## 1. Jet d'attaque et Defense (CA)
- **Formule de touche** : `1d20 + BBA + modificateur (FOR ou DEX avec Finesse) + bonus d'arme + bonus de pouvoirs/effets >= Defense cible`.
- **1 naturel** : echec automatique (miss). **20 naturel** : reussite automatique (hit).
- **Defense** : `10 + armure + min(mod_DEX, plafond_DEX_armure) + bonus_classe (Jedi/Defense) + bonus_dons + bonus_effets`.
- **Plafond critique `+10`** : dans le moteur Odyssey, le cumul des bonus de CA provenant des **dons et effets/pouvoirs** est plafonne a `+10` (hors base `10`, armure, DEX et bonus de classe).

## 2. Menace et Coup Critique
- Chaque arme possede une **plage de menace** (`crit_min`, ex. `20`, `19-20`, `17-20` avec Affutage / Keen) et un **multiplicateur** (`x2` ou `x3`).
- Si le jet brut `d20 >= crit_min` et qu'il touche, un **jet de confirmation** est effectue contre la Defense de la cible (meme bonus).
- Un `20` naturel confirme aussi la touche si le second jet touche (dans Odyssey, `1` sur la confirmation rate).

## 3. Types de degats et reductions
- Types physiques : **tranchant**, **contondant**, **perforant**.
- Types energetiques/speciaux : **energie**, **blaster**, **ion**, **sonique**, **froid**, **feu**, **electrique**, **cote obscur**, **universel**.
- Les boucliers, plaques d'armure et resistances absorbent selon le type (`[RD/RÉS]` dans `combat_log.txt`).

## 4. Piege connu : `GetTotalDamageDealt()`
- Dans le moteur KotOR 2, la fonction de script `GetTotalDamageDealt()` peut **double-compter** les degats en cas d'evenements enchaines ou d'attaques multiples dans le meme round. Toujours croiser avec le delta reel des PV (`CurrentHitPoints`) et le detail du `combat_log.txt`.

## 5. Heartbeat `6,8 s`
- Le cycle de mise a jour des effets/IA/equipement (`OnHeartbeat`) du moteur Odyssey tourne environ toutes les **6,8 secondes** (round de combat ~3 s, rafraichissement complet des buffs/scripts/etats d'equipement jusqu'a `6,8 s`).
- Apres un changement d'equipement ou l'activation d'une posture, prevoir une courte attente avant de mesurer ou juger la Defense/les degats en combat.

## 6. Montee de niveau (D20 Overhaul)
- Inspecter `feat.2da`, `featgain.2da`, `spells.2da`, `classpowergain.2da` et `classes.2da` via `query_game_2da` car `D20_Overhaul_KotOR_2` modifie de nombreux dons, formes de sabre (ex. Ataru, Makashi, Soresu, Shien, Juyo), pouvoirs de Force et progressions.
- Regle de priorite : les fichiers dans `Override/` ecrasent toujours ceux des archives BIF.
