# Definition

Superviser les journaux de sessions (JSONL, rapports de relais, captures), auditer et assainir les memoires auto-apprises (UIKnowledge, TacticsMemory), assurer la rotation des logs et fournir le tableau de bord visuel Trieste.

## Lasting features

- [x] Outil CLI d'audit et de rotation des journaux (`nests/Observabilite-Logs/content/log_maintenance.py`) distinguant les sessions live reelles des artefacts de tests unitaires et verifiant la sante de `ui_knowledge.json` et `tactics_memory.json`.
- [x] Application web Trieste sans serveur (`nests/Observabilite-Logs/app/index.html` + action `prune_logs.mjs`) permettant d'inspecter en un clic les campagnes, creations de personnage, sondes, sauvegardes auto, captures d'escalade et memoires Mistral.

## Working rules

- Ne jamais supprimer automatiquement une session live recente sans conserver au moins les 10 dernieres sessions live (`--keep-live 10`).
- Lors d'un changement d'algorithme de signature dans `core/ui_knowledge.py`, purger `logs/runtime/ui_knowledge.json` pour eviter les collisions avec d'anciennes signatures.
- Sur GPU 10 Go avec Basalt (`prompt-cache: 8`, `vram-reserve-mib: 1024`), un appel Vision de 120-135 s au premier pas apres un relais inter-nids (recalcul du prefill apres eviction du cache par les autres agents) ainsi qu'une VRAM autour de 8.9-9.2 / 10.2 Go sont le comportement physique normal et ne doivent pas etre classes comme anomalies.
- Executer tout script Python avec `-B` (`sys.dont_write_bytecode = True`).

## One-off tasks
