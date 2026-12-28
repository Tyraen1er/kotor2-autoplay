# Definition

Centre de reflexion secondaire de KotOR 2 Autoplay : devant un ecran ou un menu inconnu, il elucide par lui-meme les commandes (touche testee, comparaison capture avant/apres, conclusion) et enregistre ses resultats dans une memoire d'interface reutilisable.

## Lasting features

- [x] Tester une touche au clavier et mesurer objectivement ce qui a change a l'ecran (zone, pourcentage) via `driver/kotor2_driver.py::probe_key` et la route `POST :8081/probe`
- [x] Boucle d'exploration pilotee par Mistral (`content/probe_agent.py::explore_screen`) : une touche par essai, conclusion de l'effet, arret quand il estime avoir compris
- [x] Memoire d'interface persistante (`core/ui_knowledge.py`, `logs/runtime/ui_knowledge.json`) : un ecran reconnu par ressemblance de capture rend ses conclusions connues
- [x] Rattachement au relais `kotor2-relay/v1` : le Joueur l'appelle par `escalate` avec `suggested_nest: Sondeur` ; il renvoie une directive `RESUME` a l'appelant
- [x] Appel depuis la creation de personnage : a la demande du modele (`probe`) ou automatiquement quand la meme action repete 3 fois ne change pas l'ecran
- [ ] Valider en session live l'elucidation d'un menu reel (ecran des caracteristiques, puis des dons)

## Working rules

- Clavier uniquement : le Sondeur ne clique jamais
- Ne jamais tester `esc` : il risque de quitter l'ecran a comprendre
- Une seule touche par essai, jamais plus de 2 fois la meme sur un ecran
- N'enregistrer que des conclusions issues d'une mesure, jamais une supposition
- Chaque conclusion est attribuee a l'ecran ou la touche a reellement ete sondee ; jamais a l'ecran d'arrivee d'une bascule
- Aucune touche `enter` exploratoire sur un menu de sauvegarde, de chargement, de suppression ou de sortie (correctif audit externe du 28/12/2026, point 5)
- Sans capture fiable en mode reel : status `NO_SCREEN` et suspension de toute sonde clavier

## One-off tasks
