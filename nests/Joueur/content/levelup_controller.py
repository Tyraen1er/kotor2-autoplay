"""Controleur autonome de montee de niveau KotOR 2 (UI 1024x768).

Charge le plan depuis Regles-Jeu::plan_levelup_choices et pilote les ecrans
(attribut si niveau % 4 == 0, competences, dons, pouvoirs, confirmation) via
clicks, do_scroll, press et wait jusqu'au retour HUD_INGAME ou done.
"""

from __future__ import annotations

import inspect
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
NEST_DIR = SCRIPT_DIR.parent
PROJECT_ROOT = NEST_DIR.parents[1]
for _p in (str(PROJECT_ROOT), str(SCRIPT_DIR), str(PROJECT_ROOT / "driver")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.basalt_manager import encode_pil_image_b64  # noqa: E402
from core.specialist_runner import load_nest_module  # noqa: E402

LEVELUP_SYSTEM_PROMPT = """Tu es le controleur de montee de niveau KotOR 2 (fenetre 1024x768).
Tu recois le plan de build (attribut prioritaire si niveau multiple de 4, competences, dons, pouvoirs) et l'etat/capture HD courant.
Retourne UNIQUEMENT un objet JSON strict :
{
  "step": "levelup_open|attributes|skills|feats|powers|confirm|hud_ingame",
  "thought": "raisonnement court",
  "actions": [
    {"action": "click", "args": {"x": 512, "y": 384}},
    {"action": "scroll", "args": {"clicks": -3, "x": 300, "y": 320}},
    {"action": "press", "args": {"key": "enter"}},
    {"action": "wait", "args": {"seconds": 1.0}},
    {"action": "done", "args": {"summary": "Montee de niveau terminee"}}
  ]
}
Regles :
1. Propose 1 a 3 actions precises par tour.
2. Utilise {"action": "scroll", "args": {"clicks": -3, "x": ..., "y": ...}} pour faire defiler les listes de dons ou pouvoirs au-dela de 6 lignes.
3. Des que ui_mode == HUD_INGAME apres validation, retourne immediatement {"action": "done", ...}.
"""


def get_levelup_plan(
    archetype: str = "sentinel_balanced",
    current_level: int = 2,
    ruleset: str = "auto",
) -> dict[str, Any]:
    rules_mod = load_nest_module("Regles-Jeu", "content/tools.py")
    return rules_mod.plan_levelup_choices(
        archetype=archetype,
        current_level=current_level,
        ruleset=ruleset,
    )


class LevelUpController:
    """Pilote la montee de niveau KotOR 2 via l'UI 1024x768."""

    def __init__(
        self,
        backend: Any,
        archetype: str = "sentinel_balanced",
        current_level: int = 2,
        max_steps: int = 16,
        dry_run: bool = False,
        driver_adapter: Any = None,
    ) -> None:
        self.backend = backend
        self.plan = get_levelup_plan(archetype=archetype, current_level=current_level)
        self.max_steps = int(max_steps)
        self.dry_run = bool(dry_run)
        self.driver_adapter = driver_adapter

    def _call_backend(self, user_prompt: str, image: Any = None) -> dict[str, Any]:
        mime, image_b64 = encode_pil_image_b64(image, max_width=768, fmt="JPEG", quality=88)
        sig = inspect.signature(self.backend.chat_json)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {
            "system_prompt": LEVELUP_SYSTEM_PROMPT,
            "user_text": user_prompt,
            "image_b64": image_b64,
            "agent_name": "Joueur",
        }
        if mime and ("image_mime" in params or accepts_kw):
            kwargs["image_mime"] = mime
        res = self.backend.chat_json(**kwargs)
        return res if isinstance(res, dict) else json.loads(str(res))

    def run(self) -> dict[str, Any]:
        use_live = (not self.dry_run) and (self.driver_adapter is None)
        driver_mod: Any = None
        remote_url: str | None = None
        if use_live:
            import kotor2_driver as driver_mod  # type: ignore[no-redef]

            remote_url = driver_mod.resolve_remote_url("auto")

        history: list[str] = []
        last_gs: dict[str, Any] = {}

        for step_idx in range(1, self.max_steps + 1):
            img: Any = None
            ui_mode = "MODAL_GUI"
            if self.driver_adapter is not None and hasattr(self.driver_adapter, "observe"):
                obs = self.driver_adapter.observe() or {}
                last_gs = dict(obs.get("game_state") or {})
                ui_mode = str(obs.get("ui_mode") or "MODAL_GUI")
                img = obs.get("image")
            elif use_live:
                last_gs = driver_mod.read_game_state()
                try:
                    img = driver_mod.capture_crop_hd(region="full_1024", focus=False, remote_url=remote_url)
                except Exception:
                    img = None
                ui_mode = driver_mod.detect_ui_mode(last_gs, img)
            else:
                last_gs = {"ingame": True, "leader_valid": True}
                ui_mode = "MODAL_GUI"

            if ui_mode == "HUD_INGAME" and step_idx > 1:
                return {
                    "ok": True,
                    "steps": step_idx,
                    "status": "HUD_INGAME",
                    "plan": self.plan,
                    "game_state": last_gs,
                    "history": history,
                }

            user_prompt = "\n\n".join(
                [
                    f"PAS LEVELUP : {step_idx}/{self.max_steps} | UI_MODE={ui_mode}",
                    f"PLAN MONTEE DE NIVEAU :\n{json.dumps(self.plan, ensure_ascii=False, indent=2)}",
                    f"ETAT MOTEUR : {json.dumps(last_gs, ensure_ascii=False)}",
                    "HISTORIQUE RECENT : " + (", ".join(history[-6:]) if history else "(debut)"),
                    "Retourne uniquement le JSON strict attendu.",
                ]
            )
            decision = self._call_backend(user_prompt, image=img)
            actions = decision.get("actions") or []
            if not isinstance(actions, list):
                actions = []

            for act in actions[:3]:
                if not isinstance(act, dict):
                    continue
                name = str(act.get("action") or "").strip().lower()
                args = act.get("args") if isinstance(act.get("args"), dict) else {}
                history.append(f"{name}({args.get('clicks') or args.get('key') or args.get('summary') or ''})")

                if name == "done":
                    return {
                        "ok": True,
                        "steps": step_idx,
                        "status": "DONE",
                        "summary": str(args.get("summary") or decision.get("thought") or "Montee de niveau terminee."),
                        "plan": self.plan,
                        "game_state": last_gs,
                        "history": history,
                    }

                if self.driver_adapter is not None and hasattr(self.driver_adapter, "execute"):
                    self.driver_adapter.execute(name, args)
                elif use_live:
                    if name == "click":
                        driver_mod.do_click(
                            float(args.get("x", 512)),
                            float(args.get("y", 384)),
                            double=bool(args.get("double", False)),
                            remote_url=remote_url,
                        )
                    elif name == "scroll":
                        sx = float(args["x"]) if "x" in args and args["x"] is not None else None
                        sy = float(args["y"]) if "y" in args and args["y"] is not None else None
                        driver_mod.do_scroll(
                            int(args.get("clicks", -3)),
                            x=sx,
                            y=sy,
                            remote_url=remote_url,
                        )
                    elif name == "press":
                        driver_mod.do_press(str(args.get("key", "enter")), remote_url=remote_url)
                    elif name == "wait":
                        time.sleep(min(8.0, max(0.2, float(args.get("seconds", 1.0)))))

        return {
            "ok": False,
            "steps": self.max_steps,
            "status": "MAX_STEPS_REACHED",
            "plan": self.plan,
            "game_state": last_gs,
            "history": history,
        }
