"""Contrats des cinq experts métier et du Sondeur."""
import json

from core.campaign import short
from core.handoff import HandoffReport
from core.paths import NESTS_DIR, SPECIALIST_NESTS

CONSULTABLE = (*SPECIALIST_NESTS, "Sondeur")
FIELDS = {
    "Navigation": ("x", "y", "yaw_deg", "camera_yaw_deg", "solo", "party_count", "target_name",
                   "target_x", "target_y", "party_members"),
    "Enigmes": ("target_name", "dlg_text", "dlg_replies"),
    "Dialogues-Quetes": ("dlg_speaker", "dlg_text", "dlg_replies", "quest_revision"),
    "Regles-Jeu": ("combat", "hp", "max_hp", "fp", "max_fp", "target_name", "target_hp"),
    "Equipement": ("party_members", "hp", "max_hp"),
}

SCOPE = """
Traite uniquement la question de ton domaine. Si elle relève d'un autre nid, réponds immédiatement
{"status":"OUT_OF_SCOPE","reason":"limite précise","suggested_nest":"nom","question":"question métier autonome"}.
Destinations possibles : Navigation, Enigmes, Regles-Jeu, Equipement, Dialogues-Quetes, Sondeur.
Laisse suggested_nest vide si le Résolveur doit reformuler. Une donnée absente dans ton domaine
demande une vérification ou une réponse incertaine. Ne la transforme pas en résultat positif.
"""


def guide(name):
    if name not in CONSULTABLE:
        raise ValueError(f"Nid non consultable {name}")
    path = NESTS_DIR / name / "documentation" / "expertise.md"
    return "\n\n" + path.read_text(encoding="utf-8").strip() + "\n" + SCOPE


def facts(name, gs):
    fields = ("module", "fresh", *FIELDS.get(name, ()))
    return {k: gs[k] for k in fields if gs.get(k) is not None}


def compact(value, limit=5000):
    """Le rapport conserve la sortie complète. Borner seulement la copie dans le contexte."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + "\n[Extrait incomplet. Précise la requête avant de conclure.]"


def declined(payload):
    return str(payload.get("status", "")).strip().upper() == "OUT_OF_SCOPE"


def refusal(name, payload, request, session_id, seq):
    dest = short(payload.get("suggested_nest"), 40)
    if dest not in CONSULTABLE or dest == name:
        dest = ""
    why = short(payload.get("reason") or payload.get("diagnosis"), 220) or "Question hors de mon domaine"
    question = short(payload.get("question") or request.question, 420)
    return HandoffReport(
        session_id=session_id, seq=seq, from_nest=name, to_nest="Resolveur", status="OUT_OF_SCOPE",
        incident_id=request.incident_id, reason=why, question=question,
        summary_md=f"{name} hors périmètre. {why}. Orientation suggérée {dest or 'à décider'}",
        game_state=request.game_state, screenshot_path=request.screenshot_path,
        data={"suggested_nest": dest, "ui_mode": request.data.get("ui_mode", "")},
    )


def allowed(name, mode, visited):
    return (name in CONSULTABLE and name not in visited
            and (name != "Sondeur" or mode in ("MODAL_GUI", "CHARGEN", "MAIN_MENU", "UNKNOWN_SCREEN")))


def consultation(origin, name, question, session_id, seq, *, visual=False, redirected_by=""):
    """Garder la demande autonome. Le Résolveur retrouve son propre contexte par incident_id."""
    return HandoffReport(
        session_id=session_id, seq=seq, from_nest="Resolveur", to_nest=name, status="CONSULT",
        incident_id=origin.incident_id, question=short(question, 420),
        game_state=origin.game_state if name == "Sondeur" else facts(name, origin.game_state),
        screenshot_path=origin.screenshot_path if visual else "",
        summary_md=short(question, 420),
        data={"ui_mode": origin.data.get("ui_mode", ""), "needs_image": visual, "redirected_by": redirected_by,
              **({"navigation": origin.data["navigation"]}
                 if name == "Navigation" and origin.data.get("navigation") else {})},
    )


def redirect(incoming, origin, visited, remaining, session_id, seq):
    """Une réorientation passe toujours par le Résolveur et consomme le même quota."""
    if incoming.status != "OUT_OF_SCOPE" or remaining <= 0 or not incoming.question:
        return None
    dest = incoming.data.get("suggested_nest")
    if not allowed(dest, origin.data.get("ui_mode"), visited | {incoming.from_nest}):
        return None
    return consultation(origin, dest, incoming.question, session_id, seq, redirected_by=incoming.from_nest)
