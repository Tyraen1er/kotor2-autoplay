# Catalogue des enigmes et terminaux de KotOR 2

Ce document synthetise les grands archetypes d'enigmes et de consoles rencontres dans Star Wars: Knights of the Old Republic II pour orienter rapidement la verification dans les fichiers `.dlg` du module courant.

## 1. Peragus (`101PER` - `106PER`)
- **Console medicale / sas d'ouverture (`101PER`)** : lecture de journaux (Coorta, T3-M4, HK-50), deblocage de la porte de la morgue puis de la sortie vers le niveau minier.
- **Turbolift / console de securite (`102PER`, `103PER`)** : recuperation du code d'acces vocal/numerique de maintenance (emprunte vocale HK-50 ou surcharge de console), sequences de sas et de verrouillage des champs de force.
- **Serie logique / codes de porte du depot (`103PER`)** : code compose a partir d'un indice dans les journaux d'entretien ou d'une progression numerique sur le terminal (souvent verification de paires/sequences et sous-programmes de maintenance).
- **Chambre des conduits / Hangar (`104PER` - `106PER`)** : routage de l'energie entre secteurs et fermeture de vannes de gaz/turbolift avant le depart du Harbinger/Ebon Hawk.

## 2. Telos (`201TEL` - `262TEL`)
- **Terminaux de securite Citadelle (`201TEL` - `204TEL`)** : mots de passe dans les datapads/journaux (enquete sur les contrebandiers, Czerka, Ithorians), piratage (Pointes informatiques) pour desactiver cameras/tourelles ou ouvrir des casiers.
- **Base militaire (`231TEL` - `232TEL`)** : recuperation des codes de securite sur des terminaux annexes, ouverture de la chambre de la navette et gestion des boucliers/tourelles.

## 3. Nar Shaddaa (`301NAR` - `352NAR`)
- **Pylones de puissance / distribution (`302NAR` / `303NAR`)** : equilibrage ou activation dans un ordre precis des pylones energetiques pour alimenter un terminal ou abaisser un champ de force.
- **Transpondeurs / code d'identification de l'Ebon Hawk** : changement du transpondeur via le terminal de dock (Fazz / Tienn Tubb / zone des docks) pour entrer dans l'espace de Goto.
- **Entrepot / Docks (Jekk'Jekk Tarr)** : enchainement de codes de porte, controle de gaz toxique et acces au conduit d'aeration.

## 4. Dxun (`401DXN` - `410DXN`)
- **Temple Sith (equipe secondaire)** :
  - **Equations mathematiques** : combinaison d'operateurs arithmetiques (`+ - * /`) ou evaluation exacte pour atteindre une valeur cible sur la console de la porte scellee.
  - **Sequences / series logiques** : detection de la suite arithmetique, geometrique ou par differences finies sur le terminal d'acces.
  - **Activation de pylones/interrupteurs** : ordre correct dicté par les inscriptions ou la symetrie de la salle.

## 5. Onderon (`501OND` - `512OND`)
- **Terminal crypte (enquete / palais royal)** : recoupement des indices d'interrogatoires, des journaux de capitaine et des terminaux cryptes pour dechiffrer l'identite des conspirateurs ou desactiver les tourelles du palais.

## 6. Korriban (`701KOR` - `711KOR`)
- **Academie Sith** : terminaux de test/enigmes de la philosophie Sith, code du panneau de sortie de l'academie et verification des journaux des eleves.
- **Tombe de Ludo Kressh / Piliers d'energie (Tours de Hanoi)** : transfert d'anneaux/charges d'energie entre 3 piliers (`A`, `B`, `C`) sans jamais placer une charge plus grande sur une plus petite (`2^n - 1` coups optimaux).

## 7. Yacht de Goto (`351NAR` / `352NAR`)
- **Codes de commande de systeme** : extraction des codes (Shutdown / Power / Turrets / Droid control) sur les terminaux secondaires dissémines dans le vaisseau, puis injection dans la console principale pour abaisser le bouclier et prendre la navette.
