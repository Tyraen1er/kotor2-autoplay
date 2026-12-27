# Definition

Orchestrer et superviser l'architecture multi-nids KotOR 2 Autoplay (Mistral local sur Basalt), l'exclusion mutuelle RAM/VRAM, les relais sequentiels entre agents et la gouvernance globale du depot.

## Lasting features

- [x] Architecture multi-nids autonome (9 nids Mistral d'execution : Organisateur, Joueur, Resolveur, Sondeur, Enigmes, Regles-Jeu, Equipement, Navigation, Dialogues-Quetes) completee sur le canevas Trieste par 2 nids d'ingenierie dedies (`Pilote-Moteur` et `Observabilite-Logs`).
- [x] Un seul agent Mistral actif a la fois (verrou exclusif `active_mistral_agent.lock` et sous-processus Python separes) avec budget RAM/VRAM Basalt plafonne.
- [x] Passage de relais sequentiel par rapports fichiers texte Markdown (`kotor2-relay/v1`) reveillant l'agent suivant apres arret du precedent.
- [x] Mise en arret de `Joueur` sur difficulte ou blocage avec escalade vers `Resolveur`, puis consultation a tour de role des nids specialises a contexte isole dotes de leurs outils `pykotor`.
- [x] Sauvegardes nommees regulieres et non ecrasees (slots `000100+` directement chargeables dans KotOR 2, creees a chaque chargement de lieu hors chargement de sauvegarde et par intervalle sur).
- [x] Creation de personnage autonome de bout en bout (plan de build 30 pts via `Regles-Jeu`, saisie du nom via `type_text` et pilotage `Nouvelle partie` -> entree en jeu).
- [x] Telemetrie moteur `telemetry_dev` v3 etendue aux dialogues actifs (`dlg_*`) et aux compagnons d'equipe (`party*`) via `Patch-Binaire` (`D20_Overhaul_KotOR_2`) et exploitee par le driver et les agents.
- [x] Exploitation complete de `telemetry_dev` v3 et endurance de campagne : avancement dialogue 0-LLM (`dlg_reply_count=0`), terminaux en texte pur, tactique/deblocage compagnons et reprise sur Game Over, carte dynamique fusionnee avec suivi d'exploration, memoire episodique de tactiques validees et mode continu `--continuous`.
- [x] Arret propre d'urgence global par clavier (`F12` ou `Pause/Attn`, surveille en continu par le pilote `:8081` meme sous focus DirectInput) bloquant immediatement toute injection souris/clavier et arretant proprement la session (`logs/runtime/stop.request`).

## Working rules

- `Organisateur` supervise l'organisation globale du projet et detient les droits de creation, edition et suppression sur tous les nids.
- Les campagnes autonomes ciblent l'installation locale `D20-Overhaul` active (`TSLRCM 1.8.6` + `K2CP` + `D20-Overhaul`, detectee par `Regles-Jeu::detect_active_ruleset()`).
- Pour economiser les tokens, deleguer les lectures/rapports et editions de fichiers en parallele aux sous-agents Neon ou Helium lorsque c'est pertinent.
- Conserver les sauvegardes utilisateur (`000000`..`000008`) en lecture seule stricte ; cantonner toute ecriture de test au slot jetable `000099 - TEST_AUTO`.

## One-off tasks
