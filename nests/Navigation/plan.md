# Plan — Navigation

## Etapes realisees

1. Creation de `documentation/prompt_mistral.md` (prompt systeme invariant et contrat JSON).
2. Implementation de `content/tools.py` avec `TOOLS_REGISTRY` et interface CLI (`--list`, `--call <name> --args '<json>'`) :
   - `rebuild_live_module_map(module_name, x, y, save_name)`
   - `plan_route(target, x, y, map_path)`
   - `diagnose_movement_block(positions_xy, solo_mode)`
3. Verification en lecture seule sur `005EBO` et `103per` (installation KotOR 2 reelle).

## Prochaines etapes

1. Verifier la compatibilite directe avec `driver.sector_map.extract_from_installation` et `driver.sector_map.AreaSectorMap.plan_path`.
2. Tester un scenario E2E de deblocage spatial (stagnation + compagnon bloquant -> `toggle_solo`).
