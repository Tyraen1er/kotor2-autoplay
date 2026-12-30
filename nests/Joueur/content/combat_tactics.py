"""Controleur tactique de combat deterministe pour KotOR 2 Autoplay."""

from __future__ import annotations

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


from core.tactics_memory import TacticsMemory  # noqa: E402


def is_party_wiped(gs: dict[str, Any] | None) -> bool:
    """Retourne True si le leader est a 0 PV et qu'aucun compagnon actif n'a de PV > 0."""
    if not gs:
        return False
    hp = gs.get("hp")
    max_hp = gs.get("max_hp")
    if not (isinstance(hp, (int, float)) and isinstance(max_hp, (int, float)) and max_hp > 0):
        return False
    if float(hp) > 0:
        return False
    members = gs.get("party_members") or []
    for m in members:
        if isinstance(m, dict):
            m_hp = m.get("hp")
            if isinstance(m_hp, (int, float)) and float(m_hp) > 0:
                return False
    return True


class TacticalCombatController:
    """Selectionne de maniere deterministe la prochaine action tactique en combat."""

    def __init__(
        self,
        heal_hp_ratio: float = 0.45,
        companion_heal_ratio: float = 0.30,
        heal_key: str = "4",
        shield_key: str = "5",
        attack_key: str = "1",
        power_key: str = "2",
        grenade_key: str = "3",
        party_cycle: bool = False,
        tactics_memory: TacticsMemory | None = None,
    ) -> None:
        self.heal_hp_ratio = float(heal_hp_ratio)
        self.companion_heal_ratio = float(companion_heal_ratio)
        self.heal_key = str(heal_key)
        self.shield_key = str(shield_key)
        self.attack_key = str(attack_key)
        self.power_key = str(power_key)
        self.grenade_key = str(grenade_key)
        self.party_cycle = bool(party_cycle)
        self.tactics_memory = tactics_memory or TacticsMemory()
        self._shield_active = False
        self._last_tab_for_heal = False

    def reset_combat(self) -> None:
        """Reinitialise l'etat interne de debut de combat."""
        self._shield_active = False
        self._last_tab_for_heal = False

    def choose_next_tactic(
        self,
        gs: dict[str, Any],
        combat_log_diff: str = "",
        idle_rounds: int = 0,
    ) -> dict[str, Any]:
        """Choisit la prochaine tactique (100 % deterministe, testable sans jeu)."""
        if is_party_wiped(gs):
            return {
                "kind": "party_wiped",
                "key": "",
                "reason": "Equipe decimee (0 PV leader et compagnons)",
            }

        hp = gs.get("hp")
        max_hp = gs.get("max_hp")
        has_hp = isinstance(hp, (int, float)) and isinstance(max_hp, (int, float)) and max_hp > 0

        if has_hp and (float(hp) / float(max_hp)) < self.heal_hp_ratio:
            self._last_tab_for_heal = False
            return {
                "kind": "heal",
                "key": self.heal_key,
                "reason": "PV sous seuil survie",
            }

        # Surveillance telemetry_dev v3 des compagnons (party1 / party2)
        if not self._last_tab_for_heal and gs.get("solo") is not True:
            for comp in gs.get("party_members") or []:
                if not isinstance(comp, dict):
                    continue
                chp = comp.get("hp")
                cmax = comp.get("max_hp")
                if isinstance(chp, (int, float)) and isinstance(cmax, (int, float)) and cmax > 0 and 0 < float(chp):
                    if (float(chp) / float(cmax)) < self.companion_heal_ratio:
                        self._last_tab_for_heal = True
                        cname = comp.get("name") or f"party{comp.get('slot', '')}"
                        return {
                            "kind": "switch_party_heal",
                            "key": "tab",
                            "reason": f"Compagnon {cname} critique ({int(chp)}/{int(cmax)} PV) -> bascule soin",
                        }

        self._last_tab_for_heal = False

        if not self._shield_active and has_hp and float(hp) < float(max_hp):
            self._shield_active = True
            return {
                "kind": "shield",
                "key": self.shield_key,
                "reason": "Activation bouclier",
            }

        log_upper = (combat_log_diff or "").upper()
        dr_hits = log_upper.count("[RD/RÉS]") + log_upper.count("[RD/RES]")
        target_name = str(gs.get("target_name") or "").strip()
        if dr_hits >= 2:
            if target_name:
                try:
                    self.tactics_memory.record_combat_lesson(
                        target_name,
                        counter_dr=True,
                        effective_key=self.power_key,
                        notes=f"RD/RES observee ({dr_hits}x) -> utiliser touche {self.power_key}",
                    )
                except Exception:
                    pass
            return {
                "kind": "counter_dr",
                "key": self.power_key,
                "reason": f"Reduction de degats detectee ({dr_hits} occurrences)",
            }

        # Adaptation apprise : si ce type d'ennemi a deja montre des [RD/RES], contrer des le 1er round !
        if target_name:
            try:
                lesson = self.tactics_memory.get_combat_lesson(target_name)
            except Exception:
                lesson = None
            if lesson and lesson.get("dr_observed"):
                eff_key = str(lesson.get("effective_key") or self.power_key)
                return {
                    "kind": "learned_counter_dr",
                    "key": eff_key,
                    "reason": f"Lecon combat memorisee contre {target_name} (RD/RES) -> touche {eff_key}",
                }

        if int(idle_rounds) >= 1 and self.party_cycle and gs.get("solo") is False:
            return {
                "kind": "switch_party",
                "key": "tab",
                "reason": "Changement de compagnon",
            }

        return {
            "kind": "attack",
            "key": self.attack_key,
            "reason": "Attaque standard",
        }

    def run_tactical_rounds(
        self,
        rounds: int = 3,
        step_duration: float = 4.2,
        driver_adapter: Any = None,
        remote_url: str | None = None,
    ) -> dict[str, Any]:
        """Enchaine N rounds de combat en appliquant choose_next_tactic a chaque tour."""
        rounds = min(8, max(1, int(rounds)))
        self.reset_combat()

        driver_mod: Any = None
        if driver_adapter is None:
            import kotor2_driver as driver_mod  # type: ignore[no-redef]

            if remote_url is None:
                remote_url = driver_mod.resolve_remote_url("auto")
            driver_mod.mark_all_logs()

        combat_lines: list[str] = []
        feedback_lines: list[str] = []
        tactics_history: list[dict[str, Any]] = []
        last_combat_diff = ""
        idle_rounds = 0
        rounds_run = 0
        world_ran = False
        stop_reason = "ROUNDS_COMPLETED"
        module = ""

        for r_idx in range(1, rounds + 1):
            if driver_adapter is not None and hasattr(driver_adapter, "read_state"):
                gs = dict(driver_adapter.read_state() or {})
            elif driver_mod is not None:
                gs = driver_mod.read_game_state()
                issue = driver_mod.control_issue(gs, module)
                if issue:
                    stop_reason = issue
                    break
            else:
                gs = {}

            module = str(gs.get("module") or module)
            if r_idx > 1 and gs.get("combat") is False:
                stop_reason = "COMBAT_ENDED"
                break

            tactic = self.choose_next_tactic(gs, combat_log_diff=last_combat_diff, idle_rounds=idle_rounds)
            tactics_history.append({"round": r_idx, **tactic})
            if tactic["kind"] == "party_wiped":
                stop_reason = "PARTY_WIPED"
                break

            if driver_adapter is not None and hasattr(driver_adapter, "press"):
                driver_adapter.press(tactic["key"])
                if tactic["kind"] == "switch_party_heal":
                    driver_adapter.press(self.heal_key)
            elif driver_mod is not None:
                driver_mod.do_press(tactic["key"], hold=0.08, remote_url=remote_url)
                time.sleep(0.18)
                if tactic["kind"] == "switch_party_heal":
                    driver_mod.do_press(self.heal_key, hold=0.08, remote_url=remote_url)
                    time.sleep(0.18)

            if driver_adapter is not None and hasattr(driver_adapter, "step"):
                st = driver_adapter.step(duration=step_duration) or {}
            elif driver_mod is not None:
                st = driver_mod.smart_step(
                    duration=step_duration,
                    mark_logs=False,
                    no_unpause=False,
                    no_repause=False,
                    want_paused_after=True,
                    remote_url=remote_url,
                )
            else:
                st = {}

            rounds_run += 1
            world_ran = world_ran or st.get("world_ran") is True
            c_chunk = str(st.get("combat_log_diff") or "").strip()
            f_chunk = str(st.get("feedback_log_diff") or "").strip()
            last_combat_diff = c_chunk

            if c_chunk:
                combat_lines.extend(c_chunk.splitlines())
            if f_chunk:
                feedback_lines.extend(f_chunk.splitlines())

            if not c_chunk and not f_chunk:
                idle_rounds += 1
                if idle_rounds >= 2:
                    stop_reason = "NO_COMBAT_ACTIVITY"
                    break
            else:
                idle_rounds = 0

        end_gs: dict[str, Any] = {}
        if driver_adapter is not None and hasattr(driver_adapter, "read_state"):
            end_gs = dict(driver_adapter.read_state() or {})
        elif driver_mod is not None:
            end_gs = driver_mod.read_game_state()

        return {
            "ok": stop_reason in ("ROUNDS_COMPLETED", "COMBAT_ENDED"),
            "rounds_executed": rounds_run,
            "world_ran": world_ran,
            "stop_reason": stop_reason,
            "tactics": tactics_history,
            "combat_log_diff": "\n".join(combat_lines),
            "feedback_log_diff": "\n".join(feedback_lines),
            "game_state": end_gs,
        }
