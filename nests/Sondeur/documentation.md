# Documentation — Sondeur (KotOR 2 Autoplay)

## 1. Rôle

Le Sondeur est le centre de réflexion du projet : quand le Joueur ou la création de personnage rencontre un écran ou un menu dont personne ne connaît les commandes, il découvre lui-même, au clavier, comment cet écran réagit, et l'explique à l'appelant. Il ne joue pas et ne clique jamais.

## 2. Boucle (`nests/Sondeur/content/probe_agent.py`)

1. Capture de l'écran courant et recherche dans la mémoire d'interface (écran déjà compris ?).
2. Mistral, avec le prompt dédié [probe_prompt.md](documentation/probe_prompt.md), propose **une** touche à tester (`next_key`) et conclut l'essai précédent (`learned`).
3. Le pilote exécute la sonde : capture avant, appui, capture après, mesure objective (`screen_change`) et image « AVANT | APRES » de la zone changée, à taille d'origine.
4. Les conclusions sont écrites dans la mémoire ; la boucle s'arrête quand Mistral répond `done` (status `RESOLVED`), au budget (`BUDGET`), sur erreur backend ou sur arrêt F12/Pause (`STOPPED`).

Mesure objective (`driver/kotor2_driver.py::screen_change`) : grille 16×12 ; une cellule compte si ≥ 0,5 % de ses pixels ont changé ; `bbox` = enveloppe des cellules touchées. **Bruit de fond** : deux captures sans entrée, séparées de 0,35 s, mesurent ce qui bouge tout seul (brume, modèle 3D : deux prises réelles du même écran à 11 min d'écart diffèrent sur 5 % des pixels) ; une cellule ne compte que si elle a changé de plus de 1,5 × ce bruit + 0,5 %. Via le serveur pilote : `POST :8081/probe` (renvoie la mesure et l'image comparée en base64).

Touches autorisées : flèches, `enter`, `tab`, `1`..`9`. Jamais `esc`.

## 3. Mémoire d'interface (`core/ui_knowledge.py`)

- Une entrée par état d'écran : signature grise 32×24 de la capture, étiquette, liste `touche -> effet` avec nombre de confirmations, notes, `probes`, compteur `failures` et drapeau `stale`.
- Deux captures sont le même écran si distance moyenne < 7 (calibré sur l'écran de création : même écran 3,6, un bouton qui change 2,0, grand panneau ouvert 15,1).
- Invalidation automatique : après 2 échecs de stagnation sur un écran connu (`record_failure`), l'entrée passe en `stale=True` (`is_trusted == False`, `format_for_prompt == ""`) pour forcer une ré-exploration `Sondeur` plutôt que de répéter une fausse conclusion ; toute nouvelle conclusion via `learn(...)` remet `failures=0` et `stale=False`.
- Fichier : `logs/runtime/ui_knowledge.json`. Le Sondeur écrit ; le Joueur, la création (`chargen_controller.py`) et la montée de niveau (`levelup_controller.py`) lisent (bloc `ECRAN CONNU` du prompt).

## 4. Appels

- **Relais** : `Joueur` renvoie un rapport `ESCALATE` avec `to_nest: Sondeur` : soit automatiquement (déclencheur `UNKNOWN_SCREEN` du `StuckDetector`, au plus 2 fois par tour du Joueur), soit par `escalate` avec `suggested_nest: Sondeur`, soit via le `Resolveur` qui rend `CONSULT` vers `Sondeur`. `core/run_nest_agent.py` exécute `run_sondeur_turn` (budget `2 × max_tool_turns`, soit 16 essais par défaut) ; le Sondeur répond `RESUME` à son appelant (Joueur, ou Resolveur) avec la connaissance en directive (≤ 12 lignes).
- **Création de personnage** (`nests/Joueur/content/chargen_controller.py`) : appel en cours de process, deux déclencheurs : action `probe` demandée par le modèle, ou stagnation (même action répétée 3 fois alors que l'écran n'a pas bougé) ; au plus 2 explorations par création, 8 essais chacune. La conclusion est injectée dans les prompts suivants.
- **Journal** : `logs/sessions/<session_id>/sondeur.jsonl` (`start`, `screen`, `probe`, `learned`, `resolved`, `end`).

## 5. Pièges connus

- Lorsque `first_key` est fourni par l'appelant (`probe`), la sonde est exécutée immédiatement avant le premier appel Mistral (économie d'un prefill Vision), et un basculement d'écran détecté par signature (`signature_distance > MATCH_THRESHOLD`) re-synchronise automatiquement `entry` vers le nouvel écran (`screen_changed`) pour éviter de mélanger les conclusions entre deux écrans.
- Une conclusion fausse du modèle est désormais invalidée automatiquement après 2 stagnations (`UIKnowledge.record_failure` → `stale=True`), ce qui déclenche une nouvelle sonde plutôt qu'une boucle infinie.
- Non testé sur un vrai écran à ce jour : mesure, tolérance de reconnaissance et qualité des conclusions restent à valider en live.
