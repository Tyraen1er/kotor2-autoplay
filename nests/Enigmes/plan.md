# Plan — Enigmes

## Objectifs
- Maintenir le catalogue des enigmes et terminaux KotOR 2 (`documentation/catalogue_enigmes_kotor2.md`).
- Fournir des outils deterministes d'extraction de dialogues (`.dlg`) et de resolution logique/mathematique (`content/tools.py`).
- Permettre la capture HD des consoles et puzzles lorsque le driver `127.0.0.1:8081` est lance.

## Etapes
1. Inspecter le module concerne via `inspect_module_dialogs` pour lire les indices, codes et scripts associes.
2. Si un calcul, une suite ou un puzzle (Hanoi, equation) apparait, appeler `solve_math_or_logic`.
3. Si un element visuel (symbole, pylone, schema) manque dans les textes, appeler `capture_puzzle_hd`.
4. Synthetiser la solution exacte et l'ordre des clics/reponses pour le joueur.
