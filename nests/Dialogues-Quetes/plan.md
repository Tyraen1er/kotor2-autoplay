# Plan — Dialogues-Quetes

## Etapes realisees

1. Creation de `documentation/prompt_mistral.md` (prompt systeme invariant et format JSON).
2. Implementation de `content/tools.py` exposant `TOOLS_REGISTRY` et interface CLI (`--list`, `--call <name> --args '<json>'`) :
   - `inspect_active_quests(save_name)`
   - `search_module_dialogues(module_name, query, max_results)`
   - `capture_dialogue_hd()`
3. Verification en lecture seule sur `000007 - Game6` (`avant-combat`) et le module `103per`.

## Prochaines etapes

1. Verifier l'integration en direct avec `http://127.0.0.1:8081/capture_crop` quand le driver est demarre.
2. Enrichir le filtrage par mots-cles metier pour les enigmes narratives et terminaux de quete.
