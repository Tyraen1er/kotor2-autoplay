"""Détecteur déterministe de blocage (8 conditions) pour nests/Joueur."""

from __future__ import annotations

import math
import re
import sys
import unicodedata
from typing import Any

sys.dont_write_bytecode = True


def _strip_accents_lower(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()


def classify_lock_feedback(text: str) -> str:
    """Classe un texte de feedback_log : 'unlocked', 'locked', ou '' (neutre).

    Distingue explicitement 'Porte deverrouillee' / 'non verrouillee' d'un verrou actif
    et reconnait 'echec du deverrouillage' comme toujours verrouille.
    """
    low = _strip_accents_lower(text)
    if not low:
        return ""
    if any(
        kw in low
        for kw in (
            "echec du deverrouillage",
            "impossible de deverrouiller",
            "n'a pas reussi a deverrouiller",
            "failed to unlock",
            "fail to unlock",
            "unable to unlock",
        )
    ):
        return "locked"
    if any(
        kw in low
        for kw in (
            "deverrouill",
            "non verrouill",
            "unlocked",
            "not locked",
        )
    ):
        return "unlocked"
    if any(kw in low for kw in ("verrouill", "locked")):
        return "locked"
    return ""

MAX_CONSECUTIVE_ERRORS = 2
_MODAL_KEYWORDS = ("verrouill", "niveau", "level", "terminal", "code")
_DR_BURST_RE = re.compile(r"\[(?:RD|R[ÉE]S)\]", re.IGNORECASE)
_MOVE_ACTION_NAMES = {"navigate", "advance_scan", "move"}
_MOVE_KEYS = {"w", "a", "s", "d", "up", "down", "left", "right"}


def _to_lines(raw: list[str] | str | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return [str(ln).strip() for ln in raw if str(ln).strip()]


def _action_is_movement(entry: Any) -> bool:
    if isinstance(entry, str):
        low = entry.lower()
        return any(name in low for name in _MOVE_ACTION_NAMES) or any(
            f"press {k}" in low for k in _MOVE_KEYS
        )
    if isinstance(entry, dict):
        act = str(entry.get("action", "")).lower()
        if act in _MOVE_ACTION_NAMES:
            return True
        if act == "press":
            args = entry.get("args") or {}
            return str(args.get("key", "")).lower() in _MOVE_KEYS
    return False


class StuckDetector:
    """Évalue les conditions d'escalade du Joueur vers le Resolveur / Sondeur."""

    def __init__(self) -> None:
        self._pos_history: list[tuple[float, float]] = []
        self._visual_stagnation_streak: int = 0
        self._target_hp_history: list[int | None] = []
        self._last_target_sig: tuple[Any, Any] | None = None
        self._last_module: str | None = None

    def reset(self) -> None:
        self._pos_history.clear()
        self._visual_stagnation_streak = 0
        self._target_hp_history.clear()
        self._last_target_sig = None
        self._last_module = None

    @staticmethod
    def _result(
        trigger: str,
        severity: str,
        reason: str,
        suggested_nest: str,
    ) -> dict[str, str]:
        return {
            "trigger": trigger,
            "severity": severity,
            "reason": reason,
            "suggested_nest": suggested_nest,
        }

    def evaluate(
        self,
        gs: dict[str, Any] | None,
        screen_diff_pct: float | None,
        action_history: list[Any] | None,
        feedback_lines: list[str] | str | None,
        combat_lines: list[str] | str | None,
        ui_mode: str,
        error_count: int = 0,
        expected_module: str | None = None,
        target_hp_history: list[int | None] | None = None,
        grace_active: bool = False,
        screen_known: bool | None = None,
        *,
        action_error_count: int | None = None,
        llm_error_count: int | None = None,
    ) -> dict[str, str] | None:
        state = gs or {}
        actions = list(action_history or [])
        fb_lines = _to_lines(feedback_lines)
        cb_lines = _to_lines(combat_lines)
        mode = (ui_mode or "").strip().upper()

        # 0. PARTY_WIPED (Game Over : leader et compagnons a 0 PV ou message de decimation) -> Equipement / Resolveur
        fb_joined_early = "\n".join(fb_lines).lower()
        hp_val = state.get("hp")
        max_hp_val = state.get("max_hp")
        party_members = state.get("party_members") or []
        leader_dead = (
            hp_val is not None
            and max_hp_val is not None
            and float(max_hp_val) > 0
            and float(hp_val) <= 0
        )
        all_party_dead = all(float(m.get("hp") or 0) <= 0 for m in party_members if isinstance(m, dict))
        if (leader_dead and all_party_dead) or any(
            kw in fb_joined_early for kw in ("groupe a été décimé", "groupe a ete decime", "party has been killed")
        ):
            return self._result(
                "PARTY_WIPED",
                "critical",
                "Équipe décimée (Game Over détecté) : rechargement de sauvegarde et révision tactique requis.",
                "Equipement",
            )

        # 7. CONSECUTIVE_ERRORS (>= MAX_CONSECUTIVE_ERRORS) : erreurs pilote ou erreurs LLM -> Resolveur
        act_errs = int(action_error_count if action_error_count is not None else (error_count or 0))
        llm_errs = int(llm_error_count or 0)
        eff_errs = max(int(error_count or 0), act_errs, llm_errs)
        if eff_errs >= MAX_CONSECUTIVE_ERRORS:
            kind_label = (
                f"{act_errs} échecs d'action pilote consécutifs"
                if act_errs >= MAX_CONSECUTIVE_ERRORS
                else (
                    f"{llm_errs} erreurs LLM consécutives"
                    if llm_errs >= MAX_CONSECUTIVE_ERRORS
                    else f"{eff_errs} erreurs consécutives"
                )
            )
            return self._result(
                "CONSECUTIVE_ERRORS",
                "high",
                f"{kind_label} détectés dans la boucle Joueur.",
                "Resolveur",
            )

        # 1. MODULE_CHANGED -> Navigation
        cur_mod = str(state.get("module") or "").strip().lower()
        if cur_mod:
            exp_mod = (expected_module or self._last_module or "").strip().lower()
            if exp_mod and cur_mod != exp_mod:
                self._last_module = cur_mod
                self._pos_history.clear()
                self._target_hp_history.clear()
                if not grace_active:
                    return self._result(
                        "MODULE_CHANGED",
                        "high",
                        f"Changement de module détecté ({exp_mod} -> {cur_mod}).",
                        "Navigation",
                    )
            self._last_module = cur_mod

        # 2. DIALOGUE_DETECTED -> Dialogues-Quetes
        if (mode in ("DIALOGUE_OR_CUTSCENE", "DIALOGUE") or bool(state.get("dlg_active"))) and not grace_active:
            return self._result(
                "DIALOGUE_DETECTED",
                "medium",
                "Mode dialogue ou cinématique détecté (dlg_active / letterbox / HUD masqué).",
                "Dialogues-Quetes",
            )

        # 2b. ECRAN HORS PARTIE -> Sondeur ou Resolveur
        if mode in ("CHARGEN", "UNKNOWN_SCREEN") and not grace_active and screen_known is not True:
            return self._result(
                "UNKNOWN_SCREEN",
                "high",
                "Écran hors partie sans télémétrie, non reconnu par la mémoire d'interface : commandes à élucider.",
                "Sondeur",
            )
        if mode == "MAIN_MENU" and state.get("ingame") is not True and state.get("in_game") is not True:
            return self._result(
                "CHARGEN_OR_MAIN_MENU",
                "high",
                "Menu principal détecté : lancement ou reprise de partie requis.",
                "Regles-Jeu",
            )

        # 3. SPATIAL_STAGNATION_OR_OSCILLATION (< 0.45 m sur 3 mouvements ou rayon < 1.2 m sur 4 pas) -> Navigation
        x = state.get("x")
        y = state.get("y")
        if x is not None and y is not None and state.get("leader_valid", True):
            pos = (float(x), float(y))
            if not actions or _action_is_movement(actions[-1]):
                self._pos_history.append(pos)
            elif not self._pos_history:
                self._pos_history.append(pos)
            self._pos_history = self._pos_history[-12:]

            if len(self._pos_history) >= 3:
                last3 = self._pos_history[-3:]
                net3 = math.hypot(last3[-1][0] - last3[0][0], last3[-1][1] - last3[0][1])
                step_sum3 = sum(
                    math.hypot(last3[i][0] - last3[i - 1][0], last3[i][1] - last3[i - 1][1])
                    for i in range(1, len(last3))
                )
                if not grace_active and len(actions) >= 3 and net3 < 0.45 and step_sum3 < 0.45:
                    return self._result(
                        "SPATIAL_STAGNATION_OR_OSCILLATION",
                        "medium",
                        f"Stagnation spatiale : déplacement {step_sum3:.2f} m (< 0.45 m) sur 3 mouvements.",
                        "Navigation",
                    )

            if len(self._pos_history) >= 4:
                last4 = self._pos_history[-4:]
                cx = sum(p[0] for p in last4) / 4.0
                cy = sum(p[1] for p in last4) / 4.0
                radius = max(math.hypot(p[0] - cx, p[1] - cy) for p in last4)
                if not grace_active and radius < 1.2:
                    return self._result(
                        "SPATIAL_STAGNATION_OR_OSCILLATION",
                        "medium",
                        f"Oscillation spatiale : rayon {radius:.2f} m (< 1.2 m) sur 4 pas.",
                        "Navigation",
                    )

        # 4. VISUAL_STAGNATION (screen_diff < 0.9% x2 consécutifs) -> Resolveur
        if screen_diff_pct is not None:
            if float(screen_diff_pct) < 0.9:
                self._visual_stagnation_streak += 1
            else:
                self._visual_stagnation_streak = 0
            if self._visual_stagnation_streak >= 2 and not grace_active:
                return self._result(
                    "VISUAL_STAGNATION",
                    "medium",
                    f"Stagnation visuelle x{self._visual_stagnation_streak} (diff={float(screen_diff_pct):.2f}% < 0.9%).",
                    "Resolveur",
                )

        # 5. COMBAT_CRISIS (en combat actif uniquement : PV < 25% ou 3 rounds sans baisse PV cible ou rafale [RD/RÉS])
        hp = state.get("hp")
        max_hp = state.get("max_hp")
        if state.get("combat") and hp is not None and max_hp is not None and float(max_hp) > 0 and not grace_active:
            ratio = float(hp) / float(max_hp)
            if ratio < 0.25:
                return self._result(
                    "COMBAT_CRISIS",
                    "high",
                    f"PV critiques : {hp}/{max_hp} ({ratio * 100:.0f}% < 25%).",
                    "Regles-Jeu",
                )

        if state.get("combat") and not grace_active:
            for comp in party_members:
                if not isinstance(comp, dict):
                    continue
                chp = comp.get("hp")
                cmax = comp.get("max_hp")
                if chp is not None and cmax is not None and float(cmax) > 0 and 0 < float(chp):
                    cratio = float(chp) / float(cmax)
                    if cratio < 0.20:
                        cname = comp.get("name") or f"party{comp.get('slot', '')}"
                        return self._result(
                            "COMBAT_CRISIS",
                            "medium",
                            f"PV critiques compagnon {cname} : {chp}/{cmax} ({cratio * 100:.0f}% < 20%).",
                            "Regles-Jeu",
                        )

        dr_hits = sum(1 for ln in cb_lines if _DR_BURST_RE.search(ln))
        if state.get("combat") and dr_hits >= 2 and not grace_active:
            return self._result(
                "COMBAT_CRISIS",
                "medium",
                f"Rafale de réduction/résistance de dégâts ([RD/RÉS] x{dr_hits}) dans combat_log.txt.",
                "Equipement",
            )

        if target_hp_history is not None:
            th_hist = [v for v in target_hp_history if v is not None]
        else:
            if not state.get("combat") or not state.get("target_valid") or state.get("target_hp") is None:
                self._target_hp_history.clear()
                self._last_target_sig = None
            else:
                cur_sig = (state.get("target_name"), state.get("target_id"))
                if self._last_target_sig is not None and cur_sig != self._last_target_sig:
                    self._target_hp_history.clear()
                self._last_target_sig = cur_sig
                self._target_hp_history.append(int(state["target_hp"]))
                self._target_hp_history = self._target_hp_history[-8:]
            th_hist = [v for v in self._target_hp_history if v is not None]

        if state.get("combat") and len(th_hist) >= 3 and not grace_active:
            last3_hp = th_hist[-3:]
            if min(last3_hp) >= last3_hp[0] and last3_hp[0] > 0:
                return self._result(
                    "COMBAT_CRISIS",
                    "medium",
                    f"Aucune baisse de PV cible sur 3 rounds ({last3_hp}).",
                    "Regles-Jeu",
                )

        # 6. MODAL_OR_LEVELUP_OR_LOCKED -> Enigmes / Regles-Jeu / Resolveur
        if grace_active:
            return None
        fb_joined = "\n".join(fb_lines).lower()
        if any(kw in fb_joined for kw in ("terminal", "code")):
            return self._result(
                "MODAL_OR_LEVELUP_OR_LOCKED",
                "medium",
                "Interaction terminal/code détectée dans feedback_log.txt.",
                "Enigmes",
            )
        if classify_lock_feedback(fb_joined) == "locked":
            return self._result(
                "MODAL_OR_LEVELUP_OR_LOCKED",
                "medium",
                "Objet ou porte verrouillé(e) détecté(e) dans feedback_log.txt.",
                "Enigmes",
            )
        if any(kw in fb_joined for kw in ("niveau", "level")):
            return self._result(
                "MODAL_OR_LEVELUP_OR_LOCKED",
                "medium",
                "Montée de niveau détectée dans feedback_log.txt.",
                "Regles-Jeu",
            )
        if mode == "MODAL_GUI" and screen_known is False:
            return self._result(
                "UNKNOWN_SCREEN",
                "medium",
                "Interface modale jamais élucidée (absente de la mémoire d'interface) : commandes à découvrir.",
                "Sondeur",
            )
        if mode == "MODAL_GUI":
            return self._result(
                "MODAL_OR_LEVELUP_OR_LOCKED",
                "medium",
                "Interface modale inattendue (MODAL_GUI) détectée.",
                "Resolveur",
            )

        return None
