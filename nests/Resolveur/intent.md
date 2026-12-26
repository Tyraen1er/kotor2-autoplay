# Definition

Superviseur Mistral reveille a chaque arret du Joueur pour diagnostiquer le blocage en HD, consulter les nids specialises a tour de role et emettre une directive tactique.

## Lasting features

- [x] Diagnostiquer les escalades du Joueur avec lecture du rapport et de la capture HD 1024x768
- [x] Router les consultations vers les 5 nids specialises (Enigmes, Regles-Jeu, Equipement, Navigation, Dialogues-Quetes) et vers le Sondeur quand l'ecran est inconnu
- [x] Compter les escalades de meme motif dans une session : au 3e, orienter vers le Sondeur si l'ecran est inconnu, sinon arreter pour intervention humaine
- [x] Synthetiser les avis des specialistes en directive concise (<= 12 lignes) pour le Joueur
- [ ] Valider une chaine complete d'escalade et reprise en session live

## Working rules

- Ne jamais depasser max_consultations (3 par defaut) pour un meme incident_id
- Toujours tronquer la directive retournee au Joueur a 12 lignes maximum
- Ne consulter qu'un nid appartenant a SPECIALIST_NESTS, ou le Sondeur devant un ecran inconnu
- Retourner une decision escalate_human si le blocage requiert une intervention humaine
- Utiliser une capture HD 1024x768 sans reduction a 512px lors du diagnostic

## One-off tasks

- Valider les cas dry-run consult_nest, resume_player et fallback max_consultations
