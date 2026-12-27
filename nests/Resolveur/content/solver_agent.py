"""Agent superviseur Resolveur pour KotOR 2 autoplay."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
NEST_DIR = SCRIPT_DIR.parent
PROJECT_ROOT = NEST_DIR.parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.handoff import HandoffReport, list_incident_reports  # noqa: E402
from core.tactics_memory import TacticsMemory, _extract_tokens  # noqa: E402

try:
    from core.paths import SPECIALIST_NESTS
except ImportError:
    SPECIALIST_NESTS = (
        "Enigmes",
        "Regles-Jeu",
        "Equipement",
        "Navigation",
        "Dialogues-Quetes",
    )

# Nids que le Resolveur peut consulter : les 5 specialistes (savoir metier) + le Sondeur (ecran inconnu).
CONSULTABLE_NESTS = (*SPECIALIST_NESTS, "Sondeur")
# Meme motif d'escalade repete ce nombre de fois dans une session : le Resolveur doit avoir change de strategie.
MAX_REPEATS_BEFORE_HUMAN = 3

PROMPT_PATH = NEST_DIR / "documentation" / "prompt_mistral.md"
MAX_DIRECTIVE_LINES = 12


def _norm_tokens(tokens: list[str]) -> set[str]:
    """Tokens sans accents ni casse : « Écran » et « ecran » designent le meme motif."""
    import unicodedata

    out: set[str] = set()
    for tok in tokens:
        bare = "".join(ch for ch in unicodedata.normalize("NFKD", tok) if not unicodedata.combining(ch))
        out.add(bare.lower())
    return out


def _reasons_alike(tokens_a: list[str], tokens_b: list[str]) -> bool:
    """Deux motifs d'escalade se ressemblent s'ils partagent assez de mots significatifs."""
    set_a, set_b = _norm_tokens(tokens_a), _norm_tokens(tokens_b)
    if not set_a or not set_b:
        return set_a == set_b
    common = set_a & set_b
    return len(common) >= min(2, min(len(set_a), len(set_b)))


def motif_repetition(session_id: str, reason: str, module: str = "") -> tuple[int, bool]:
    """Renvoie (nombre d'escalades du Joueur de ce motif dans le meme module de la session, True si le Sondeur a deja ete essaye).

    Le quota de consultations se remet a zero a chaque nouvel incident ; sans ce comptage, un blocage
    non resolvable fait consulter le meme specialiste a l'infini. Filtrer par `module` (quand present)
    evite qu'une porte verrouillee dans 3 modules differents d'une campagne continue ne declenche un faux BLOCKED.
    """
    tokens = _extract_tokens(reason or "")
    mod_filter = (module or "").strip().lower()
    similar_ids: set[str] = set()
    count = 0
    try:
        for rep in list_incident_reports(session_id, "", from_nests={"Joueur"}):
            if rep.status != "ESCALATE":
                continue
            if mod_filter:
                rep_mod = str((rep.game_state or {}).get("module") or "").strip().lower()
                if rep_mod and rep_mod != mod_filter:
                    continue
            if not _reasons_alike(tokens, _extract_tokens(rep.reason or "")):
                continue
            count += 1
            if rep.incident_id:
                similar_ids.add(rep.incident_id)
        sondeur_tried = any(
            rep.incident_id in similar_ids
            for rep in list_incident_reports(session_id, "", from_nests={"Sondeur"})
        )
    except Exception:
        return 1, False
    return max(1, count), sondeur_tried


def _truncate_directive(text: str | None, max_lines: int = MAX_DIRECTIVE_LINES) -> str:
    if not text:
        return ""
    lines = [ln.rstrip() for ln in str(text).splitlines() if ln.strip()]
    return "\n".join(lines[:max_lines])


def _load_system_prompt() -> str:
    if PROMPT_PATH.is_file():
        return PROMPT_PATH.read_text(encoding="utf-8").strip()
    return (
        "Tu es le superviseur Resolveur pour KotOR 2. "
        "Retourne uniquement un JSON strict avec decision in ('consult_nest','resume_player','escalate_human')."
    )


def _get_field(report: HandoffReport | dict[str, Any] | None, name: str, default: Any = "") -> Any:
    if report is None:
        return default
    if isinstance(report, dict):
        return report.get(name, default)
    return getattr(report, name, default)


def _format_consulted_synthesis(consulted_reports: list[HandoffReport | dict[str, Any]]) -> str:
    if not consulted_reports:
        return "(aucun spécialiste consulté pour cet incident)"
    parts: list[str] = []
    for idx, rep in enumerate(consulted_reports, start=1):
        sender = _get_field(rep, "from_nest", "?")
        status = _get_field(rep, "status", "OK")
        summary = str(_get_field(rep, "summary_md", "")).strip()
        directive = str(_get_field(rep, "directive", "")).strip()
        body = summary or directive or "(pas de résumé)"
        parts.append(f"{idx}. [{sender} | {status}] : {body[:500]}")
    return "\n".join(parts)


def _load_hd_screenshot(screenshot_path: str) -> Any:
    if not screenshot_path:
        return None
    p = Path(screenshot_path)
    if not p.is_file():
        return None
    try:
        from PIL import Image

        return Image.open(p).convert("RGB")
    except Exception:
        return None


def _call_backend_json(
    backend: Any,
    system_prompt: str,
    user_prompt: str,
    image_path: str = "",
) -> dict[str, Any]:
    if not hasattr(backend, "chat_json"):
        raise TypeError("Le backend doit exposer une méthode chat_json(...).")
    valid_path = image_path if image_path and Path(image_path).is_file() else None
    res = backend.chat_json(
        system_prompt=system_prompt,
        user_text=user_prompt,
        image_path=valid_path,
        agent_name="Resolveur",
    )
    if isinstance(res, dict):
        return res
    return json.loads(str(res))


def run_solver_turn(
    backend: Any,
    input_report: HandoffReport | dict[str, Any],
    session_id: str = "default",
    next_seq: int = 1,
    consulted_reports: list[HandoffReport | dict[str, Any]] | None = None,
    max_consultations: int = 3,
    dry_run: bool = False,
    tactics_memory: TacticsMemory | None = None,
) -> HandoffReport:
    """Diagnostique un incident et décide CONSULT, RESUME (<=12 lignes) ou HUMAN_ESCALATE."""
    system_prompt = _load_system_prompt()
    consulted = list(consulted_reports or [])
    mem_store = tactics_memory or TacticsMemory()

    incident_id = str(_get_field(input_report, "incident_id", "") or f"{session_id}-inc-{next_seq:04d}")
    reason = str(_get_field(input_report, "reason", ""))
    summary_md = str(_get_field(input_report, "summary_md", ""))
    screenshot_path = str(_get_field(input_report, "screenshot_path", ""))
    game_state = dict(_get_field(input_report, "game_state", {}) or {})

    # Si telemetry_dev v3 expose deja tout le texte du dialogue/terminal, eviter un prefill Vision lourd
    has_v3_dlg_text = bool(
        game_state.get("dlg_active") is True
        and (game_state.get("dlg_text") or game_state.get("dlg_replies"))
    )
    active_image_path = "" if (dry_run or has_v3_dlg_text) else screenshot_path
    remaining_consults = max(0, int(max_consultations) - len(consulted))
    synthesis = _format_consulted_synthesis(consulted)

    input_data = dict(_get_field(input_report, "data", {}) or {})
    input_from = str(_get_field(input_report, "from_nest", "") or "")
    # Retour d'un specialiste ou du Sondeur : restaurer le motif, le resume et le contexte de l'escalade d'origine du Joueur
    # pour que TacticsMemory, motif_repetition et le prompt restent indexes sur le vrai blocage.
    sondeur_knowledge = ""
    if input_from == "Sondeur":
        sondeur_knowledge = str(_get_field(input_report, "directive", "") or "").strip()
    if input_from in CONSULTABLE_NESTS:
        try:
            origin = next(
                (
                    rep
                    for rep in list_incident_reports(session_id, incident_id, from_nests={"Joueur"})
                    if rep.status == "ESCALATE"
                ),
                None,
            )
        except Exception:
            origin = None
        if origin is not None:
            reason = origin.reason or reason
            summary_md = origin.summary_md or summary_md
            input_data = dict(origin.data or {}) or input_data
            if not game_state.get("module") and (origin.game_state or {}).get("module"):
                game_state["module"] = (origin.game_state or {})["module"]

    cur_module = str(game_state.get("module") or "")
    past_tactics = mem_store.query_similar(cur_module, reason, summary_md=summary_md, limit=3)
    tactics_block = TacticsMemory.format_for_prompt(past_tactics)

    v3_dlg_section = ""
    if has_v3_dlg_text:
        replies_fmt = "\n".join(
            f"  {idx}. {txt}" for idx, txt in enumerate(game_state.get("dlg_replies") or [], start=1)
        )
        v3_dlg_section = (
            f"DIALOGUE / TERMINAL ACTIF (telemetry_dev v3, locuteur={game_state.get('dlg_speaker') or 'terminal'}) :\n"
            f"Texte : {game_state.get('dlg_text') or ''}\n"
            f"Options :\n{replies_fmt or '  (aucun choix numéroté)'}"
        )

    ui_mode = str(input_data.get("ui_mode") or "")
    screen_unknown = (
        not sondeur_knowledge
        and ui_mode != "HUD_INGAME"
        and (
            input_data.get("screen_known") is False
            or str(_get_field(input_report, "to_nest", "") or "") == "Sondeur"
        )
    )
    repeats, sondeur_tried = motif_repetition(session_id, reason, module=cur_module)
    if sondeur_knowledge:
        repeats = max(1, repeats - 1)

    prompt_parts = [
        f"INCIDENT : {incident_id} | CONSULTATIONS EFFECTUÉES : {len(consulted)}/{max_consultations} (restantes={remaining_consults})",
        f"RAISON D'ESCALADE : {reason}",
        f"RÉSUMÉ JOUEUR :\n{summary_md}" if summary_md else "RÉSUMÉ JOUEUR : (vide)",
        f"GAME_STATE :\n{json.dumps(game_state, ensure_ascii=False)}",
    ]
    if v3_dlg_section:
        prompt_parts.append(v3_dlg_section)
    if ui_mode:
        prompt_parts.append(f"MODE D'INTERFACE : {ui_mode}")
    if screen_unknown:
        prompt_parts.append(
            "ÉCRAN INCONNU : le menu affiché n'a jamais été élucidé (aucune commande connue). "
            "Un spécialiste ne peut pas t'aider sur ce point : demande `consult_nest` avec `nest: Sondeur`."
        )
    if repeats >= 2:
        rule = (
            " Change de stratégie, ne refais pas ce qui a déjà échoué."
            if repeats < MAX_REPEATS_BEFORE_HUMAN
            else f" Limite atteinte ({MAX_REPEATS_BEFORE_HUMAN}) : toute nouvelle consultation autre que le Sondeur sera refusée et la session sera arrêtée pour intervention humaine."
        )
        tried = " Le Sondeur a déjà été consulté sur ce motif." if sondeur_tried else ""
        prompt_parts.append(f"MOTIF D'ESCALADE déjà vu {repeats} fois dans cette session.{tried}{rule}")
    prompt_parts.extend(
        [
            f"MÉMOIRE TACTIQUE VALIDÉE :\n{tactics_block}",
            f"RAPPORTS SPÉCIALISTES REÇUS :\n{synthesis}",
            f"CAPTURE HD : {screenshot_path if (screenshot_path and not has_v3_dlg_text) else '(texte moteur suffisant / aucune)'}",
            "Retourne uniquement le JSON strict attendu.",
        ]
    )
    user_prompt = "\n\n".join(prompt_parts)

    try:
        decision_payload = _call_backend_json(backend, system_prompt, user_prompt, image_path=active_image_path)
    except Exception as exc:
        fallback_dir = "Observer l'ecran et reprendre prudemment (erreur transitoire du backend Resolveur)."
        if sondeur_knowledge:
            fallback_dir = _truncate_directive(sondeur_knowledge, MAX_DIRECTIVE_LINES)
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Resolveur",
            to_nest="Joueur",
            incident_id=incident_id,
            status="RESUME",
            directive=fallback_dir,
            directive_ttl_steps=2,
            summary_md=f"Repli apres erreur backend Resolveur : {exc}",
            game_state=game_state,
        )
    decision = str(decision_payload.get("decision") or "resume_player").strip().lower()
    thought = str(decision_payload.get("thought") or "").strip()
    forced_note = ""
    nest = str(decision_payload.get("nest") or "").strip()
    if repeats >= MAX_REPEATS_BEFORE_HUMAN:
        # Meme motif pour la 3e fois : on ne laisse pas repartir la boucle vers le meme specialiste.
        if nest != "Sondeur" and not sondeur_tried and screen_unknown:
            nest = "Sondeur"
            decision_payload["nest"] = "Sondeur"
            decision_payload["question"] = decision_payload.get("question") or reason
            forced_note = "Motif répété : consultation du Sondeur imposée (écran inconnu jamais élucidé)."
        elif nest != "Sondeur":
            decision = "escalate_human"
            forced_note = (
                f"Même motif d'escalade pour la {repeats}e fois : les consultations n'ont pas résolu le blocage, "
                "arrêt pour intervention humaine."
            )

    # 1. Consultation d'un spécialiste ou du Sondeur
    if decision == "consult_nest":
        if len(consulted) < int(max_consultations) and nest in CONSULTABLE_NESTS:
            question = str(decision_payload.get("question") or f"Analyser l'incident : {reason}").strip()
            c_reason = str(decision_payload.get("reason") or reason or thought).strip()
            if nest == "Sondeur":
                # Le Sondeur explore l'ecran courant : sa question est l'objectif a atteindre, pas une question de savoir.
                question = str(decision_payload.get("objective") or reason or "Comprendre l'écran affiché et comment agir dessus au clavier.").strip()
            return HandoffReport(
                session_id=session_id,
                seq=next_seq,
                from_nest="Resolveur",
                to_nest=nest,
                incident_id=incident_id,
                status="CONSULT",
                question=question,
                reason=c_reason,
                game_state=game_state,
                screenshot_path=screenshot_path,
                summary_md=(f"{forced_note} " if forced_note else "") + (thought or f"Consultation de {nest} pour l'incident {incident_id}."),
            )
        # Fallback propre si max_consultations atteint ou nid inconnu -> resume_player
        fallback_lines = [
            f"Limite de consultations atteinte ({len(consulted)}/{max_consultations}) ou nid invalide ({nest!r}).",
            "Reprendre prudemment avec la dernière stratégie connue.",
        ]
        if consulted:
            last_sum = str(_get_field(consulted[-1], "summary_md", "")).strip()
            if last_sum:
                fallback_lines.append(last_sum[:240])
        directive = _truncate_directive("\n".join(fallback_lines), MAX_DIRECTIVE_LINES)
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Resolveur",
            to_nest="Joueur",
            incident_id=incident_id,
            status="RESUME",
            directive=directive,
            directive_ttl_steps=4,
            summary_md=f"Repli resume_player (quota consultations={len(consulted)}/{max_consultations}). {thought}".strip(),
            game_state=game_state,
        )

    # 2. Arrêt / escalade humaine
    if decision == "escalate_human":
        summary = str(forced_note or decision_payload.get("summary") or thought or reason or "Intervention humaine requise.").strip()
        return HandoffReport(
            session_id=session_id,
            seq=next_seq,
            from_nest="Resolveur",
            to_nest="Organisateur",
            incident_id=incident_id,
            status="BLOCKED",
            reason=summary,
            summary_md=summary,
            screenshot_path=screenshot_path,
            game_state=game_state,
        )

    # 3. Reprise du Joueur (resume_player ou défaut)
    raw_directive = str(
        decision_payload.get("directive")
        or decision_payload.get("summary")
        or thought
        or "Observer l'écran et reprendre prudemment."
    )
    directive = _truncate_directive(raw_directive, MAX_DIRECTIVE_LINES)
    if sondeur_knowledge and not all(
        ln.strip() in directive for ln in sondeur_knowledge.splitlines() if ln.strip()
    ):
        # Les conclusions du Sondeur doivent parvenir au Joueur : elles passent en tete de la directive.
        known_lines = [ln for ln in sondeur_knowledge.splitlines() if ln.strip()][:6]
        directive = _truncate_directive("\n".join([*known_lines, "Marche à suivre :", directive]), MAX_DIRECTIVE_LINES)
    try:
        ttl = max(1, int(decision_payload.get("directive_ttl_steps", 4)))
    except (TypeError, ValueError):
        ttl = 4
    summary_out = str(decision_payload.get("summary") or thought or "Directive émise pour le Joueur.").strip()

    # Memoriser les directives validees par au moins une consultation de specialiste (hors dry_run sans module)
    if consulted and (not dry_run or cur_module):
        specs_used = [str(_get_field(r, "from_nest", "")) for r in consulted if _get_field(r, "from_nest", "")]
        try:
            mem_store.record_resolution(
                module=cur_module or "global",
                reason=reason,
                directive=directive,
                specialists=specs_used,
                incident_id=incident_id,
            )
        except Exception:
            pass

    return HandoffReport(
        session_id=session_id,
        seq=next_seq,
        from_nest="Resolveur",
        to_nest="Joueur",
        incident_id=incident_id,
        status="RESUME",
        directive=directive,
        directive_ttl_steps=ttl,
        summary_md=summary_out,
        game_state=game_state,
    )
