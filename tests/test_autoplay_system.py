"""Suite de tests globale pour Kotor2-autoplay.

Execution recommandee (sans bytecode) :
  C:\\Users\\emman\\Desktop\\dev\\D20_Overhaul_KotOR_2\\.venv\\Scripts\\python.exe -B -m unittest tests/test_autoplay_system.py -v
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import importlib.util
import json
import os
import random
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

BASALT_EXE = Path(r"D:\Basalt\basalt-v0.10.0-ampere.2-windows-x64\bin\basalt.exe")

NEST_NAMES = [
    "Organisateur",
    "Joueur",
    "Resolveur",
    "Sondeur",
    "Enigmes",
    "Regles-Jeu",
    "Equipement",
    "Navigation",
    "Dialogues-Quetes",
    "Pilote-Moteur",
    "Observabilite-Logs",
]

ALLOWED_NEST_ROOT = {
    "intent.md",
    "choices.md",
    "plan.md",
    "documentation.md",
    "handoff.md",
    "inbox.md",
    "documentation",
    "content",
    "app",
}

HTML_TAG_RE = re.compile(r"<!--|<[a-zA-Z/][^>]*>")
CHECKBOX_RE = re.compile(r"^\s*-\s*\[[ xX]\]")


def _load_tools_module(nest_name: str):
    path = REPO_ROOT / "nests" / nest_name / "content" / "tools.py"
    if not path.is_file():
        raise FileNotFoundError(f"Outils introuvables: {path}")
    spec = importlib.util.spec_from_file_location(f"tools_{nest_name.replace('-', '_')}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestAutoplaySystem(unittest.TestCase):
    _RUNTIME_GUARDED = (
        "tactics_memory.json",
        "ui_knowledge.json",
        "latest_report.md",
        "relay_status.json",
        "latest_shot.png",
    )

    def setUp(self) -> None:
        from core.paths import RUNTIME_DIR, SESSIONS_DIR

        self._sessions_before = set(SESSIONS_DIR.iterdir()) if SESSIONS_DIR.is_dir() else set()
        self._runtime_snapshots: dict[str, bytes | None] = {}
        for fname in self._RUNTIME_GUARDED:
            p = RUNTIME_DIR / fname
            self._runtime_snapshots[fname] = p.read_bytes() if p.is_file() else None

    def tearDown(self) -> None:
        import shutil
        from core.paths import RUNTIME_DIR, SESSIONS_DIR

        if SESSIONS_DIR.is_dir():
            for entry in set(SESSIONS_DIR.iterdir()) - getattr(self, "_sessions_before", set()):
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
        for fname, raw in getattr(self, "_runtime_snapshots", {}).items():
            p = RUNTIME_DIR / fname
            if raw is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)

    def test_trieste_nests_compliance(self) -> None:
        nests_dir = REPO_ROOT / "nests"
        for name in NEST_NAMES:
            ndir = nests_dir / name
            self.assertTrue(ndir.is_dir(), f"Nid manquant: {ndir}")

            entries = {p.name for p in ndir.iterdir()}
            extras = entries - ALLOWED_NEST_ROOT
            self.assertEqual(extras, set(), f"Fichiers/dossiers parasites dans {name}: {sorted(extras)}")
            self.assertNotIn("__pycache__", entries, f"__pycache__ interdit a la racine de {name}")

            # Verification fichiers canoniques presents
            for req_file in ("intent.md", "choices.md", "plan.md", "documentation.md", "handoff.md", "inbox.md"):
                self.assertTrue((ndir / req_file).is_file(), f"{req_file} manquant dans {name}")

            # Verification intent.md
            intent_text = (ndir / "intent.md").read_text(encoding="utf-8")
            self.assertIsNone(HTML_TAG_RE.search(intent_text), f"HTML interdit dans {name}/intent.md")

            lines = intent_text.splitlines()
            self.assertTrue(lines and lines[0].strip() == "# Definition", f"# Definition manquant dans {name}/intent.md")

            # Extraire le paragraphe de # Definition
            def_paras: list[str] = []
            idx = 1
            while idx < len(lines) and not lines[idx].strip():
                idx += 1
            cur: list[str] = []
            while idx < len(lines) and not lines[idx].startswith("## "):
                if lines[idx].strip():
                    cur.append(lines[idx].strip())
                else:
                    if cur:
                        def_paras.append(" ".join(cur))
                        cur = []
                idx += 1
            if cur:
                def_paras.append(" ".join(cur))
            self.assertEqual(len(def_paras), 1, f"# Definition doit contenir un seul paragraphe dans {name}/intent.md")
            self.assertLessEqual(len(def_paras[0]), 280, f"# Definition > 280 caracteres dans {name}/intent.md")

            # Sections obligatoires et checkboxes
            section = None
            seen_sections: list[str] = []
            prev_bullet = False
            saw_blank_after_bullet = False
            for ln in lines:
                if ln.startswith("## "):
                    section = ln.strip()
                    seen_sections.append(section)
                    prev_bullet = False
                    saw_blank_after_bullet = False
                    continue
                if ln.startswith("### "):
                    prev_bullet = False
                    saw_blank_after_bullet = False
                    continue
                if not ln.strip():
                    if prev_bullet:
                        saw_blank_after_bullet = True
                    continue
                if ln.startswith("- "):
                    self.assertFalse(
                        prev_bullet and saw_blank_after_bullet,
                        f"Ligne vide entre deux puces dans {name}/intent.md",
                    )
                    prev_bullet = True
                    saw_blank_after_bullet = False
                if CHECKBOX_RE.match(ln):
                    self.assertEqual(
                        section,
                        "## Lasting features",
                        f"Checkbox interdite hors '## Lasting features' dans {name}/intent.md ({section})",
                    )

            for req_sec in ("## Lasting features", "## Working rules", "## One-off tasks"):
                self.assertIn(req_sec, seen_sections, f"Section {req_sec} manquante dans {name}/intent.md")

            # Verification choices.md
            choices_text = (ndir / "choices.md").read_text(encoding="utf-8")
            self.assertIsNone(HTML_TAG_RE.search(choices_text), f"HTML interdit dans {name}/choices.md")
            self.assertIn("## Open decisions", choices_text, f"## Open decisions manquant dans {name}/choices.md")
            self.assertIn("## Projects on hold", choices_text, f"## Projects on hold manquant dans {name}/choices.md")

        # Verification des .trieste-nests/nodes/*.json
        nodes_dir = REPO_ROOT / ".trieste-nests" / "nodes"
        if nodes_dir.is_dir():
            for jf in nodes_dir.glob("*.json"):
                json.loads(jf.read_text(encoding="utf-8"))

    def test_basalt_config_check(self) -> None:
        cfg = REPO_ROOT / "config" / "basalt_autoplay.json"
        if not cfg.is_file():
            self.skipTest(f"Config Basalt absente: {cfg}")
        if not BASALT_EXE.is_file():
            self.skipTest(f"Executable Basalt absent: {BASALT_EXE}")
        res = subprocess.run(
            [str(BASALT_EXE), "config", "check", str(cfg)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"basalt config check a echoue:\n{res.stdout}\n{res.stderr}")

    def test_specialist_tools_readonly_real_kotor2(self) -> None:
        # Navigation
        nav = _load_tools_module("Navigation")
        res_005 = nav.rebuild_live_module_map("005EBO")
        self.assertTrue(res_005.get("ok"), f"Navigation 005EBO failed: {res_005}")
        self.assertTrue(Path(res_005["map_path"]).is_file())
        res_103 = nav.rebuild_live_module_map("103per")
        self.assertTrue(res_103.get("ok"), f"Navigation 103per failed: {res_103}")

        # Regles-Jeu
        rules = _load_tools_module("Regles-Jeu")
        self.assertTrue(rules.detect_active_ruleset().get("ok", True))
        self.assertTrue(rules.query_game_2da("feat", search="ataru").get("ok", True))
        self.assertTrue(rules.simulate_d20_exchange(10, 18, "2d6", 4, 19, 2).get("ok", True))

        # Equipement
        equip = _load_tools_module("Equipement")
        self.assertTrue(equip.inspect_save_equipment_and_inventory("avant-combat").get("ok", True))
        self.assertTrue(equip.recommend_loadout(save_name="avant-combat").get("ok", True))

        # Dialogues-Quetes
        dlg = _load_tools_module("Dialogues-Quetes")
        res_q = dlg.inspect_active_quests("avant-combat")
        self.assertTrue(res_q.get("ok"), f"inspect_active_quests failed: {res_q}")
        self.assertGreaterEqual(res_q.get("quest_count", 0), 1)
        res_d = dlg.search_module_dialogues("103per")
        self.assertTrue(res_d.get("ok"), f"search_module_dialogues failed: {res_d}")

        # Enigmes
        en = _load_tools_module("Enigmes")
        self.assertTrue(en.inspect_module_dialogs("103per").get("ok", True))
        hanoi = en.solve_math_or_logic("hanoi", num_disks=3)
        self.assertTrue(hanoi.get("ok", True))
        ev = en.solve_math_or_logic("eval", expression="2*(3+4)")
        self.assertTrue(ev.get("ok", True))

    def test_sequential_relay_mutual_exclusion_e2e(self) -> None:
        from core.paths import SESSIONS_DIR
        from core.relay import SequentialRelayOrchestrator  # type: ignore
        import shutil

        session_id = f"test_e2e_{os.getpid()}"
        session_dir = SESSIONS_DIR / session_id
        if session_dir.exists():
            shutil.rmtree(session_dir, ignore_errors=True)

        script = {
            "Joueur": [
                {
                    "screen": "combat",
                    "thought": "Degats insuffisants contre l'ennemi, j'escalade.",
                    "actions": [
                        {
                            "action": "escalate",
                            "args": {
                                "reason": "Degats trop faibles contre droide blinde",
                                "suggested_nest": "Equipement",
                            },
                        }
                    ],
                },
                {
                    "screen": "combat",
                    "thought": "Directive courte recue, combat repris.",
                    "actions": [
                        {
                            "action": "done",
                            "args": {"summary": "Combat repris avec directive courte"},
                        }
                    ],
                },
            ],
            "Resolveur": [
                {
                    "thought": "Je consulte Equipement pour optimiser le materiel.",
                    "decision": "consult_nest",
                    "nest": "Equipement",
                    "question": "Recommander meilleur equipement depuis avant-combat",
                    "reason": "Degats trop faibles",
                },
                {
                    "thought": "Equipement a repondu, j'emets une directive courte au Joueur.",
                    "decision": "resume_player",
                    "directive": "1. Ouvrir inventaire (U).\n2. Equiper l'arme melee recommandee.\n3. Reprendre le combat.",
                    "directive_ttl_steps": 4,
                    "summary": "Directive d'equipement emise.",
                },
            ],
            "Equipement": [
                {
                    "thought": "J'analyse la sauvegarde avant-combat avec recommend_loadout.",
                    "call_tool": "recommend_loadout",
                    "args": {"combat_style": "melee", "incoming_damage": "energy", "save_name": "avant-combat"},
                },
                {
                    "thought": "Resultat obtenu, je transmets la synthese au Resolveur.",
                    "diagnosis": "L'arme de melee optimale est disponible dans le sac.",
                    "recommendation": "Equiper la meilleure arme melee recommandee.",
                    "actions_for_player": ["Ouvrir U", "Equiper arme slot principal"],
                },
            ],
        }

        try:
            with tempfile.TemporaryDirectory() as td:
                script_path = Path(td) / "mock_script.json"
                script_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

                orch = SequentialRelayOrchestrator(
                    backend_mode="mock",
                    isolate_processes=True,
                    max_relay_hops=10,
                    max_consultations_per_incident=3,
                    max_player_steps=2,
                    dry_run=True,
                    mock_script_path=script_path,
                )
                result = orch.run(start_nest="Joueur", session_id=session_id)

                self.assertEqual(result["status"], "DONE", f"Statut inattendu: {result}")
                self.assertEqual(result["hops"], 5, f"Attendu 5 relais (J->R->E->R->J), obtenu: {result['hops']}")

                # Verifier tous les rapports .md generes et l'absence de dump brut vers Joueur
                report_paths = [Path(p) for p in result["report_paths"]]
                for rp in report_paths:
                    self.assertTrue(rp.is_file(), f"Rapport manquant: {rp}")
                equip_report = json.loads(json.dumps(result["reports"][2]))
                self.assertTrue(
                    equip_report.get("data", {}).get("tool_calls"),
                    "Equipement devait executer le vrai outil recommend_loadout",
                )
                resume_report = result["reports"][3]
                self.assertEqual(resume_report["to_nest"], "Joueur")
                directive_lines = [ln for ln in resume_report["directive"].splitlines() if ln.strip()]
                self.assertLessEqual(len(directive_lines), 12)
                self.assertNotIn("inventory_count", resume_report["directive"])
                self.assertNotIn("Vibro-cutter", resume_report["directive"])

                # Verifier l'exclusion mutuelle stricte sur timeline.jsonl
                timeline_path = Path(result["timeline_path"])
                self.assertTrue(timeline_path.is_file(), f"timeline.jsonl absent: {timeline_path}")
                events = [
                    json.loads(ln)
                    for ln in timeline_path.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
                intervals: list[tuple[float, float, str]] = []
                open_starts: dict[int, float] = {}
                for ev in events:
                    etype = ev.get("event")
                    seq = int(ev.get("seq", 0))
                    detail = ev.get("detail") or {}
                    ts = float(detail.get("wall_time") or ev.get("monotonic_s") or 0.0)
                    if etype == "agent_start":
                        open_starts[seq] = ts
                    elif etype == "agent_end" and seq in open_starts:
                        intervals.append((open_starts.pop(seq), ts, str(ev.get("nest", ""))))

                self.assertEqual(len(intervals), 5, f"Intervalles incomplets: {intervals}")
                intervals.sort(key=lambda item: item[0])
                for i in range(len(intervals) - 1):
                    self.assertLessEqual(
                        intervals[i][1],
                        intervals[i + 1][0],
                        f"Chevauchement detecte entre agents: {intervals[i]} vs {intervals[i + 1]}",
                    )
        finally:
            if session_dir.exists():
                shutil.rmtree(session_dir, ignore_errors=True)

    def test_autosave_area_transition_and_save_load_exclusion(self) -> None:
        from core.paths import CLOUDSAVES_DIR, ensure_pykotor_path
        from core.specialist_runner import load_nest_module

        ensure_pykotor_path()
        from pykotor.resource.formats.gff import read_gff

        auto_mod = load_nest_module("Joueur", "content/auto_save.py")
        AutoSaveManager = auto_mod.AutoSaveManager

        real_nfo = CLOUDSAVES_DIR / "000007 - Game6" / "savenfo.res"
        self.assertTrue(real_nfo.is_file(), f"savenfo.res de reference absent : {real_nfo}")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sessions_dir = root / "sessions"
            cloudsaves_dir = root / "cloudsaves"
            qs = cloudsaves_dir / "000000 - QUICKSAVE"
            qs.mkdir(parents=True)
            (qs / "savenfo.res").write_bytes(real_nfo.read_bytes())
            # Simuler aussi une save utilisateur protegee
            user_save = cloudsaves_dir / "000007 - Game6"
            user_save.mkdir(parents=True)
            (user_save / "sentinel.txt").write_text("USER_SAVE_INTACT", encoding="utf-8")

            saves_triggered: list[int] = []

            def fake_quicksave() -> dict[str, Any]:
                saves_triggered.append(1)
                return {"ok": True, "mtime_updated": True}

            mgr = AutoSaveManager(
                session_id="test_autosave",
                sessions_dir=sessions_dir,
                cloudsaves_dir=cloudsaves_dir,
                periodic_interval_s=600.0,
                periodic_steps=5,
                min_cooldown_s=10.0,
                create_named_save=True,
            )

            # 1. Premier module observe (demarrage / chargement initial) -> PAS de sauvegarde
            gs_init = {"module": "005ebo", "ingame": True, "leader_valid": True, "hud_visible": True, "combat": False}
            self.assertIsNone(mgr.observe_and_maybe_save(gs_init, "HUD_INGAME", save_callback=fake_quicksave, now_s=100.0))
            self.assertEqual(len(saves_triggered), 0)

            # 2. Chargement de sauvegarde explicite (load_first_save) -> changement de module ignore
            mgr.mark_save_loaded("macro:load_first_save")
            gs_loaded = {"module": "103per", "ingame": True, "leader_valid": True, "hud_visible": True, "combat": False}
            self.assertIsNone(mgr.observe_and_maybe_save(gs_loaded, "HUD_INGAME", save_callback=fake_quicksave, now_s=120.0))
            self.assertEqual(len(saves_triggered), 0)

            # 3. Changement de lieu reel en jeu (103per -> 104per) en combat -> differe puis cree slot nomme 000100
            gs_combat = {"module": "104per", "ingame": True, "leader_valid": True, "hud_visible": True, "combat": True}
            self.assertIsNone(mgr.observe_and_maybe_save(gs_combat, "HUD_INGAME", save_callback=fake_quicksave, now_s=140.0))
            self.assertEqual(len(saves_triggered), 0)

            gs_safe = {"module": "104per", "ingame": True, "leader_valid": True, "hud_visible": True, "combat": False}
            res1 = mgr.observe_and_maybe_save(gs_safe, "HUD_INGAME", save_callback=fake_quicksave, now_s=150.0)
            self.assertIsNotNone(res1)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["slot"], 100)
            self.assertTrue(res1["savenfo_patched"])
            save1_dir = Path(res1["save_dir"])
            self.assertTrue(save1_dir.is_dir())
            gff1 = read_gff(save1_dir / "savenfo.res")
            self.assertEqual(str(gff1.root.acquire("SAVEGAMENAME", "")), "AUTO #100 - 104per (lieu)")
            self.assertEqual(int(gff1.root.acquire("SAVENUMBER", 0)), 100)

            # 4. Seconde sauvegarde (periodique) -> cree slot 000101 SANS ecraser 000100 ni 000007
            res2 = None
            for idx in range(5):
                res2 = mgr.observe_and_maybe_save(
                    gs_safe,
                    "HUD_INGAME",
                    save_callback=fake_quicksave,
                    now_s=200.0 + idx * 20.0,
                )
            self.assertIsNotNone(res2)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["slot"], 101)
            self.assertTrue(save1_dir.is_dir())
            self.assertTrue(Path(res2["save_dir"]).is_dir())
            self.assertNotEqual(res1["save_dir"], res2["save_dir"])
            gff2 = read_gff(Path(res2["save_dir"]) / "savenfo.res")
            self.assertEqual(str(gff2.root.acquire("SAVEGAMENAME", "")), "AUTO #101 - 104per (auto)")
            self.assertEqual((user_save / "sentinel.txt").read_text(encoding="utf-8"), "USER_SAVE_INTACT")
            self.assertEqual(len(saves_triggered), 2)

    def test_character_creation_build_and_controller(self) -> None:
        from core.basalt_manager import MockScriptedBackend
        from core.specialist_runner import load_nest_module
        from PIL import Image

        # 1. Verifier les 3 archetypes de Regles-Jeu (30 points d20 exacts)
        rules = _load_tools_module("Regles-Jeu")
        for arch in ("sentinel_balanced", "guardian_melee", "consular_force"):
            plan = rules.plan_character_creation_build(archetype=arch, name="Revan-Test")
            self.assertTrue(plan["ok"], f"Archetype {arch} invalide: {plan}")
            self.assertEqual(plan["point_buy_total"], 30)
            self.assertEqual(plan["name"], "Revan-Test")

        # 2. Verifier SCANCODES et detect_ui_mode('CHARGEN') dans driver
        import driver.kotor2_driver as drv

        for key in ("backspace", "lshift", "minus"):
            self.assertIn(key, drv.SCANCODES)
        bright_img = Image.new("RGB", (1024, 768), (60, 80, 110))
        self.assertEqual(drv.detect_ui_mode({"available": True, "fresh": True, "ingame": False}, bright_img), "CHARGEN")
        # Sans telemettrie fraiche (le jeu n'emet rien sur les ecrans de creation) : jamais HUD_INGAME
        self.assertEqual(drv.detect_ui_mode({"available": True, "fresh": False, "raw": {}}, bright_img), "CHARGEN")
        self.assertEqual(drv.detect_ui_mode(None, bright_img), "CHARGEN")

        # 3. Simuler un cycle complet de creation de personnage
        chargen_mod = load_nest_module("Joueur", "content/chargen_controller.py")
        executed: list[tuple[str, dict[str, Any]]] = []

        class FakeAdapter:
            def __init__(self) -> None:
                self.turn = 0

            def observe(self) -> dict[str, Any]:
                self.turn += 1
                if self.turn == 1:
                    # Simule un game_state.txt perime (fresh=False) d'une vieille session : NE DOIT PAS conclure INGAME_READY !
                    return {"game_state": {"fresh": False, "ingame": True, "leader_valid": True}, "ui_mode": "MAIN_MENU"}
                if self.turn == 2:
                    return {"game_state": {"fresh": True, "ingame": False, "leader_valid": False}, "ui_mode": "CHARGEN"}
                return {"game_state": {"fresh": True, "ingame": True, "leader_valid": True, "module": "001ebo"}, "ui_mode": "HUD_INGAME"}

            def execute(self, action: str, args: dict[str, Any]) -> None:
                executed.append((action, args))

        backend = MockScriptedBackend(
            responses={
                "Joueur": [
                    {"step": "main_menu", "thought": "Nouvelle partie", "actions": [{"action": "macro", "args": {"name": "new_game"}}]},
                    {"step": "name", "thought": "Saisie du nom", "actions": [{"action": "type_text", "args": {"text": "Exile", "clear_first": True}}]},
                ]
            },
            default_nest="Joueur",
        )
        ctrl = chargen_mod.CharacterCreationController(
            backend=backend,
            archetype="sentinel_balanced",
            name="Exile",
            max_steps=6,
            driver_adapter=FakeAdapter(),
        )
        res = ctrl.run()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "INGAME_READY")
        self.assertEqual([a for a, _ in executed], ["macro", "type_text"])

        # 4. Un "done" du modele hors partie est refuse ; le journal de creation est ecrit
        class ChargenAdapter:
            def __init__(self) -> None:
                self.executed: list[str] = []

            def observe(self) -> dict[str, Any]:
                return {"game_state": {"fresh": True, "ingame": False, "leader_valid": False}, "ui_mode": "CHARGEN"}

            def execute(self, action: str, args: dict[str, Any]) -> None:
                del args
                self.executed.append(action)

        early_done = chargen_mod.CharacterCreationController(
            backend=MockScriptedBackend(
                responses={"Joueur": [{"actions": [{"action": "done", "args": {"summary": "Pret"}}]}]},
                default_nest="Joueur",
            ),
            max_steps=3,
            driver_adapter=ChargenAdapter(),
        )
        res_refused = early_done.run()
        self.assertFalse(res_refused["ok"])
        self.assertEqual(res_refused["status"], "MAX_STEPS_REACHED")
        self.assertEqual(res_refused["history"], ["done_refuse(hors partie)"] * 3)
        journal = early_done.session_dir / chargen_mod.CHARGEN_JOURNAL_NAME
        self.assertTrue(journal.is_file())
        events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[0]["event"], "start")
        self.assertEqual([e["event"] for e in events].count("done_refused"), 3)
        result_file = early_done.session_dir / chargen_mod.CHARGEN_RESULT_NAME
        self.assertEqual(json.loads(result_file.read_text(encoding="utf-8"))["status"], "MAX_STEPS_REACHED")

        # 5. Une erreur du backend (ex. HTTP 500 Basalt) ne fait pas planter : 3 echecs -> BACKEND_ERROR journalise
        class FailingBackend:
            def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                del kwargs
                raise RuntimeError("500 Server Error: RAM low")

        res_err = chargen_mod.CharacterCreationController(backend=FailingBackend(), max_steps=6, driver_adapter=ChargenAdapter()).run()
        self.assertFalse(res_err["ok"])
        self.assertEqual(res_err["status"], "BACKEND_ERROR")
        self.assertIn("RAM low", res_err["error"])
        self.assertEqual(res_err["steps"], 3)

    def test_npc_dialogue_tactical_combat_and_levelup(self) -> None:
        from core.basalt_manager import MockScriptedBackend
        from core.specialist_runner import load_nest_module

        # 1. NpcInteractionTracker + sector_map PNJ non hostiles sur 103per
        import driver.sector_map as sm

        amap = sm.extract_from_installation("103per")
        npcs = [p for p in amap.pois if p.get("kind") == "npc"]
        self.assertGreaterEqual(len(npcs), 1, "Aucun PNJ non hostile extrait de 103per")

        npc_mod = load_nest_module("Joueur", "content/npc_tracker.py")
        with tempfile.TemporaryDirectory() as td:
            tracker = npc_mod.NpcInteractionTracker("test_npc", sessions_dir=Path(td))
            first = npcs[0]
            found = tracker.find_nearby_unspoken_npc(npcs, "103per", first["x"], first["y"], max_dist=5.0)
            self.assertIsNotNone(found)
            npc_id = str(found.get("tag") or found.get("resref") or found.get("name"))
            tracker.mark_spoken("103per", npc_id)
            self.assertTrue(tracker.has_spoken("103per", npc_id))

        # 2. DialogueController (mock)
        dlg_ctrl_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        dlg_actions: list[tuple[str, dict[str, Any]]] = []

        class FakeDlgAdapter:
            def __init__(self) -> None:
                self.n = 0

            def observe(self) -> dict[str, Any]:
                self.n += 1
                if self.n <= 2:
                    return {"game_state": {"ingame": True, "module": "103per"}, "ui_mode": "DIALOGUE_OR_CUTSCENE"}
                return {"game_state": {"ingame": True, "module": "103per"}, "ui_mode": "HUD_INGAME"}

            def execute(self, action: str, args: dict[str, Any]) -> None:
                dlg_actions.append((action, args))

        dlg_backend = MockScriptedBackend(
            responses={
                "Dialogues-Quetes": [
                    {"thought": "Reponse 1", "action": "reply", "choice": 1},
                    {"thought": "Avancer", "action": "advance"},
                ]
            },
            default_nest="Dialogues-Quetes",
        )
        dlg_res = dlg_ctrl_mod.DialogueController(dlg_backend, max_turns=5, driver_adapter=FakeDlgAdapter()).run()
        self.assertTrue(dlg_res["ok"])
        self.assertEqual(dlg_res["status"], "DIALOGUE_ENDED")
        self.assertEqual(len(dlg_actions), 2)

        # 3. TacticalCombatController
        combat_mod = load_nest_module("Joueur", "content/combat_tactics.py")
        tc = combat_mod.TacticalCombatController()
        self.assertEqual(tc.choose_next_tactic({"hp": 10, "max_hp": 100})["kind"], "heal")
        self.assertEqual(tc.choose_next_tactic({"hp": 80, "max_hp": 100})["kind"], "shield")
        self.assertEqual(
            tc.choose_next_tactic({"hp": 80, "max_hp": 100}, combat_log_diff="[RD/RÉS] 5\n[RD/RÉS] 5")["kind"],
            "counter_dr",
        )

        # 4. LevelUpController + plan_levelup_choices
        rules = _load_tools_module("Regles-Jeu")
        lu_plan = rules.plan_levelup_choices("sentinel_balanced", current_level=4)
        self.assertTrue(lu_plan["ok"])
        self.assertTrue(lu_plan["attribute_point_due"])

        lu_mod = load_nest_module("Joueur", "content/levelup_controller.py")
        lu_backend = MockScriptedBackend(
            responses={"Joueur": [{"thought": "Valide", "actions": [{"action": "done", "args": {"summary": "Niveau 4 valide"}}]}]},
            default_nest="Joueur",
        )
        lu_res = lu_mod.LevelUpController(lu_backend, current_level=4, dry_run=True).run()
        self.assertTrue(lu_res["ok"])

    def test_optimizations_and_live_wiring_regressions(self) -> None:
        from PIL import Image

        import driver.kotor2_driver as drv
        import driver.kotor2_driver_server as drv_srv
        from core.basalt_manager import MockScriptedBackend, encode_pil_image_b64
        from core.handoff import HandoffReport, list_incident_reports, write_report
        from core.kotor_io import (
            EQUIP_SLOTS_1024,
            get_cached_baseitems,
            get_cached_jrl_index,
            resolve_kotor_save_dir,
            resolve_strref,
        )
        from core.paths import SESSIONS_DIR, SPECIALIST_NESTS
        from core.specialist_runner import load_nest_module, run_specialist_turn
        import shutil

        # 1. Alignement EQUIP_SLOTS_1024 (droite x=640..790) entre core, driver et Equipement
        equip_mod = _load_tools_module("Equipement")
        self.assertEqual(drv.EQUIP_SLOTS_1024["implant"], (640, 210))
        self.assertEqual(equip_mod.EQUIP_SLOTS_1024["implant"], (640, 210))
        self.assertEqual(equip_mod.EQUIP_SLOTS_1024["main_hand"], EQUIP_SLOTS_1024["arme_droite"])
        plan_macro = equip_mod.build_equip_macro_plan("main_hand", "Vibrolame")
        self.assertTrue(plan_macro["ok"])
        self.assertEqual(plan_macro["slot_coords"], {"x": 790, "y": 445})

        # 2. Route /scroll presente dans kotor2_driver_server
        srv_src = Path(drv_srv.__file__).read_text(encoding="utf-8")
        self.assertIn('parsed.path == "/scroll"', srv_src)

        # 3. Cache disque pykotor (dialog.tlk, baseitems.2da, global.jrl) + resolve_kotor_save_dir("latest")
        latest_save = resolve_kotor_save_dir("latest")
        self.assertIsNotNone(latest_save)
        self.assertTrue(latest_save.is_dir())
        hint_005 = resolve_kotor_save_dir("latest", module_hint="005ebo")
        self.assertIsNotNone(hint_005)
        self.assertTrue(len(get_cached_baseitems()) > 50)
        self.assertTrue(len(get_cached_jrl_index()) > 5)
        self.assertIsInstance(resolve_strref(1), str)

        # 4. Compression JPEG Vision
        sample_img = Image.new("RGB", (1024, 768), (40, 80, 120))
        mime, b64 = encode_pil_image_b64(sample_img, max_width=512, fmt="JPEG", quality=85)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(b64 and len(b64) > 100)

        # 5. Filtrage quota Resolveur sur SPECIALIST_NESTS (ne pas compter Joueur ni Resolveur)
        sid = f"test_quota_{os.getpid()}"
        sdir = SESSIONS_DIR / sid
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
        try:
            write_report(HandoffReport(session_id=sid, seq=1, from_nest="Joueur", to_nest="Resolveur", incident_id="inc1", status="ESCALATE"))
            write_report(HandoffReport(session_id=sid, seq=2, from_nest="Resolveur", to_nest="Equipement", incident_id="inc1", status="CONSULT"))
            write_report(HandoffReport(session_id=sid, seq=3, from_nest="Equipement", to_nest="Resolveur", incident_id="inc1", status="RESPONSE"))
            only_specs = list_incident_reports(sid, "inc1", from_nests=set(SPECIALIST_NESTS))
            self.assertEqual(len(only_specs), 1, f"Attendu 1 rapport specialiste au lieu de {len(only_specs)}")
        finally:
            if sdir.exists():
                shutil.rmtree(sdir, ignore_errors=True)

        # 6. Multi-turn messages KV-cache dans run_specialist_turn
        captured_messages: list[Any] = []

        class InspectBackend:
            def __init__(self) -> None:
                self.calls = 0

            def chat_json(self, system_prompt: str, user_text: str, messages: Any = None, **kwargs: Any) -> dict[str, Any]:
                del system_prompt, user_text, kwargs
                self.calls += 1
                captured_messages.append(list(messages) if isinstance(messages, list) else messages)
                if self.calls == 1:
                    return {"thought": "Calcul", "call_tool": "solve_math_or_logic", "args": {"mode": "eval", "expression": "6*7"}}
                return {"thought": "OK", "diagnosis": "42", "recommendation": "Entrer 42", "actions_for_player": ["Taper 42"]}

        spec_rep = run_specialist_turn(
            nest_name="Enigmes",
            backend=InspectBackend(),
            input_report=HandoffReport(session_id="s_kv", seq=1, from_nest="Resolveur", to_nest="Enigmes", incident_id="i1", question="6*7?"),
            session_id="s_kv",
            next_seq=2,
            dry_run=True,
        )
        self.assertEqual(spec_rep.data["diagnosis"], "42")
        self.assertEqual(len(captured_messages), 2)
        # Tour 2 doit empiler [system, user, assistant, user] pour preserver le prefixe KV-cache
        self.assertEqual([m["role"] for m in captured_messages[1]], ["system", "user", "assistant", "user"])

        # 7. Fenetre de grace directive_ttl_steps dans Joueur + nouvel incident_id frais
        player_mod = load_nest_module("Joueur", "content/player_agent.py")

        class DialogueAdapter:
            def observe(self) -> dict[str, Any]:
                return {
                    "game_state": {"fresh": True, "ingame": True, "leader_valid": True, "module": "103per", "hp": 10, "max_hp": 100},
                    "ui_mode": "DIALOGUE_OR_CUTSCENE",
                }

            def execute(self, action: str, args: dict[str, Any]) -> None:
                del action, args

        # Sans directive : StuckDetector bloque immediatement sur DIALOGUE_OR_CUTSCENE
        rep_no_dir = player_mod.run_player_turn(
            backend=MockScriptedBackend(responses={"Joueur": [{"actions": [{"action": "done"}]}]}),
            input_report=None,
            session_id="s_grace",
            next_seq=1,
            max_steps=2,
            driver_adapter=DialogueAdapter(),
        )
        self.assertEqual(rep_no_dir.status, "ESCALATE")

        # Avec directive Resolveur (TTL=2) : la grace laisse Joueur executer l'action du pas 1 !
        rep_with_dir = player_mod.run_player_turn(
            backend=MockScriptedBackend(responses={"Joueur": [{"actions": [{"action": "press", "args": {"key": "1"}}, {"action": "done", "args": {"summary": "Repondu"}}]}]}),
            input_report=HandoffReport(
                session_id="s_grace",
                seq=2,
                from_nest="Resolveur",
                to_nest="Joueur",
                incident_id="s_grace-inc-0001",
                status="RESUME",
                directive="Choisir la reponse 1.",
                directive_ttl_steps=2,
            ),
            session_id="s_grace",
            next_seq=3,
            max_steps=2,
            driver_adapter=DialogueAdapter(),
        )
        self.assertEqual(rep_with_dir.status, "DONE")

        # Et si une nouvelle escalade survient ensuite, un incident_id frais est cree (avec parent_incident_id trace)
        rep_new_inc = player_mod.run_player_turn(
            backend=MockScriptedBackend(responses={"Joueur": [{"actions": [{"action": "escalate", "args": {"reason": "Nouveau blocage"}}]}]}),
            input_report=HandoffReport(
                session_id="s_grace",
                seq=2,
                from_nest="Resolveur",
                to_nest="Joueur",
                incident_id="s_grace-inc-0001",
                status="RESUME",
                directive="Avancer",
                directive_ttl_steps=2,
            ),
            session_id="s_grace",
            next_seq=5,
            max_steps=2,
            dry_run=True,
        )
        self.assertEqual(rep_new_inc.incident_id, "s_grace-inc-0005")
        self.assertEqual(rep_new_inc.data.get("parent_incident_id"), "s_grace-inc-0001")

        # 8. Retrocompatibilite et parsing telemetry_dev v3 (compagnons + dialogue actif)
        v3_raw = (
            "tick=12345\r\n"
            "ingame=1\r\n"
            "paused=1\r\n"
            "pause_mask=2\r\n"
            "solo=0\r\n"
            "hud_visible=0\r\n"
            "hud_bar_active=0\r\n"
            "gui_panels=2\r\n"
            "module=103per\r\n"
            "leader_valid=1\r\n"
            "combat=0\r\n"
            "leader_x_mm=12500\r\n"
            "leader_y_mm=-3400\r\n"
            "leader_z_mm=0\r\n"
            "leader_ox_milli=1000\r\n"
            "leader_oy_milli=0\r\n"
            "leader_hp=48\r\n"
            "leader_hp_max=60\r\n"
            "leader_fp=35\r\n"
            "leader_fp_max=40\r\n"
            "target_valid=0\r\n"
            "party_count=2\r\n"
            "party1_valid=1\r\n"
            "party1_name=Kreia\r\n"
            "party1_hp=42\r\n"
            "party1_hp_max=45\r\n"
            "party1_fp=70\r\n"
            "party1_fp_max=80\r\n"
            "party1_x_mm=11000\r\n"
            "party1_y_mm=-3000\r\n"
            "party1_combat=0\r\n"
            "party2_valid=0\r\n"
            "dlg_active=1\r\n"
            "dlg_speaker=Kreia\r\n"
            "dlg_text=Ecoutez attentivement ce qui nous entoure.\r\n"
            "dlg_reply_count=2\r\n"
            "dlg_reply_1=Que voulez-vous dire ?\r\n"
            "dlg_reply_2=Continuons d'avancer.\r\n"
        ).encode("cp1252")
        # Verification exacte sur un snapshot identique a l'emulation Unicorn v3 (dialog_p + computer_p + party1/party2)
        v3_comp_raw = (
            v3_raw.decode("cp1252")
            .replace("dlg_speaker=Kreia", "dlg_speaker=")
            .replace("party2_valid=0", "party2_valid=1\r\nparty2_name=atton\r\nparty2_hp=70\r\nparty2_hp_max=90\r\nparty2_fp=20\r\nparty2_fp_max=40\r\nparty2_x_mm=1500\r\nparty2_y_mm=-2250\r\nparty2_combat=1")
        ).encode("cp1252")
        parsed_comp = drv._snapshot_fields(v3_comp_raw)
        self.assertEqual(parsed_comp.get("party2_name"), "atton")
        self.assertEqual(parsed_comp.get("dlg_speaker"), "")

    def test_wave2_v3_tactics_exploration_memory_and_continuous(self) -> None:
        import driver.kotor2_driver as drv
        from core.basalt_manager import MockScriptedBackend
        from core.handoff import HandoffReport
        from core.paths import STOP_REQUEST_PATH
        from core.relay import SequentialRelayOrchestrator
        from core.specialist_runner import load_nest_module
        from core.tactics_memory import TacticsMemory

        # 1. DialogueController : court-circuit 0-LLM sur dlg_reply_count == 0 + escalade computer_p
        dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        llm_calls = 0

        class CountingDlgBackend:
            def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                nonlocal llm_calls
                del kwargs
                llm_calls += 1
                return {"thought": "Choix 2", "action": "reply", "choice": 2}

        class V3VoiceThenChoiceAdapter:
            def __init__(self) -> None:
                self.step = 0
                self.executed: list[tuple[str, dict[str, Any]]] = []

            def observe(self) -> dict[str, Any]:
                self.step += 1
                if self.step == 1:
                    # Replique vocale sans choix -> doit avancer sans appeler le LLM !
                    return {
                        "ui_mode": "DIALOGUE_OR_CUTSCENE",
                        "game_state": {"fresh": True, "ingame": True, "dlg_active": True, "dlg_speaker": "Kreia", "dlg_text": "Phrase 1", "dlg_reply_count": 0, "dlg_replies": []},
                    }
                if self.step == 2:
                    # Vrai choix -> doit appeler le LLM 1 seule fois
                    return {
                        "ui_mode": "DIALOGUE_OR_CUTSCENE",
                        "game_state": {"fresh": True, "ingame": True, "dlg_active": True, "dlg_speaker": "Kreia", "dlg_text": "Phrase 2", "dlg_reply_count": 2, "dlg_replies": ["1. Oui", "2. Non"]},
                    }
                return {"ui_mode": "HUD_INGAME", "game_state": {"fresh": True, "ingame": True, "dlg_active": False}}

            def execute(self, action: str, args: dict[str, Any]) -> None:
                self.executed.append((action, args))

        v3_ad = V3VoiceThenChoiceAdapter()
        d_res = dlg_mod.DialogueController(CountingDlgBackend(), max_turns=5, driver_adapter=v3_ad).run()
        self.assertTrue(d_res["ok"])
        self.assertEqual(d_res["status"], "DIALOGUE_ENDED")
        self.assertEqual(llm_calls, 1, "La replique vocale dlg_reply_count=0 ne devait faire aucun appel LLM")
        self.assertEqual(v3_ad.executed, [("press", {"key": "space"}), ("press", {"key": "2"})])

        # Detection terminal computer_p -> TERMINAL_OR_PUZZLE_DETECTED
        class TerminalAdapter:
            def observe(self) -> dict[str, Any]:
                return {
                    "ui_mode": "DIALOGUE_OR_CUTSCENE",
                    "game_state": {
                        "fresh": True,
                        "ingame": True,
                        "dlg_active": True,
                        "dlg_speaker": "",
                        "dlg_text": "TERMINAL DE SÉCURITÉ PERAGUS",
                        "dlg_reply_count": 2,
                        "dlg_replies": ["1. Ouvrir verrou porte", "2. Déconnexion"],
                    },
                }

            def execute(self, action: str, args: dict[str, Any]) -> None:
                del action, args

        term_res = dlg_mod.DialogueController(CountingDlgBackend(), escalate_terminals=True, driver_adapter=TerminalAdapter()).run()
        self.assertEqual(term_res["status"], "TERMINAL_OR_PUZZLE_DETECTED")

        # 2. Tactique multi-compagnons + obstruction porte + reprise PARTY_WIPED
        combat_mod = load_nest_module("Joueur", "content/combat_tactics.py")
        tc = combat_mod.TacticalCombatController()
        t_comp = tc.choose_next_tactic(
            {"hp": 90, "max_hp": 100, "solo": False, "party_members": [{"slot": 1, "name": "Atton", "hp": 12, "max_hp": 80}]}
        )
        self.assertEqual(t_comp["kind"], "switch_party_heal")
        self.assertEqual(t_comp["key"], "tab")
        t_wipe = tc.choose_next_tactic(
            {"hp": 0, "max_hp": 100, "party_members": [{"slot": 1, "name": "Atton", "hp": 0, "max_hp": 80}]}
        )
        self.assertEqual(t_wipe["kind"], "party_wiped")

        # Detection compagnon bloquant devant le leader vs derriere
        self.assertTrue(
            drv._is_companion_blocking_ahead(
                {"solo": False, "x": 0.0, "y": 0.0, "ox": 1.0, "oy": 0.0, "party_members": [{"x": 0.9, "y": 0.1}]}
            )
        )
        self.assertFalse(
            drv._is_companion_blocking_ahead(
                {"solo": False, "x": 0.0, "y": 0.0, "ox": 1.0, "oy": 0.0, "party_members": [{"x": -1.0, "y": 0.0}]}
            )
        )

        # Rechargement automatique sur PARTY_WIPED dans player_agent
        player_mod = load_nest_module("Joueur", "content/player_agent.py")
        wipe_exec: list[tuple[str, dict[str, Any]]] = []

        class WipeAdapter:
            def observe(self) -> dict[str, Any]:
                return {
                    "ui_mode": "MODAL_GUI",
                    "game_state": {"fresh": True, "ingame": True, "module": "005ebo", "hp": 0, "max_hp": 100, "party_members": [{"hp": 0, "max_hp": 60}]},
                }

            def execute(self, action: str, args: dict[str, Any]) -> None:
                wipe_exec.append((action, args))

        wipe_rep = player_mod.run_player_turn(
            backend=MockScriptedBackend(responses={"Joueur": [{"actions": [{"action": "done"}]}]}),
            session_id="s_wipe",
            next_seq=1,
            max_steps=2,
            driver_adapter=WipeAdapter(),
        )
        self.assertEqual(wipe_rep.status, "ESCALATE")
        self.assertTrue(wipe_rep.data.get("reloaded_after_wipe"))
        self.assertEqual(wipe_exec[0][0], "macro")
        self.assertEqual(wipe_exec[0][1]["name"], "load_first_save")

        # 3. Navigation fusionnee avec sauvegarde + ExplorationTracker
        nav_mod = _load_tools_module("Navigation")
        nav_merged = nav_mod.rebuild_live_module_map("005EBO", save_name="avant-combat")
        self.assertTrue(nav_merged["ok"])
        self.assertIn("+save:", nav_merged.get("source", ""))
        diag_comp = nav_mod.diagnose_movement_block(
            [[10.0, 10.0], [10.05, 10.02], [10.02, 10.01]],
            solo_mode=False,
            party_members=[{"slot": 1, "name": "Kreia", "x": 10.6, "y": 10.1}],
        )
        self.assertEqual(diag_comp["diagnosis"], "CONFIRMED_COMPANION_BLOCK")
        self.assertEqual(diag_comp.get("blocking_companion"), "Kreia")

        exp_mod = load_nest_module("Joueur", "content/exploration_tracker.py")
        with tempfile.TemporaryDirectory() as td:
            exp = exp_mod.ExplorationTracker("s_exp", sessions_dir=td)
            exp.record_sector("103per", "G5")
            exp.mark_looted("103per", "plc_locker01")
            exp.mark_locked("103per", "door_sec01")
            brief = exp.format_prompt_brief(
                "103per",
                pois=[
                    {"kind": "container", "tag": "plc_locker01", "x": 1.0, "y": 1.0, "sector": "G5"},
                    {"kind": "terminal", "tag": "term_main", "x": 3.0, "y": 4.0, "sector": "H6"},
                ],
                px=0.0,
                py=0.0,
            )
            self.assertIn("G5", brief)
            self.assertIn("term_main", brief)

            # 4. TacticsMemory + Resolveur sans prefill Vision sur dlg_active=1
            mem = TacticsMemory(path=Path(td) / "tactics_mem.json")
            solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
            seen_solver_prompts: list[tuple[str, str | None]] = []

            class SolverInspectBackend:
                def chat_json(self, system_prompt: str, user_text: str, image_path: Any = None, **kwargs: Any) -> dict[str, Any]:
                    del system_prompt, kwargs
                    seen_solver_prompts.append((user_text, str(image_path) if image_path else None))
                    return {
                        "thought": "Code connu",
                        "decision": "resume_player",
                        "directive": "Entrer le code 3-1-2 sur le terminal.",
                        "directive_ttl_steps": 3,
                    }

            dummy_png = Path(td) / "fake_shot.png"
            dummy_png.write_bytes(b"fakepng")
            solver_mod.run_solver_turn(
                backend=SolverInspectBackend(),
                input_report=HandoffReport(
                    session_id="s_mem",
                    seq=3,
                    from_nest="Enigmes",
                    to_nest="Resolveur",
                    incident_id="inc_term",
                    reason="Terminal hangar Peragus verrouillé",
                    screenshot_path=str(dummy_png),
                    game_state={"module": "103per", "dlg_active": True, "dlg_text": "Terminal hangar", "dlg_replies": ["1. Code"]},
                ),
                consulted_reports=[HandoffReport(from_nest="Enigmes", to_nest="Resolveur", summary_md="Code = 3-1-2")],
                tactics_memory=mem,
            )
            # Pas d'image envoyee au backend quand dlg_active fournit deja le texte moteur !
            self.assertIsNone(seen_solver_prompts[-1][1])

            # Second incident similaire dans 103per -> la memoire tactique est injectee des le 1er tour !
            solver_mod.run_solver_turn(
                backend=SolverInspectBackend(),
                input_report=HandoffReport(
                    session_id="s_mem2",
                    seq=1,
                    from_nest="Joueur",
                    to_nest="Resolveur",
                    incident_id="inc_term2",
                    reason="Terminal hangar Peragus demande un code",
                    game_state={"module": "103per"},
                ),
                consulted_reports=[],
                tactics_memory=mem,
            )
            self.assertIn("3-1-2", seen_solver_prompts[-1][0])

            # 5. Mode continu Joueur -> Joueur (0 reveil Resolveur) + arret propre via STOP_REQUEST_PATH
            STOP_REQUEST_PATH.unlink(missing_ok=True)
            try:
                cont_backend = MockScriptedBackend(
                    responses={
                        "Joueur": [
                            {"actions": [{"action": "wait", "args": {"seconds": 0.1}}]},
                            {"actions": [{"action": "done", "args": {"summary": "2e tranche terminee"}}]},
                        ]
                    },
                    default_nest="Joueur",
                )
                orch = SequentialRelayOrchestrator(
                    backend_mode="mock",
                    isolate_processes=False,
                    max_relay_hops=5,
                    max_player_steps=1,
                    dry_run=True,
                    continuous=True,
                    mock_backend=cont_backend,
                )
                res_cont = orch.run(start_nest="Joueur", session_id=f"test_cont_{os.getpid()}")
                self.assertEqual(res_cont["status"], "DONE")
                self.assertEqual(res_cont["hops"], 2)
                self.assertEqual(res_cont["reports"][0]["to_nest"], "Joueur")
                self.assertEqual(res_cont["reports"][0]["status"], "CONTINUE")

                # Test sentinelle STOP_REQUEST_PATH
                STOP_REQUEST_PATH.write_text("stop\n", encoding="utf-8")
                res_stop = orch.run(start_nest="Joueur", session_id=f"test_stop_{os.getpid()}")
                self.assertEqual(res_stop["status"], "STOPPED_BY_USER")
                self.assertFalse(STOP_REQUEST_PATH.exists())

                # 6. Kill-switch clavier global F12 / Pause dans kotor2_driver_server
                import driver.kotor2_driver_server as drv_srv

                self.assertEqual(drv_srv.VK_F12, 0x7B)
                self.assertEqual(drv_srv.VK_PAUSE, 0x13)
                st_trig = drv_srv.trigger_emergency_stop("hotkey:F12", finalize=False)
                self.assertTrue(st_trig["stopped"])
                self.assertTrue(drv_srv.is_stop_requested())
                self.assertTrue(STOP_REQUEST_PATH.is_file())
                st_clr = drv_srv.clear_emergency_stop()
                self.assertFalse(st_clr["stopped"])
                self.assertFalse(drv_srv.is_stop_requested())
                self.assertFalse(STOP_REQUEST_PATH.exists())
            finally:
                STOP_REQUEST_PATH.unlink(missing_ok=True)

    def test_routing_unknown_screen(self) -> None:
        """Ecran inconnu : le Joueur va directement au Sondeur ; le Resolveur peut l'y envoyer et ne boucle plus."""
        import shutil

        from core.basalt_manager import MockScriptedBackend
        from core.handoff import HandoffReport, write_report
        from core.paths import SESSIONS_DIR
        from core.specialist_runner import load_nest_module
        from nests.Joueur.content.stuck_detector import StuckDetector

        player_mod = load_nest_module("Joueur", "content/player_agent.py")
        solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")

        class RecBackend:
            def __init__(self, response: dict[str, Any]) -> None:
                self.response = response
                self.prompts: list[str] = []

            def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                self.prompts.append(str(kwargs.get("user_text")))
                return dict(self.response)

        no_telemetry = {"available": True, "fresh": False, "raw": {}}
        det = StuckDetector()

        def evaluate(mode: str, **kw: Any) -> dict[str, str] | None:
            return det.evaluate(
                gs=no_telemetry,
                screen_diff_pct=None,
                action_history=[],
                feedback_lines="",
                combat_lines="",
                ui_mode=mode,
                error_count=0,
                **kw,
            )

        # 1. Detecteur : ecran hors partie sans telemetrie (le cas reel, ou ingame est absent)
        self.assertEqual(evaluate("CHARGEN")["trigger"], "UNKNOWN_SCREEN")
        self.assertEqual(evaluate("CHARGEN")["suggested_nest"], "Sondeur")
        self.assertIsNone(evaluate("CHARGEN", screen_known=True))
        self.assertIsNone(evaluate("CHARGEN", grace_active=True))
        self.assertEqual(evaluate("MAIN_MENU")["trigger"], "CHARGEN_OR_MAIN_MENU")
        self.assertEqual(evaluate("MODAL_GUI", screen_known=False)["suggested_nest"], "Sondeur")
        self.assertEqual(evaluate("MODAL_GUI", screen_known=True)["suggested_nest"], "Resolveur")

        # 2. Joueur : l'escalade automatique va au Sondeur, avec l'objectif en question
        class UnknownScreenAdapter:
            def observe(self) -> dict[str, Any]:
                return {"game_state": dict(no_telemetry), "ui_mode": "CHARGEN"}

            def execute(self, action: str, args: dict[str, Any]) -> None:
                del action, args

        rep = player_mod.run_player_turn(
            backend=MockScriptedBackend(responses={"Joueur": [{"actions": [{"action": "wait", "args": {"seconds": 0.1}}]}]}),
            input_report=None,
            session_id=f"test_route_{os.getpid()}",
            next_seq=1,
            max_steps=3,
            driver_adapter=UnknownScreenAdapter(),
        )
        self.assertEqual(rep.to_nest, "Sondeur")
        self.assertEqual(rep.status, "ESCALATE")
        self.assertIn("commandes", rep.question)
        self.assertIsNone(rep.data.get("screen_known"))

        # 3. Resolveur : signale l'ecran inconnu et peut consulter le Sondeur
        sid = f"test_motif_{os.getpid()}"
        sdir = SESSIONS_DIR / sid
        shutil.rmtree(sdir, ignore_errors=True)
        try:
            reason_a = "Écran de création de personnage inattendu et télémétrie moteur absente."
            escalation = HandoffReport(
                session_id=sid, seq=1, from_nest="Joueur", to_nest="Resolveur", incident_id=f"{sid}-inc-0001",
                status="ESCALATE", reason=reason_a, game_state=no_telemetry,
                data={"ui_mode": "CHARGEN", "screen_known": False},
            )
            write_report(escalation)
            backend = RecBackend({"thought": "ecran inconnu", "decision": "consult_nest", "nest": "Sondeur", "question": "?"})
            out = solver_mod.run_solver_turn(backend, escalation, session_id=sid, next_seq=2, dry_run=True)
            self.assertEqual(out.to_nest, "Sondeur")
            self.assertEqual(out.status, "CONSULT")
            self.assertEqual(out.question, reason_a)
            self.assertIn("ÉCRAN INCONNU", backend.prompts[0])
            self.assertNotIn("MOTIF D'ESCALADE", backend.prompts[0])

            # La reponse du Sondeur revient au Resolveur, qui transmet la connaissance au Joueur
            sondeur_reply = HandoffReport(
                session_id=sid, seq=3, from_nest="Sondeur", to_nest="Resolveur", incident_id=f"{sid}-inc-0001",
                status="RESUME", reason="Ecran explore en 3 essai(s) : RESOLVED",
                directive="touche down -> selectionne la ligne du dessous\ntouche right -> augmente la valeur",
            )
            backend = RecBackend({"thought": "on applique", "decision": "resume_player", "directive": "Regler les valeurs puis valider."})
            out = solver_mod.run_solver_turn(backend, sondeur_reply, session_id=sid, next_seq=4, dry_run=True)
            self.assertEqual(out.to_nest, "Joueur")
            self.assertIn("touche down -> selectionne la ligne du dessous", out.directive)
            self.assertIn("Regler les valeurs puis valider.", out.directive)
            self.assertLessEqual(len(out.directive.splitlines()), 12)
            self.assertIn(reason_a, backend.prompts[0])

            # 4. Motif repete 3 fois sans que le Sondeur ait ete essaye : consultation du Sondeur imposee
            write_report(HandoffReport(session_id=sid, seq=5, from_nest="Joueur", to_nest="Resolveur", incident_id=f"{sid}-inc-0005", status="ESCALATE", reason="Écran de création de personnage inattendu, télémétrie indisponible.", data={"screen_known": False}))
            third = HandoffReport(session_id=sid, seq=6, from_nest="Joueur", to_nest="Resolveur", incident_id=f"{sid}-inc-0006", status="ESCALATE", reason="Ecran de creation de personnage, telemetrie moteur absente encore.", data={"screen_known": False})
            write_report(third)
            self.assertEqual(solver_mod.motif_repetition(sid, third.reason)[:1], (3,))
            backend = RecBackend({"thought": "reessayons Regles-Jeu", "decision": "consult_nest", "nest": "Regles-Jeu"})
            out = solver_mod.run_solver_turn(backend, third, session_id=sid, next_seq=7, dry_run=True)
            self.assertEqual(out.to_nest, "Sondeur")
            self.assertIn("Motif répété", out.summary_md)

            # 5. Motif repete alors que le Sondeur a repondu sans succes : arret pour intervention humaine
            write_report(HandoffReport(session_id=sid, seq=8, from_nest="Sondeur", to_nest="Resolveur", incident_id=f"{sid}-inc-0006", status="RESUME", directive=""))
            write_report(HandoffReport(session_id=sid, seq=9, from_nest="Joueur", to_nest="Resolveur", incident_id=f"{sid}-inc-0009", status="ESCALATE", reason="Écran de création de personnage inattendu, télémétrie absente, actions sans effet.", data={"screen_known": True}))
            fourth = HandoffReport(session_id=sid, seq=10, from_nest="Joueur", to_nest="Resolveur", incident_id=f"{sid}-inc-0010", status="ESCALATE", reason="Ecran de creation de personnage inattendu : telemetrie absente et aucune progression.", data={"screen_known": True})
            backend = RecBackend({"thought": "reessayons Enigmes", "decision": "consult_nest", "nest": "Enigmes"})
            out = solver_mod.run_solver_turn(backend, fourth, session_id=sid, next_seq=11, dry_run=True)
            self.assertEqual(out.to_nest, "Organisateur")
            self.assertEqual(out.status, "BLOCKED")
            self.assertIn("intervention humaine", out.reason)
        finally:
            shutil.rmtree(sdir, ignore_errors=True)

    def test_sondeur_center(self) -> None:
        """Centre de reflexion : mesure d'une touche, memoire d'interface, appel depuis la creation et le relais."""
        import shutil

        import driver.kotor2_driver as drv
        from core.basalt_manager import MockScriptedBackend
        from core.handoff import HandoffReport
        from core.paths import SESSIONS_DIR, UI_KNOWLEDGE_PATH
        from core.run_nest_agent import execute_nest_turn
        from core.specialist_runner import load_nest_module
        from core.ui_knowledge import UIKnowledge
        from PIL import Image, ImageDraw

        sondeur = load_nest_module("Sondeur", "content/probe_agent.py")
        chargen_mod = load_nest_module("Joueur", "content/chargen_controller.py")
        self.assertEqual(set(sondeur.ALLOWED_KEYS) & {"esc", "space"}, set())

        tmp = Path(tempfile.mkdtemp(prefix="k2_sondeur_"))
        knowledge_before = UI_KNOWLEDGE_PATH.exists()
        try:
            kpath = tmp / "ui_knowledge.json"
            knowledge = UIKnowledge(path=kpath)

            # 1. Mesure objective : la zone changee est localisee, l'ecran identique ne l'est pas
            base = Image.new("RGB", (1024, 768), (10, 30, 20))
            ImageDraw.Draw(base).rectangle((520, 440, 920, 700), fill=(0, 120, 100))
            after = base.copy()
            ImageDraw.Draw(after).rectangle((700, 500, 760, 530), fill=(255, 255, 255))
            change = drv.screen_change(base, after)
            self.assertGreaterEqual(change["changed_cells"], 1)
            x0, y0, x1, y1 = change["bbox"]
            self.assertTrue(640 <= x0 <= 700 and 760 <= x1 <= 768 and 448 <= y0 <= 500 and 530 <= y1 <= 576, change["bbox"])
            self.assertIsNone(drv.screen_change(base, base)["bbox"])
            comparison = drv.build_probe_comparison(base, after, "down", change)
            self.assertGreater(comparison.width, 200)

            # Une zone animee en permanence (brume, modele 3D) est ecartee grace a la mesure de bruit
            def frame(ui_changed: bool) -> Image.Image:
                img = base.copy()
                px = img.load()
                rng = random.Random()
                for py in range(240, 660, 2):
                    for px_x in range(110, 500, 2):
                        px[px_x, py] = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
                if ui_changed:
                    ImageDraw.Draw(img).rectangle((700, 500, 760, 530), fill=(255, 255, 255))
                return img

            noise = drv.screen_change(frame(False), frame(False))
            self.assertGreater(noise["changed_cells"], 5)
            with_noise = drv.screen_change(frame(False), frame(True), noise=noise)
            self.assertEqual(sorted((c["row"], c["col"]) for c in with_noise["cells_all"]), [(7, 10), (7, 11), (8, 10), (8, 11)])

            # 2. Memoire d'interface : meme ecran malgre un bouton change, ecrans distincts sinon, confirmations
            entry, created = knowledge.ensure_screen(base, "ecran test")
            self.assertTrue(created)
            same, created_again = knowledge.ensure_screen(after)
            self.assertFalse(created_again)
            self.assertEqual(same["id"], entry["id"])
            other, _ = knowledge.ensure_screen(Image.new("RGB", (1024, 768), (200, 200, 200)))
            self.assertNotEqual(other["id"], entry["id"])
            knowledge.learn(entry["id"], key="right", effect="augmente la valeur")
            knowledge.learn(entry["id"], key="right", effect="augmente la valeur")
            knowledge.learn(entry["id"], key="down", effect="selectionne la ligne suivante")
            reloaded = UIKnowledge(path=kpath).match(after)[0]
            text = UIKnowledge.format_for_prompt(reloaded)
            self.assertIn("touche right -> augmente la valeur (confirme 2x)", text)
            self.assertIn("touche down -> selectionne la ligne suivante", text)

            class FakeProbeDriver:
                def __init__(self) -> None:
                    self.probed: list[str] = []

                def capture(self) -> Image.Image:
                    return base

                def probe(self, key: str) -> dict[str, Any]:
                    self.probed.append(key)
                    img = base.copy()
                    ImageDraw.Draw(img).rectangle((700, 500, 760, 530), fill=(255, 255, 255))
                    ch = drv.screen_change(base, img)
                    return {"ok": True, "key": key, "change": ch, "comparison_image": drv.build_probe_comparison(base, img, key, ch)}

            class RecBackend:
                def __init__(self, responses: list[dict[str, Any]]) -> None:
                    self.responses = list(responses)
                    self.images: list[Any] = []
                    self.prompts: list[str] = []

                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    self.images.append(kwargs.get("image_b64"))
                    self.prompts.append(str(kwargs.get("user_text")))
                    return self.responses.pop(0)

            # 3. Boucle d'exploration : touche esc refusee, une sonde, conclusion enregistree, arret sur done
            driver = FakeProbeDriver()
            backend = RecBackend(
                [
                    {"thought": "test esc", "learned": [], "next_key": "esc"},
                    {"thought": "testons down", "learned": [], "next_key": "down"},
                    {
                        "thought": "down selectionne la ligne suivante",
                        "learned": [{"key": "down", "effect": "selectionne la ligne du dessous"}],
                        "next_key": None,
                        "done": True,
                    },
                ]
            )
            sid = f"test_sondeur_{os.getpid()}"
            res = sondeur.explore_screen(backend, objective="comprendre l'ecran", probe_driver=driver, knowledge=knowledge, max_probes=6, session_id=sid)
            self.assertEqual(res["status"], "RESOLVED")
            self.assertEqual(res["probes"], 1)
            self.assertEqual(driver.probed, ["down"])
            self.assertIn("refusee", res["history"][0])
            self.assertIn("essai 2 : down ->", backend.prompts[2])
            self.assertIn("zones touchees", backend.prompts[2])
            # Les deux premiers tours voient l'ecran entier, le troisieme l'image AVANT|APRES de la sonde
            self.assertEqual(backend.images[1], backend.images[0])
            self.assertNotEqual(backend.images[2], backend.images[0])
            self.assertIn("touche down -> selectionne la ligne du dessous", res["knowledge_text"])
            self.assertTrue((SESSIONS_DIR / sid / sondeur.JOURNAL_NAME).is_file())

            # 4. Tour du relais : le Sondeur renvoie RESUME a l'appelant avec la connaissance en directive
            done_backend = RecBackend([{"thought": "Bas change la ligne", "learned": [], "next_key": None, "done": True}])
            report, _path = execute_nest_turn(
                "Sondeur",
                session_id=sid,
                seq=4,
                input_report=HandoffReport(session_id=sid, seq=3, from_nest="Joueur", to_nest="Sondeur", status="ESCALATE", reason="Comprendre l'ecran des dons"),
                backend=done_backend,
                dry_run=True,
            )
            # Sans ecran (dry-run sans adaptateur) : aucune connaissance, seulement la marche a suivre
            self.assertEqual(report.from_nest, "Sondeur")
            self.assertEqual(report.to_nest, "Joueur")
            self.assertEqual(report.status, "RESUME")
            self.assertIn("Marche a suivre : Bas change la ligne", report.directive)
            self.assertEqual(report.data["probes"], 0)

            # Avec l'ecran reellement capturable : la connaissance de l'ecran est renvoyee en directive
            done_backend2 = RecBackend([{"thought": "C'est compris", "learned": [], "next_key": None, "done": True}])
            report = sondeur.run_sondeur_turn(
                done_backend2,
                input_report=HandoffReport(session_id=sid, seq=5, from_nest="Joueur", to_nest="Sondeur", status="ESCALATE", reason="Comprendre l'ecran des caracteristiques"),
                session_id=sid,
                next_seq=6,
                driver_adapter=FakeProbeDriver(),
                knowledge=knowledge,
            )
            self.assertIn("touche down -> selectionne la ligne du dessous", report.directive)
            self.assertIn("C'est compris", report.directive)

            # 5. Creation de personnage : meme action repetee sans changement d'ecran -> Sondeur appele
            class StagnantAdapter:
                def __init__(self) -> None:
                    self.probe_driver = FakeProbeDriver()
                    self.ui_knowledge = UIKnowledge(path=tmp / "ui_knowledge_chargen.json")
                    self.executed: list[str] = []

                def observe(self) -> dict[str, Any]:
                    return {"game_state": {"fresh": True, "ingame": False, "leader_valid": False}, "ui_mode": "CHARGEN", "image": base}

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    del args
                    self.executed.append(action)

            adapter = StagnantAdapter()
            click = {"actions": [{"action": "click", "args": {"x": 480, "y": 458}}]}
            ctrl = chargen_mod.CharacterCreationController(
                backend=MockScriptedBackend(
                    responses={
                        "Joueur": [click] * 8,
                        "Sondeur": [
                            {
                                "thought": "Bas change la ligne",
                                "learned": [{"key": "down", "effect": "selectionne la ligne du dessous"}],
                                "next_key": None,
                                "done": True,
                            }
                        ],
                    },
                    default_nest="Joueur",
                ),
                max_steps=6,
                driver_adapter=adapter,
            )
            res_stag = ctrl.run()
            self.assertEqual(res_stag["status"], "MAX_STEPS_REACHED")
            journal_lines = (ctrl.session_dir / chargen_mod.CHARGEN_JOURNAL_NAME).read_text(encoding="utf-8").splitlines()
            events = [json.loads(line) for line in journal_lines]
            self.assertEqual([e["event"] for e in events].count("stagnation"), 1)
            self.assertEqual([e["event"] for e in events].count("sondeur_end"), 1)
            self.assertEqual(adapter.probe_driver.probed, [])
            self.assertIn("touche down -> selectionne la ligne du dessous", adapter.ui_knowledge.format_for_prompt(adapter.ui_knowledge.match(base)[0]))
            self.assertEqual(adapter.executed, ["click"] * 5)

            # 6. Sondeur : first_key s'execute immediatement (0 appel Vision gaspille) + re-sync sur changement d'ecran
            screen2 = Image.new("RGB", (1024, 768), (220, 220, 220))

            class SwitchingProbeDriver:
                def __init__(self) -> None:
                    self.current = base
                    self.probed: list[str] = []

                def capture(self) -> Image.Image:
                    return self.current

                def probe(self, key: str) -> dict[str, Any]:
                    self.probed.append(key)
                    prev = self.current
                    self.current = screen2
                    ch = drv.screen_change(prev, screen2)
                    return {"ok": True, "key": key, "change": ch, "after_image": screen2, "comparison_image": drv.build_probe_comparison(prev, screen2, key, ch)}

            sw_drv = SwitchingProbeDriver()
            sw_backend = RecBackend([{"thought": "Ecran suivant atteint", "learned": [{"key": "down", "effect": "navigue ecran 2"}], "next_key": None, "done": True}])
            sw_know = UIKnowledge(path=tmp / "ui_knowledge_switch.json")
            sw_res = sondeur.explore_screen(
                sw_backend,
                objective="tester enter",
                probe_driver=sw_drv,
                knowledge=sw_know,
                max_probes=4,
                first_key="enter",
            )
            self.assertEqual(sw_drv.probed, ["enter"])
            self.assertEqual(len(sw_backend.prompts), 1, "first_key devait eviter un 1er appel Vision avant la sonde")
            self.assertIn("changement d'ecran detecte", "\n".join(sw_res["history"]))
            # La conclusion 'down' doit etre rangee sous screen2, et 'enter' sous base !
            e_base = sw_know.match(base)[0]
            e_sc2 = sw_know.match(screen2)[0]
            self.assertIsNotNone(e_base)
            self.assertIsNotNone(e_sc2)
            self.assertNotEqual(e_base["id"], e_sc2["id"])
            self.assertIn("fait basculer", UIKnowledge.format_for_prompt(e_base))
            self.assertIn("navigue ecran 2", UIKnowledge.format_for_prompt(e_sc2))

            # 7. motif_repetition filtre par module (pas de faux BLOCKED entre modules distincts)
            solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
            from core.handoff import write_report

            sid_mod = f"test_mod_motif_{os.getpid()}"
            sdir_mod = SESSIONS_DIR / sid_mod
            shutil.rmtree(sdir_mod, ignore_errors=True)
            try:
                for idx_m, mod_name in enumerate(("101per", "102per", "103per"), start=1):
                    write_report(
                        HandoffReport(
                            session_id=sid_mod,
                            seq=idx_m,
                            from_nest="Joueur",
                            to_nest="Resolveur",
                            incident_id=f"{sid_mod}-inc-{idx_m:04d}",
                            status="ESCALATE",
                            reason="Porte verrouillée détectée dans feedback_log.txt.",
                            game_state={"module": mod_name},
                        )
                    )
                self.assertEqual(solver_mod.motif_repetition(sid_mod, "Porte verrouillée détectée.", module="103per")[0], 1)
            finally:
                shutil.rmtree(sdir_mod, ignore_errors=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            self.assertEqual(UI_KNOWLEDGE_PATH.exists(), knowledge_before)

    def test_emergency_stop_is_clean(self) -> None:
        """F12 / Pause : mise en securite du jeu + aucune action executee apres l'arret."""
        from unittest import mock

        import driver.kotor2_driver as drv
        import driver.kotor2_driver_server as drv_srv
        from core.paths import SESSIONS_DIR, STOP_REQUEST_PATH
        from core.specialist_runner import load_nest_module

        player_mod = load_nest_module("Joueur", "content/player_agent.py")
        STOP_REQUEST_PATH.unlink(missing_ok=True)
        try:
            # 1. Mise en securite : touches relachees puis pause du jeu, sans passer par les routes bloquees
            unpaused = {"fresh": True, "ingame": True, "leader_valid": True, "module": "103per", "paused": False, "pause_mask": 0, "hud_visible": True}
            drv_srv.trigger_emergency_stop("hotkey:Pause", finalize=False)
            with (
                mock.patch.object(drv_srv.drv, "release_all_inputs", return_value=7) as rel,
                mock.patch.object(drv_srv.drv, "read_game_state", return_value=unpaused),
                mock.patch.object(drv_srv.drv, "_set_pause", return_value={"paused": True}) as setp,
            ):
                drv_srv._finalize_stop("hotkey:Pause")
            fin = drv_srv._STOP_STATE["finalize"]
            self.assertEqual(fin["repause"], "paused")
            rel.assert_called_once_with()
            setp.assert_called_once()
            self.assertEqual(setp.call_args.args[1], True)

            # Jeu deja en pause ou hors jeu : aucune touche envoyee
            drv_srv.trigger_emergency_stop("hotkey:F12", finalize=False)
            with (
                mock.patch.object(drv_srv.drv, "release_all_inputs", return_value=7),
                mock.patch.object(drv_srv.drv, "read_game_state", return_value={**unpaused, "paused": True, "pause_mask": 2}),
                mock.patch.object(drv_srv.drv, "_set_pause") as setp,
            ):
                drv_srv._finalize_stop("hotkey:F12")
            self.assertEqual(drv_srv._STOP_STATE["finalize"]["repause"], "not_needed")
            setp.assert_not_called()

            # Rearmage (/resume) pendant l'attente : la mise en securite est annulee
            drv_srv.trigger_emergency_stop("hotkey:F12", finalize=False)
            drv_srv.clear_emergency_stop()
            with (
                mock.patch.object(drv_srv.drv, "release_all_inputs") as rel,
                mock.patch.object(drv_srv.drv, "_set_pause") as setp,
                mock.patch.object(drv_srv.drv, "read_game_state", return_value=unpaused),
            ):
                drv_srv._finalize_stop("hotkey:F12")
            rel.assert_not_called()
            setp.assert_not_called()
            self.assertIsNone(drv_srv._STOP_STATE["finalize"])

            # 2. Arret survenu pendant l'appel Mistral : Joueur termine sans executer d'action
            class StopDuringCallBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    del kwargs
                    STOP_REQUEST_PATH.write_text("hotkey:F12\n", encoding="utf-8")
                    return {"thought": "Avancer", "actions": [{"action": "press", "args": {"key": "w"}}, {"action": "done"}]}

            executed: list[str] = []

            class HudAdapter:
                def observe(self) -> dict[str, Any]:
                    return {
                        "game_state": {"fresh": True, "ingame": True, "leader_valid": True, "module": "103per", "paused": True, "hud_visible": True},
                        "ui_mode": "HUD_INGAME",
                    }

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    del args
                    executed.append(action)

            rep = player_mod.run_player_turn(
                backend=StopDuringCallBackend(),
                input_report=None,
                session_id=f"test_stopllm_{os.getpid()}",
                next_seq=1,
                max_steps=3,
                driver_adapter=HudAdapter(),
            )
            self.assertEqual(rep.status, "DONE")
            self.assertEqual(rep.to_nest, "Organisateur")
            self.assertEqual(executed, [])

            # 3. Journal des actions du Joueur : decision puis arret, aucune action executee
            journal = SESSIONS_DIR / f"test_stopllm_{os.getpid()}" / player_mod.PLAYER_JOURNAL_NAME
            self.assertTrue(journal.is_file())
            types = [json.loads(line)["type"] for line in journal.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(types, ["decision", "stop"])
        finally:
            drv_srv.clear_emergency_stop()
            STOP_REQUEST_PATH.unlink(missing_ok=True)

    def test_closed_loop_learning_and_autonomy(self) -> None:
        """Boucles de retour TacticsMemory/UIKnowledge, Sondeur persistant, combat par ennemi, LevelUp & Dialogue anti-boucle."""
        import shutil
        from PIL import Image, ImageDraw

        from core.handoff import HandoffReport, write_report
        from core.paths import SESSIONS_DIR, STOP_REQUEST_PATH
        from core.specialist_runner import load_nest_module
        from core.tactics_memory import TacticsMemory
        from core.ui_knowledge import UIKnowledge

        tmp = Path(tempfile.mkdtemp(prefix="k2_learn_"))
        sid = f"test_learn_{os.getpid()}"
        sdir = SESSIONS_DIR / sid
        shutil.rmtree(sdir, ignore_errors=True)
        try:
            # 1. TacticsMemory : pending -> failed -> verified + combat_lessons par target_name
            tmem = TacticsMemory(path=tmp / "tactics_memory.json")
            tmem.record_resolution(
                module="101per",
                reason="Porte verrouillee en infirmerie",
                directive="Utiliser la console murale de securite.",
                specialists=["Enigmes"],
                incident_id="inc-01",
            )
            hits_pending = tmem.query_similar(module="101per", reason="Porte verrouillee")
            self.assertEqual(len(hits_pending), 1)
            self.assertEqual(hits_pending[0]["outcome"], "pending")
            self.assertIn("[EN TEST", TacticsMemory.format_for_prompt(hits_pending))

            self.assertTrue(tmem.mark_outcome("inc-01", succeeded=False, note="Bloque apres directive"))
            hits_failed = tmem.query_similar(module="101per", reason="Porte verrouillee")
            self.assertEqual(hits_failed[0]["outcome"], "failed")
            self.assertIn("À ÉVITER — A ÉCHOUÉ", TacticsMemory.format_for_prompt(hits_failed))

            self.assertTrue(tmem.mark_outcome("inc-01", succeeded=True, note="Passage debloque"))
            hits_ok = tmem.query_similar(module="101per", reason="Porte verrouillee")
            self.assertEqual(hits_ok[0]["outcome"], "verified")
            self.assertIn("[VALIDÉE", TacticsMemory.format_for_prompt(hits_ok))

            # 2. Combat par ennemi : apprentissage RD/RES puis contre immediat des le round 1
            combat_mod = load_nest_module("Joueur", "content/combat_tactics.py")
            ctrl_learn = combat_mod.TacticalCombatController(tactics_memory=tmem)
            gs_droid = {
                "combat": True,
                "hp_cur": 50,
                "hp_max": 50,
                "fp_cur": 30,
                "fp_max": 30,
                "target_name": "Droïde minier Mk II",
            }
            dr_logs = "\n".join(
                [
                    "[RD/RÉS] Droïde minier Mk II absorbe 10 dégâts.",
                    "[RD/RÉS] Droïde minier Mk II absorbe 8 dégâts.",
                ]
            )
            tac1 = ctrl_learn.choose_next_tactic(gs_droid, dr_logs)
            self.assertEqual(tac1["kind"], "counter_dr")
            lesson = tmem.get_combat_lesson("Droïde minier Mk II")
            self.assertIsNotNone(lesson)
            self.assertTrue(lesson["dr_observed"])

            # Nouvelle instance (nouveau combat) : zero ligne [RD/RÉS] encore vue, mais contre des le round 1 !
            ctrl_next = combat_mod.TacticalCombatController(tactics_memory=tmem)
            tac2 = ctrl_next.choose_next_tactic(gs_droid, "")
            self.assertEqual(tac2["kind"], "learned_counter_dr")

            # 3. UIKnowledge : invalidation (record_failure -> stale) puis restauration via learn()
            uk = UIKnowledge(path=tmp / "ui_knowledge.json")
            img_ui = Image.new("RGB", (1024, 768), (20, 40, 80))
            ImageDraw.Draw(img_ui).rectangle((100, 100, 400, 300), fill=(180, 180, 200))
            entry, _ = uk.ensure_screen(img_ui, "ecran competences")
            uk.learn(entry["id"], key="right", effect="ajoute 1 point")
            entry_after, _ = uk.match(img_ui)
            self.assertTrue(UIKnowledge.is_trusted(entry_after))
            self.assertIn("touche right", UIKnowledge.format_for_prompt(entry_after))

            uk.record_failure(entry["id"], reason="stagnation_1")
            uk.record_failure(entry["id"], reason="stagnation_2")
            reloaded, _ = uk.match(img_ui)
            self.assertFalse(UIKnowledge.is_trusted(reloaded))
            self.assertEqual(UIKnowledge.format_for_prompt(reloaded), "")

            uk.learn(entry["id"], key="down", effect="ligne suivante")
            reloaded2, _ = uk.match(img_ui)
            self.assertTrue(UIKnowledge.is_trusted(reloaded2))
            self.assertIn("touche down", UIKnowledge.format_for_prompt(reloaded2))

            # 4. Sondeur persistant dans player_agent : apres 2 tours Sondeur dans la session -> Resolveur
            player_mod = load_nest_module("Joueur", "content/player_agent.py")
            for idx_s in (1, 2):
                write_report(
                    HandoffReport(
                        session_id=sid,
                        seq=idx_s,
                        from_nest="Sondeur",
                        to_nest="Joueur",
                        incident_id=f"{sid}-inc-{idx_s:04d}",
                        status="RESUME",
                        reason="sondeur deja appele",
                    )
                )
            self.assertEqual(player_mod._count_session_sondeur_turns(sid), 2)

            class UnknownScreenAdapter:
                def observe(self) -> dict[str, Any]:
                    return {
                        "game_state": {"fresh": False, "ingame": False, "leader_valid": False, "module": ""},
                        "ui_mode": "UNKNOWN_SCREEN",
                    }

            class UnusedBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    raise AssertionError("Le backend ne devrait pas etre appele avant escalade UNKNOWN_SCREEN")

            rep_cap = player_mod.run_player_turn(
                backend=UnusedBackend(),
                input_report=None,
                session_id=sid,
                next_seq=3,
                max_steps=2,
                driver_adapter=UnknownScreenAdapter(),
            )
            self.assertEqual(rep_cap.status, "ESCALATE")
            self.assertEqual(rep_cap.to_nest, "Resolveur")

            # 5. LevelUpController : injection UIKnowledge + repeat sur press + arret propre STOP_REQUEST_PATH
            lvl_mod = load_nest_module("Joueur", "content/levelup_controller.py")
            lvl_prompts: list[str] = []
            lvl_executed: list[tuple[str, dict[str, Any]]] = []

            class LvlBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    lvl_prompts.append(str(kwargs.get("user_text") or ""))
                    if len(lvl_prompts) == 1:
                        return {"actions": [{"action": "press", "args": {"key": "down", "repeat": 3}}]}
                    return {"actions": [{"action": "done", "args": {"summary": "Niveau 2 valide"}}]}

            class LvlAdapter:
                def __init__(self) -> None:
                    self.ui_knowledge = uk

                def observe(self) -> dict[str, Any]:
                    return {"game_state": {"ingame": True, "leader_valid": True}, "ui_mode": "MODAL_GUI", "image": img_ui}

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    lvl_executed.append((action, dict(args)))

            lvl_res = lvl_mod.LevelUpController(
                backend=LvlBackend(),
                archetype="sentinel_balanced",
                current_level=2,
                max_steps=4,
                driver_adapter=LvlAdapter(),
            ).run()
            self.assertTrue(lvl_res["ok"])
            self.assertEqual(lvl_res["status"], "DONE")
            self.assertIn("ECRAN CONNU", lvl_prompts[0])
            self.assertEqual(lvl_executed[0], ("press", {"key": "down", "repeat": 3}))

            STOP_REQUEST_PATH.write_text("hotkey:F12\n", encoding="utf-8")
            try:
                lvl_stopped = lvl_mod.LevelUpController(
                    backend=LvlBackend(),
                    archetype="sentinel_balanced",
                    current_level=2,
                    max_steps=4,
                    driver_adapter=LvlAdapter(),
                ).run()
                self.assertEqual(lvl_stopped["status"], "STOPPED_BY_USER")
            finally:
                STOP_REQUEST_PATH.unlink(missing_ok=True)

            # 6. DialogueController : annotation [déjà essayé] quand le meme dlg_text revient
            dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
            dlg_prompts: list[str] = []

            class LoopDlgBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    dlg_prompts.append(str(kwargs.get("user_text") or ""))
                    if len(dlg_prompts) == 1:
                        return {"thought": "Essai 1", "action": "reply", "choice": 1}
                    return {"thought": "Essai 2", "action": "done"}

            class LoopDlgAdapter:
                def observe(self) -> dict[str, Any]:
                    return {
                        "game_state": {
                            "fresh": True,
                            "dlg_active": True,
                            "dlg_speaker": "Kreia",
                            "dlg_text": "Que voulez-vous savoir ?",
                            "dlg_reply_count": 2,
                            "dlg_replies": ["Parlez-moi de Peragus.", "Partons."],
                        },
                        "ui_mode": "DIALOGUE_OR_CUTSCENE",
                    }

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    del action, args

            dlg_res = dlg_mod.DialogueController(
                backend=LoopDlgBackend(),
                max_turns=4,
                driver_adapter=LoopDlgAdapter(),
            ).run()
            self.assertEqual(dlg_res["status"], "DONE")
            self.assertEqual(len(dlg_prompts), 2)
            self.assertNotIn("[déjà essayé]", dlg_prompts[0])
            self.assertIn("1. Parlez-moi de Peragus. [déjà essayé]", dlg_prompts[1])
            self.assertNotIn("2. Partons. [déjà essayé]", dlg_prompts[1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(sdir, ignore_errors=True)
            STOP_REQUEST_PATH.unlink(missing_ok=True)

    def test_audit_fixes_relay_memory_combat_and_catalog(self) -> None:
        """Verifie les 6 corrections d'audit (Resolveur origin, CONTINUE sans goal en directive, grace combat/tab+heal, Sondeur cap/STOPPED, signatures outils)."""
        import shutil

        from core.handoff import HandoffReport, write_report
        from core.paths import SESSIONS_DIR, STOP_REQUEST_PATH
        from core.specialist_runner import _format_tool_catalog, load_nest_module, load_nest_tools
        from core.tactics_memory import TacticsMemory

        tmp = Path(tempfile.mkdtemp(prefix="k2_audit6_"))
        sid = f"test_audit6_{os.getpid()}"
        sdir = SESSIONS_DIR / sid
        shutil.rmtree(sdir, ignore_errors=True)
        try:
            # 1. Resolveur restaure la raison d'origine du Joueur au retour d'un specialiste -> TacticsMemory indexe sur le vrai blocage
            solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
            tmem = TacticsMemory(path=tmp / "tactics_memory.json")
            inc_id = f"{sid}-inc-0001"
            write_report(
                HandoffReport(
                    session_id=sid,
                    seq=1,
                    from_nest="Joueur",
                    to_nest="Resolveur",
                    incident_id=inc_id,
                    status="ESCALATE",
                    reason="Porte verrouillee devant le sas d'infirmerie.",
                    summary_md="Bloque devant la porte d'infirmerie.",
                    game_state={"module": "101per"},
                )
            )
            spec_reply = HandoffReport(
                session_id=sid,
                seq=3,
                from_nest="Enigmes",
                to_nest="Resolveur",
                incident_id=inc_id,
                status="RESPONSE",
                reason="Le code du sas est 3-17-13.",
                summary_md="### Diagnostic (Enigmes)\nCode 3-17-13.",
                game_state={"module": "101per"},
            )
            solver_prompts: list[str] = []

            class SolverRecBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    solver_prompts.append(str(kwargs.get("user_text") or ""))
                    return {"thought": "OK", "decision": "resume_player", "directive": "Entrer le code 3-17-13 sur la console."}

            out_rep = solver_mod.run_solver_turn(
                SolverRecBackend(),
                spec_reply,
                session_id=sid,
                next_seq=4,
                consulted_reports=[spec_reply],
                dry_run=True,
                tactics_memory=tmem,
            )
            self.assertEqual(out_rep.to_nest, "Joueur")
            self.assertIn("Porte verrouillee devant le sas d'infirmerie", solver_prompts[0])
            hits = tmem.query_similar(module="101per", reason="Porte verrouillee sas")
            self.assertEqual(len(hits), 1)
            self.assertIn("3-17-13", hits[0]["directive"])

            # 2. Mode --continuous : CONTINUE sans directive active ne copie PAS goal dans report.directive
            player_mod = load_nest_module("Joueur", "content/player_agent.py")

            class WaitBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    return {"thought": "Attente", "actions": [{"action": "wait", "args": {"seconds": 0.01}}]}

            class SimpleHudAdapter:
                def observe(self) -> dict[str, Any]:
                    return {
                        "game_state": {"fresh": True, "ingame": True, "leader_valid": True, "module": "101per", "paused": True},
                        "ui_mode": "HUD_INGAME",
                    }

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    del action, args

            cont_rep = player_mod.run_player_turn(
                backend=WaitBackend(),
                input_report=None,
                session_id=sid,
                next_seq=5,
                max_steps=1,
                driver_adapter=SimpleHudAdapter(),
                goal="Explorer Peragus",
                continuous=True,
            )
            self.assertEqual(cont_rep.status, "CONTINUE")
            self.assertEqual(cont_rep.directive, "")
            self.assertEqual(cont_rep.directive_ttl_steps, 0)

            # 3. StuckDetector respecte grace_active sur [RD/RES] + combat_tactics enchaine tab + heal_key dans le meme round
            stuck_mod = load_nest_module("Joueur", "content/stuck_detector.py")
            det = stuck_mod.StuckDetector()
            dr_lines = ["[RD/RÉS] Droide absorbe 10.", "[RD/RÉS] Droide absorbe 8."]
            self.assertIsNone(
                det.evaluate(
                    gs={"combat": True, "hp": 50, "max_hp": 50},
                    screen_diff_pct=5.0,
                    action_history=[],
                    feedback_lines="",
                    combat_lines=dr_lines,
                    ui_mode="HUD_INGAME",
                    error_count=0,
                    grace_active=True,
                )
            )
            combat_mod = load_nest_module("Joueur", "content/combat_tactics.py")
            pressed_keys: list[str] = []

            class CompHealAdapter:
                def read_state(self) -> dict[str, Any]:
                    return {
                        "combat": True,
                        "solo": False,
                        "hp": 50,
                        "max_hp": 50,
                        "party_members": [{"slot": 1, "name": "Atton", "hp": 5, "max_hp": 40}],
                    }

                def press(self, key: str) -> None:
                    pressed_keys.append(key)

                def step(self, duration: float = 4.2) -> dict[str, Any]:
                    del duration
                    return {"combat_log_diff": "Atton soigne.", "feedback_log_diff": ""}

            tctrl = combat_mod.TacticalCombatController(tactics_memory=tmem)
            tctrl.run_tactical_rounds(rounds=1, driver_adapter=CompHealAdapter())
            self.assertEqual(pressed_keys, ["tab", "4"])

            # 4. Escalade volontaire vers Sondeur plafonnee apres 2 tours + Sondeur STOPPED -> Organisateur/STOPPED_BY_USER
            for seq_s in (10, 11):
                write_report(
                    HandoffReport(
                        session_id=sid,
                        seq=seq_s,
                        from_nest="Sondeur",
                        to_nest="Joueur",
                        incident_id=f"{sid}-inc-{seq_s:04d}",
                        status="RESUME",
                    )
                )

            class EscalateSondeurBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    return {"thought": "inconnu", "actions": [{"action": "escalate", "args": {"reason": "menu", "suggested_nest": "Sondeur"}}]}

            vol_rep = player_mod.run_player_turn(
                backend=EscalateSondeurBackend(),
                input_report=None,
                session_id=sid,
                next_seq=12,
                max_steps=1,
                driver_adapter=SimpleHudAdapter(),
            )
            self.assertEqual(vol_rep.to_nest, "Resolveur")

            sondeur_mod = load_nest_module("Sondeur", "content/probe_agent.py")
            STOP_REQUEST_PATH.write_text("hotkey:F12\n", encoding="utf-8")
            try:
                stop_rep = sondeur_mod.run_sondeur_turn(
                    WaitBackend(),
                    input_report=HandoffReport(session_id=sid, seq=13, from_nest="Joueur", to_nest="Sondeur", status="ESCALATE"),
                    session_id=sid,
                    next_seq=14,
                    dry_run=True,
                )
                self.assertEqual(stop_rep.to_nest, "Organisateur")
                self.assertEqual(stop_rep.status, "STOPPED_BY_USER")
            finally:
                STOP_REQUEST_PATH.unlink(missing_ok=True)

            # 5. _format_tool_catalog expose les noms d'arguments des outils Navigation et Dialogues-Quetes
            nav_cat = _format_tool_catalog(load_nest_tools("Navigation"))
            dlg_cat = _format_tool_catalog(load_nest_tools("Dialogues-Quetes"))
            self.assertIn("target", nav_cat)
            self.assertIn("module_hint", nav_cat)
            self.assertIn("positions_xy", nav_cat)
            self.assertIn("save_name", dlg_cat)
            self.assertIn("module_name", dlg_cat)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(sdir, ignore_errors=True)
            STOP_REQUEST_PATH.unlink(missing_ok=True)

    def test_audit_pass2_specialist_call_tool_npc_and_resilience(self) -> None:
        """Verifie les 6 corrections de la passe 2 (call_tool imbrique, filtre PNJ/compagnons, retry Basalt, resilience LLM, auto-pause macro)."""
        import shutil
        from unittest import mock

        import driver.kotor2_driver as drv
        from core.basalt_manager import BasaltHTTPBackend
        from core.handoff import HandoffReport
        from core.specialist_runner import load_nest_module, run_specialist_turn

        tmp = Path(tempfile.mkdtemp(prefix="k2_audit2_"))
        try:
            # 1. specialist_runner accepte call_tool imbrique {"call_tool": {"name": ..., "args": ...}}
            class NestedToolBackend:
                def __init__(self) -> None:
                    self.calls = 0

                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    del kwargs
                    self.calls += 1
                    if self.calls == 1:
                        return {
                            "thought": "Diagnostic blocage",
                            "call_tool": {
                                "name": "diagnose_movement_block",
                                "args": {"positions_xy": [[0.0, 0.0], [0.1, 0.0], [0.05, 0.05]], "solo_mode": False},
                            },
                        }
                    return {
                        "thought": "Conclu",
                        "diagnosis": "Compagnon bloque le couloir.",
                        "recommendation": "Activer le mode Solo.",
                        "actions_for_player": ["toggle_solo"],
                    }

            rep_nav = run_specialist_turn(
                "Navigation",
                NestedToolBackend(),
                HandoffReport(session_id="s_nested", seq=1, from_nest="Resolveur", to_nest="Navigation", incident_id="inc-n1", question="Blocage"),
                session_id="s_nested",
                next_seq=2,
                dry_run=True,
            )
            self.assertEqual(rep_nav.status, "RESPONSE")
            self.assertEqual(len(rep_nav.data["tool_calls"]), 1)
            self.assertEqual(rep_nav.data["tool_calls"][0]["call_tool"], "diagnose_movement_block")
            self.assertTrue(rep_nav.data["tool_calls"][0]["result"]["ok"])

            # 2. NpcInteractionTracker filtre compagnons actifs et creatures sans conversation
            npc_mod = load_nest_module("Joueur", "content/npc_tracker.py")
            tracker = npc_mod.NpcInteractionTracker("s_npc", sessions_dir=tmp)
            pois = [
                {"kind": "npc", "tag": "atton", "name": "Atton", "x": 1.0, "y": 1.0, "conversation": "atton"},
                {"kind": "npc", "tag": "droid_prop", "name": "Droide", "x": 1.5, "y": 1.0, "conversation": ""},
                {"kind": "npc", "tag": "kreia_npc", "name": "Kreia", "x": 3.0, "y": 1.0, "conversation": "kreia_dlg"},
            ]
            found = tracker.find_nearby_unspoken_npc(
                pois,
                "101per",
                0.0,
                0.0,
                max_dist=6.0,
                party_names={"Atton"},
                require_conversation=True,
            )
            self.assertIsNotNone(found)
            self.assertEqual(found["tag"], "kreia_npc")

            # 3. BasaltHTTPBackend : retry 1x sur JSON tronque avec max_tokens augmente + 768 par defaut pour Joueur
            sent_payloads: list[dict[str, Any]] = []

            class FakeResp:
                def __init__(self, status_code: int, content: str) -> None:
                    self.status_code = status_code
                    self._content = content

                def raise_for_status(self) -> None:
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")

                def json(self) -> dict[str, Any]:
                    return {"choices": [{"message": {"content": self._content}}]}

            responses = [
                FakeResp(200, "<think>long raisonnement tronque sans accolade"),
                FakeResp(200, '{"thought": "ok", "actions": []}'),
            ]
            backend_http = BasaltHTTPBackend(base_url="http://127.0.0.1:8080")

            def fake_post(_url: str, json: dict[str, Any], timeout: float) -> FakeResp:
                del _url, timeout
                sent_payloads.append(dict(json))
                return responses.pop(0)

            with mock.patch.object(backend_http._session, "post", side_effect=fake_post):
                out_json = backend_http.chat_json("sys", "usr", agent_name="Joueur")
            self.assertEqual(out_json["thought"], "ok")
            self.assertEqual(sent_payloads[0]["max_tokens"], 768)
            self.assertEqual(sent_payloads[1]["max_tokens"], 1280)

            # 4. Resilience LLM : Resolveur, Specialist, DialogueController et LevelUpController ne plantent pas sur erreur backend
            class BoomBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    raise RuntimeError("Basalt HTTP 500")

            solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
            s_rep = solver_mod.run_solver_turn(
                BoomBackend(),
                HandoffReport(session_id="s_boom", seq=1, from_nest="Joueur", to_nest="Resolveur", status="ESCALATE", reason="test"),
                session_id="s_boom",
                next_seq=2,
                dry_run=True,
            )
            self.assertEqual(s_rep.status, "RESUME")
            self.assertEqual(s_rep.to_nest, "Joueur")

            sp_rep = run_specialist_turn(
                "Navigation",
                BoomBackend(),
                HandoffReport(session_id="s_boom", seq=2, from_nest="Resolveur", to_nest="Navigation", status="CONSULT"),
                session_id="s_boom",
                next_seq=3,
                dry_run=True,
            )
            self.assertEqual(sp_rep.status, "RESPONSE")
            self.assertIn("Erreur", sp_rep.reason)

            dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
            d_res = dlg_mod.DialogueController(BoomBackend(), max_turns=3, dry_run=True).run()
            self.assertEqual(d_res["status"], "BACKEND_ERROR")

            lvl_mod = load_nest_module("Joueur", "content/levelup_controller.py")
            l_res = lvl_mod.LevelUpController(BoomBackend(), max_steps=3, dry_run=True).run()
            self.assertEqual(l_res["status"], "BACKEND_ERROR")

            # 5. Macro equip_slot tolere une auto-pause durant heartbeat sans lever d'exception
            with (
                mock.patch.object(drv, "do_press"),
                mock.patch.object(drv, "do_click"),
                mock.patch.object(drv.time, "sleep"),
                mock.patch.object(drv, "heartbeat", side_effect=RuntimeError("Heartbeat interrompu par une auto-pause apres 2.1 s.")),
            ):
                eq_res = drv.run_ui_macro("equip_slot", args={"slot": "arme_droite", "row": 2})
            self.assertTrue(eq_res["ok"])
            self.assertTrue(eq_res["heartbeat_auto_paused"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_audit_pass3_log_buffering_tool_enrichment_and_gameover(self) -> None:
        """Verifie les corrections de la passe 3 (buffering logs entre actions, _enrich_tool_args complet, load_first_save Game Over)."""
        from unittest import mock

        import driver.kotor2_driver as drv
        from core.handoff import HandoffReport
        from core.specialist_runner import _enrich_tool_args

        # 1. _enrich_tool_args injecte module_name, x, y, solo_mode et party_members depuis game_state
        def sample_tool(
            module_name: str,
            x: float | None = None,
            y: float | None = None,
            solo_mode: bool = False,
            party_members: list[dict[str, Any]] | None = None,
            session_id: str = "",
        ) -> dict[str, Any]:
            return {}

        rep = HandoffReport(
            session_id="s_enr",
            game_state={
                "module": "102per",
                "x": 14.5,
                "y": -3.2,
                "solo": True,
                "party_members": [{"slot": 1, "name": "Atton", "hp": 30, "max_hp": 40}],
            },
        )
        enriched = _enrich_tool_args(sample_tool, {}, rep, "s_enr")
        self.assertEqual(enriched["module_name"], "102per")
        self.assertEqual(enriched["x"], 14.5)
        self.assertEqual(enriched["y"], -3.2)
        self.assertIs(enriched["solo_mode"], True)
        self.assertEqual(enriched["party_members"][0]["name"], "Atton")
        self.assertEqual(enriched["session_id"], "s_enr")

        # 2. load_first_save(from_game_over=True) valide Enter et renvoie ok=False proprement si encore hors-HUD
        pressed: list[str] = []
        dead_gs = {"fresh": True, "age_s": 0.1, "ingame": True, "leader_valid": True, "module": "101per", "paused": True, "pause_mask": 2, "hud_visible": False, "hp": 0}
        with (
            mock.patch.object(drv, "do_press", side_effect=lambda k, **kw: pressed.append(k)),
            mock.patch.object(drv, "do_click"),
            mock.patch.object(drv.time, "sleep"),
            mock.patch.object(drv, "read_game_state", return_value=dead_gs),
            mock.patch.object(drv.time, "monotonic", side_effect=[0.0, 20.0, 20.0]),
        ):
            res_go = drv.run_ui_macro("load_first_save", args={"from_game_over": True, "wait_load_s": 0.0})
        self.assertIn("enter", pressed)
        self.assertFalse(res_go["ok"])
        self.assertIn("HUD_HIDDEN", res_go["error"])

    def test_audit_pass4_live_log_bugs(self) -> None:
        """Verifie les 5 correctifs issus des journaux live (think tronque, stagnation pixels variables, F12 pendant Vision, dry_run TacticsMemory)."""
        import shutil
        from PIL import Image

        from core.basalt_manager import extract_json_object
        from core.paths import STOP_REQUEST_PATH, TACTICS_MEMORY_PATH
        from core.specialist_runner import load_nest_module
        from core.tactics_memory import TacticsMemory
        from core.ui_knowledge import UIKnowledge

        # 1. extract_json_object refuse un JSON partiel/attribut cite dans un <think> non ferme
        with self.assertRaises(ValueError):
            extract_json_object('<think>Le build cible est {"STR": 12, "DEX": 14, "CON": 14} et Sagesse est a 18...')
        # Un JSON avant <think> reste accepte
        self.assertEqual(extract_json_object('{"actions": []}<think>note')['actions'], [])

        # 2. TacticsMemory ignore module='dry_run' sur le chemin runtime par defaut
        prod_mem = TacticsMemory(path=TACTICS_MEMORY_PATH)
        self.assertIsNone(
            prod_mem.record_resolution(
                module="dry_run",
                reason="Test fictif",
                directive="Ne pas sauvegarder",
                specialists=["Equipement"],
            )
        )

        # 3. Chargen : stagnation declenche Sondeur meme quand les clics varient de quelques pixels + F12 pendant appel Vision
        chargen_mod = load_nest_module("Joueur", "content/chargen_controller.py")
        tmp = Path(tempfile.mkdtemp(prefix="k2_pass4_"))
        try:
            still_img = Image.new("RGB", (1024, 768), (15, 35, 25))
            sondeur_called = []

            class VaryingClicksBackend:
                def __init__(self) -> None:
                    self.n = 0
                    self.max_tokens_seen: list[int | None] = []

                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    self.max_tokens_seen.append(kwargs.get("max_tokens"))
                    if kwargs.get("agent_name") == "Sondeur":
                        sondeur_called.append(True)
                        return {"thought": "Clavier OK", "learned": [{"key": "right", "effect": "augmente"}], "next_key": None, "done": True}
                    self.n += 1
                    xs = (480, 478, 472, 475, 479)
                    return {"step": "attributes", "thought": "clic", "actions": [{"action": "click", "args": {"x": xs[self.n % len(xs)], "y": 458}}]}

            class StillAdapter:
                def __init__(self) -> None:
                    self.ui_knowledge = UIKnowledge(path=tmp / "uk.json")
                    self.executed: list[tuple[str, dict[str, Any]]] = []

                def observe(self) -> dict[str, Any]:
                    return {"game_state": {"fresh": False, "ingame": False, "leader_valid": False}, "ui_mode": "CHARGEN", "image": still_img}

                def execute(self, action: str, args: dict[str, Any]) -> None:
                    self.executed.append((action, dict(args)))

            vb = VaryingClicksBackend()
            ad = StillAdapter()
            chargen_mod.CharacterCreationController(backend=vb, max_steps=5, driver_adapter=ad).run()
            self.assertEqual(len(sondeur_called), 1, "Sondeur devait se declencher malgre les variations de pixels")
            self.assertEqual(vb.max_tokens_seen[0], 512)

            # F12 declenche pendant l'appel Vision -> STOPPED_BY_USER, zero action executee
            STOP_REQUEST_PATH.unlink(missing_ok=True)
            exec_after_stop: list[str] = []

            class StopDuringVisionBackend:
                def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                    del kwargs
                    STOP_REQUEST_PATH.write_text("hotkey:F12\n", encoding="utf-8")
                    return {"step": "attributes", "actions": [{"action": "click", "args": {"x": 480, "y": 458}}]}

            class StopAdapter(StillAdapter):
                def execute(self, action: str, args: dict[str, Any]) -> None:
                    del args
                    exec_after_stop.append(action)

            try:
                res_stop = chargen_mod.CharacterCreationController(
                    backend=StopDuringVisionBackend(),
                    max_steps=3,
                    driver_adapter=StopAdapter(),
                ).run()
                self.assertEqual(res_stop["status"], "STOPPED_BY_USER")
                self.assertEqual(exec_after_stop, [])
            finally:
                STOP_REQUEST_PATH.unlink(missing_ok=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_audit_pass5_loading_vs_chargen_dialogue_and_menu_click(self) -> None:
        """Verifie les 3 correctifs de la passe 5 (LOADING vs CHARGEN, capture DialogueController muet, auto-scale menu_click)."""
        from unittest import mock
        from PIL import Image

        import driver.kotor2_driver as drv
        from core.specialist_runner import load_nest_module

        # 1. detect_ui_mode : ecran lumineux mais ingame=True recent (age_s=5.0) -> LOADING, jamais CHARGEN
        bright_art = Image.new("RGB", (1024, 768), (60, 80, 110))
        self.assertEqual(
            drv.detect_ui_mode({"available": True, "fresh": False, "ingame": True, "age_s": 5.0}, bright_art),
            "LOADING",
        )
        # Hors jeu / tres ancien -> CHARGEN
        self.assertEqual(
            drv.detect_ui_mode({"available": True, "fresh": False, "ingame": False, "age_s": 120.0}, bright_art),
            "CHARGEN",
        )

        # 2. DialogueController._observe capture full_img quand dlg_reply_count=0, dlg_text="" et allow_fast_skip=False
        dlg_mod = load_nest_module("Dialogues-Quetes", "content/dialogue_controller.py")
        ctrl = dlg_mod.DialogueController(backend=object(), dry_run=True)

        class FakeDriver:
            def __init__(self) -> None:
                self.captured = 0

            def read_game_state(self) -> dict[str, Any]:
                return {"fresh": True, "dlg_active": True, "dlg_reply_count": 0, "dlg_text": "", "dlg_replies": []}

            def capture_crop_hd(self, **kwargs: Any) -> Image.Image:
                del kwargs
                self.captured += 1
                return bright_art

            def detect_ui_mode(self, gs: dict[str, Any], img: Any) -> str:
                del gs, img
                return "DIALOGUE_OR_CUTSCENE"

        fdrv = FakeDriver()
        _, _, img1, _, _ = ctrl._observe(use_live=True, driver_mod=fdrv, remote_url=None, allow_fast_skip=True)
        self.assertIsNone(img1)
        self.assertEqual(fdrv.captured, 0)
        _, _, img2, _, _ = ctrl._observe(use_live=True, driver_mod=fdrv, remote_url=None, allow_fast_skip=False)
        self.assertIsNotNone(img2)
        self.assertEqual(fdrv.captured, 1)

        # 3. run_ui_macro("new_game") sans client_size auto-detecte la fenetre 1280x720 et met a l'echelle (770, 333)
        clicks: list[tuple[float, float]] = []
        with (
            mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1280, "height": 720}),
            mock.patch.object(drv, "do_click", side_effect=lambda x, y, **kw: clicks.append((x, y))),
            mock.patch.object(drv.time, "sleep"),
            mock.patch.object(drv, "read_game_state", return_value={}),
        ):
            drv.run_ui_macro("new_game", args={"wait_s": 0.0})
        self.assertEqual(clicks, [(770, 333)])

    def test_feats_scan_contact_sheet_and_stage_guard(self) -> None:
        """Verifie la planche-contact scan_feats, le cap probe volontaire et le coupe-circuit STAGE_STUCK."""
        from PIL import Image

        from core.specialist_runner import load_nest_module
        import kotor2_driver as drv

        # 1. Planche-contact : assemble N bandeaux de titre en une seule image PIL lisible
        crops = [Image.new("RGB", (393, 52), (10 + i * 15, 40, 30)) for i in range(6)]
        sheet = drv.build_list_contact_sheet(crops, step_key="down")
        self.assertGreater(sheet.width, 450)
        self.assertGreater(sheet.height, 300)

        # 2. Chargen : probe volontaire borne par MAX_SONDEUR_RUNS + coupe-circuit STAGE_STUCK apres MAX_STEPS_PER_STAGE
        cg_mod = load_nest_module("Joueur", "content/chargen_controller.py")

        class LoopingFeatsBackend:
            def __init__(self) -> None:
                self.calls = 0

            def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                self.calls += 1
                if kwargs.get("agent_name") == "Sondeur":
                    return {"thought": "ok", "learned": [], "next_key": "", "done": True}
                # Alterne scan_feats (pas 1) puis probe (tous les pas suivants) sur le meme stage "feats"
                if self.calls == 1:
                    return {"step": "feats", "thought": "scan", "actions": [{"action": "scan_feats", "args": {"count": 4}}]}
                return {"step": "feats", "thought": "loop", "actions": [{"action": "probe", "args": {"key": "down", "goal": "test"}}]}

        class FakeAdapter:
            def __init__(self) -> None:
                self.scanned = 0

            def observe(self) -> dict[str, Any]:
                return {"game_state": {"fresh": False, "ingame": False}, "ui_mode": "CHARGEN", "image": None}

            def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
                if name == "scan_feats":
                    self.scanned += 1
                    return {"ok": True, "scanned": 4, "step_key": "down", "contact_sheet": sheet}
                return {"ok": True}

        adapter = FakeAdapter()
        ctrl = cg_mod.CharacterCreationController(LoopingFeatsBackend(), max_steps=0, driver_adapter=adapter)
        res = ctrl.run()
        self.assertEqual(res.get("status"), "STAGE_STUCK")
        self.assertEqual(adapter.scanned, 1)
        self.assertEqual(res.get("steps"), cg_mod.MAX_STEPS_PER_STAGE)
        # Le Sondeur ne doit jamais depasser MAX_SONDEUR_RUNS meme sur probe volontaire
        events = [
            json.loads(ln)
            for ln in (ctrl.session_dir / cg_mod.CHARGEN_JOURNAL_NAME).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        sondeur_starts = [e for e in events if e.get("event") == "sondeur_start"]
        self.assertEqual(len(sondeur_starts), cg_mod.MAX_SONDEUR_RUNS)

        # 3. Correctifs gameplay live (001ebo/101per) : COMBAT_CRISIS uniquement si combat=True, dismiss_popup, et pas de faux ECRAN INCONNU sur HUD_INGAME
        stuck_mod = load_nest_module("Joueur", "content/stuck_detector.py")
        det = stuck_mod.StuckDetector()
        self.assertIsNone(
            det.evaluate(
                gs={"combat": False, "hp": 5, "max_hp": 30, "leader_valid": True},
                screen_diff_pct=5.0,
                action_history=[],
                feedback_lines="",
                combat_lines="",
                ui_mode="HUD_INGAME",
                error_count=0,
            )
        )
        crisis = det.evaluate(
            gs={"combat": True, "hp": 5, "max_hp": 30, "leader_valid": True},
            screen_diff_pct=5.0,
            action_history=[],
            feedback_lines="",
            combat_lines="",
            ui_mode="HUD_INGAME",
            error_count=0,
        )
        self.assertIsNotNone(crisis)
        self.assertEqual(crisis["trigger"], "COMBAT_CRISIS")

        pop_clicks: list[tuple[float, float]] = []
        with (
            unittest.mock.patch.object(drv, "find_kotor2_window", return_value={"width": 1024, "height": 768}),
            unittest.mock.patch.object(drv, "do_click", side_effect=lambda x, y, **kw: pop_clicks.append((x, y)) or {"ok": True}),
            unittest.mock.patch.object(drv.time, "sleep"),
        ):
            drv.run_ui_macro("dismiss_popup", args={"wait_s": 0.0})
        self.assertEqual(pop_clicks, [(500, 573)])

        solver_mod = load_nest_module("Resolveur", "content/solver_agent.py")
        from core.handoff import HandoffReport

        seen_prompts: list[str] = []

        class PromptSpyBackend:
            def chat_json(self, **kwargs: Any) -> dict[str, Any]:
                seen_prompts.append(str(kwargs.get("user_text") or ""))
                return {"thought": "ok", "decision": "resume_player", "directive": "Utiliser dismiss_popup."}

        hud_esc = HandoffReport(
            session_id="test_hud_no_unknown",
            seq=1,
            from_nest="Joueur",
            to_nest="Resolveur",
            incident_id="test_hud_no_unknown-inc-0001",
            status="ESCALATE",
            reason="Stagnation visuelle x2",
            game_state={"module": "101PER", "hp": 38, "max_hp": 38},
            data={"ui_mode": "HUD_INGAME", "screen_known": False},
        )
        solver_mod.run_solver_turn(PromptSpyBackend(), hud_esc, session_id="test_hud_no_unknown", next_seq=2, dry_run=True)
        self.assertTrue(seen_prompts)
        self.assertNotIn("ÉCRAN INCONNU", seen_prompts[0])


if __name__ == "__main__":
    unittest.main()
