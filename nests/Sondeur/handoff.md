# Handoff — Sondeur (session du 28/12/2026)

## Travail fait : correctifs de l'audit externe (rapport-externe.txt, point 5 P1)

Périmètre modifié : `nests/Sondeur/content/probe_agent.py`, `core/ui_knowledge.py`,
`logs/runtime/ui_knowledge.json` (+ fichiers du nid). Aucun commit.

1. **Attribution des essais à leur écran** (`probe_agent.py`) : nouvelle structure
   `probed_on[screen_id]` (touches réellement sondées par écran) et `screen_visits` (ordre de
   visite). Une conclusion `learned` est écrite sur l'écran où la touche a été sondée (A si
   testée avant la bascule) ; une touche jamais sondée est ignorée. Sur `screen_changed`,
   l'historique local est réinitialisé à une note de contexte (« nouvel écran B, aucun essai
   encore fait dessus ») et `img`/`last_image` passent à la capture du nouvel écran.
2. **Fiabilité `probes == 0`** (`core/ui_knowledge.py`) : `is_trusted` et `format_for_prompt`
   exigent désormais `probes > 0` (ou une `recipe` explicite) ; l’intégration conserve la compatibilité des appels directs à `learn` avec touche et effet. Une transition seule laisse le compteur à zéro.
3. **Échec de capture en mode réel** : `DryProbeDriver.allow_headless = True`,
   `LiveProbeDriver.allow_headless = False` ; si `capture()` lève ou renvoie `None` sur un
   pilote sans `allow_headless`, retour immédiat `NO_SCREEN` sans aucune sonde clavier (jamais
   écrasé par `BUDGET`). Le chemin de simulation sans image est conservé pour les mocks.
4. **Écrans critiques** : `SENSITIVE_MENU_KEYWORDS` (sauvegarde/chargement/suppression/quitter,
   FR+EN) ; si l'objectif, la pensée Mistral ou la note d'écran matche, `enter` est refusé
   (y compris `first_key`), les autres touches restent autorisées.
5. **Assainissement `logs/runtime/ui_knowledge.json`** : `screen_006` — touches
   `enter`/`left`/`right` (héritées de `screen_005`) retirées, `stale: true`, note ajoutée,
   `up`/`down` et tous les autres écrans préservés.

## Vérification

Script `C:\Users\emman\AppData\Local\Temp\opencode\verify_sondeur_fixes.py`
(`python -B`) : 28/28 vérifications OK — cas A→Enter→B, exception/None de capture live,
simulation sans image, écran sauvegarde (enter refusé, down autorisé), compat `learn` direct,
contenu du JSON assaini.

## À savoir

- Les assertions sur le changement d’écran ont été mises à jour lors de l’intégration.
- L'effet générique « fait basculer » écrit sur A lors d'une bascule est ensuite affiné par la
  conclusion Mistral sur la même touche (même écran A) : comportement voulu.
- Fichiers de vérification temporaires laissés dans %TEMP%\opencode (sanitize_*.py,
  verify_*.py), hors dépôt.
