# Plan — Resolveur

1. Valider en session live l'orientation vers le `Sondeur` (incident `ÉCRAN INCONNU` → `CONSULT Sondeur` → directive intégrant ses conclusions) et la borne anti-boucle (3 escalades de même motif → `BLOCKED`).
2. Régler `MAX_REPEATS_BEFORE_HUMAN` (3) et la similarité des motifs (`_reasons_alike`) sur les raisons d'escalade réelles des sessions.
3. Valider une chaîne complète d'escalade et reprise en session live (volonté non cochée d'`intent.md`).
4. Valider les cas dry-run `consult_nest`, `resume_player` et le repli `max_consultations` (tâche ponctuelle d'`intent.md`).
