"""Dynamic loader and bounded tool-calling runner for specialist nests."""

from __future__ import annotations

import importlib.util
import inspect
import json
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from core.basalt_manager import _encode_image_file
from core import expertise
from core.handoff import HandoffReport
from core.paths import NESTS_DIR


def load_nest_prompt(nest_name: str) -> str:
    """Load nests/<nest_name>/documentation/prompt_mistral.md."""
    prompt_path = NESTS_DIR / nest_name / "documentation" / "prompt_mistral.md"
    if not prompt_path.is_file():
        raise FileNotFoundError(f"Nest prompt not found: {prompt_path}")
    return prompt_path.read_text(encoding="utf-8")


def load_nest_module(nest_name: str, module_rel_path: str) -> Any:
    """Dynamically load a Python module from nests/<nest_name>/<module_rel_path> without bytecode."""
    sys.dont_write_bytecode = True
    file_path = NESTS_DIR / nest_name / module_rel_path
    if not file_path.is_file():
        raise FileNotFoundError(f"Nest module not found: {file_path}")

    safe_name = f"kotor2_nest_{nest_name.replace('-', '_')}_{file_path.stem}"
    spec = importlib.util.spec_from_file_location(safe_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {file_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_nest_tools(nest_name: str) -> dict[str, Callable[..., Any]]:
    """Load TOOLS_REGISTRY from nests/<nest_name>/content/tools.py."""
    module = load_nest_module(nest_name, "content/tools.py")
    registry = getattr(module, "TOOLS_REGISTRY", None)
    if not isinstance(registry, dict):
        raise AttributeError(
            f"Module nests/{nest_name}/content/tools.py does not expose a dict TOOLS_REGISTRY."
        )
    return registry


def _format_tool_catalog(tools: dict[str, Any]) -> str:
    if not tools:
        return "(aucun outil disponible)"
    lines: list[str] = []
    for name, entry in tools.items():
        if isinstance(entry, dict):
            doc_str = str(entry.get("doc") or "").strip()
            args_spec = entry.get("args")
            args_part = f" | args: {json.dumps(args_spec, ensure_ascii=False)}" if args_spec else ""
            lines.append(f"- `{name}`: {doc_str or 'Outil Python'}{args_part}")
        else:
            doc = (getattr(entry, "__doc__", None) or "").strip().splitlines()
            summary = doc[0] if doc else "Outil Python"
            args_part = ""
            if callable(entry):
                try:
                    sig = inspect.signature(entry)
                    param_specs: dict[str, str] = {}
                    for pname, param in sig.parameters.items():
                        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                            continue
                        if param.default is inspect.Parameter.empty:
                            param_specs[pname] = "requis"
                        else:
                            param_specs[pname] = f"defaut={param.default!r}"
                    if param_specs:
                        args_part = f" | args: {json.dumps(param_specs, ensure_ascii=False)}"
                except (TypeError, ValueError):
                    pass
            lines.append(f"- `{name}`: {summary}{args_part}")
    return "\n".join(lines)


def _call_backend_compat(
    backend: Any,
    *,
    system_prompt: str,
    user_text: str,
    agent_name: str,
    image_path: str | None = None,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sig = inspect.signature(backend.chat_json)
    params = sig.parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_text": user_text,
        "agent_name": agent_name,
    }
    if image_path and ("image_path" in params or accepts_kw):
        kwargs["image_path"] = image_path
    if messages is not None and ("messages" in params or accepts_kw):
        kwargs["messages"] = list(messages)
    return backend.chat_json(**kwargs)


def _enrich_tool_args(fn: Callable[..., Any], args: dict[str, Any], input_report: HandoffReport, session_id: str) -> dict[str, Any]:
    """Auto-inject live module_hint/module_name, x/y, solo_mode, party_members, session_id when supported and omitted."""
    enriched = dict(args)
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return enriched

    gs = input_report.game_state or {}
    live_mod = str(gs.get("module") or "").strip()
    if live_mod and live_mod != "dry_run":
        if "module_hint" in params and not enriched.get("module_hint"):
            enriched["module_hint"] = live_mod
        if "module_name" in params and not enriched.get("module_name"):
            enriched["module_name"] = live_mod
    if "x" in params and enriched.get("x") is None and gs.get("x") is not None:
        enriched["x"] = gs["x"]
    if "y" in params and enriched.get("y") is None and gs.get("y") is not None:
        enriched["y"] = gs["y"]
    if "solo_mode" in params and "solo_mode" not in enriched and gs.get("solo") is not None:
        enriched["solo_mode"] = bool(gs["solo"])
    if "party_members" in params and not enriched.get("party_members") and gs.get("party_members"):
        enriched["party_members"] = list(gs["party_members"])
    if "session_id" in params and not enriched.get("session_id") and session_id:
        enriched["session_id"] = session_id
    if "positions_xy" in params and input_report.data.get("navigation", {}).get("positions_xy"):
        enriched["positions_xy"] = input_report.data["navigation"]["positions_xy"]
    return enriched


def run_specialist_turn(
    nest_name: str,
    backend: Any,
    input_report: HandoffReport,
    session_id: str,
    next_seq: int,
    max_tool_turns: int = 4,
    dry_run: bool = False,
) -> HandoffReport:
    """Execute a bounded tool-calling specialist turn (KV-cache multi-turn) and return a HandoffReport to Resolveur."""
    system_prompt = load_nest_prompt(nest_name) + expertise.guide(nest_name)
    try:
        tools = load_nest_tools(nest_name)
    except FileNotFoundError:
        tools = {}

    tool_catalog = _format_tool_catalog(tools)
    tool_history: list[dict[str, Any]] = []
    final_payload: dict[str, Any] = {}

    has_full_v3_dlg_text = bool(
        (input_report.game_state or {}).get("dlg_active") is True
        and ((input_report.game_state or {}).get("dlg_text") or (input_report.game_state or {}).get("dlg_replies"))
    )
    valid_shot: str | None = None
    if (
        not dry_run
        and input_report.data.get("needs_image") is True
        and not has_full_v3_dlg_text
        and input_report.screenshot_path
        and Path(input_report.screenshot_path).is_file()
    ):
        valid_shot = str(input_report.screenshot_path)

    initial_prompt = "\n".join(
        [
            f"Nid specialiste actif : {nest_name}",
            f"Question du Resolveur : {expertise.short(input_report.question, 420)}",
            f"Faits utiles : {expertise.compact(expertise.facts(nest_name, input_report.game_state), 1800)}",
            "",
            ("Trace de navigation " + expertise.compact(input_report.data["navigation"], 950))
            if nest_name == "Navigation" and input_report.data.get("navigation") else "",
            "Outils disponibles :",
            tool_catalog,
            "",
            "Reponds en JSON pur soit pour appeler un outil "
            '{"thought": "...", "call_tool": "<nom>", "args": {...}} '
            "soit pour rendre ta reponse finale "
            '{"diagnosis": "...", "recommendation": "...", "actions_for_player": [...]}, '
            "ou OUT_OF_SCOPE selon ta fiche.",
        ]
    )

    if valid_shot:
        mime, b64 = _encode_image_file(valid_shot)
        first_user_content: Any = [
            {"type": "text", "text": initial_prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]
    else:
        first_user_content = initial_prompt

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": first_user_content},
    ]

    backend_failed = False
    for turn_idx in range(max_tool_turns + 1):
        force_final = turn_idx == max_tool_turns
        if turn_idx > 0:
            last_entry = tool_history[-1]
            followup_lines = [
                f"Resultat de l'outil `{last_entry['call_tool']}` (tour {last_entry['turn']}) :",
                expertise.compact(last_entry["result"]),
            ]
            if force_final:
                followup_lines.append(
                    "\nLimite d'appels d'outils atteinte. Reponds OBLIGATOIREMENT en JSON final "
                    'avec les cles {"diagnosis", "recommendation", "actions_for_player"} ou OUT_OF_SCOPE.'
                )
            else:
                followup_lines.append(
                    "\nAppelle un autre outil en JSON ou rends ta reponse finale "
                    '{"thought": "...", "diagnosis": "...", "recommendation": "...", "actions_for_player": [...]}.'
                )
            followup_text = "\n".join(followup_lines)
            messages.append({"role": "user", "content": followup_text})
            compat_user_text = initial_prompt + "\n\n" + followup_text
        else:
            compat_user_text = initial_prompt

        try:
            response = _call_backend_compat(
                backend,
                system_prompt=system_prompt,
                user_text=compat_user_text,
                agent_name=nest_name,
                image_path=valid_shot if turn_idx == 0 else None,
                messages=messages,
            )
        except Exception as exc:
            backend_failed = True
            final_payload = {
                "thought": f"Erreur backend LLM ({type(exc).__name__})",
                "diagnosis": f"Erreur d'appel modele specialiste {nest_name}: {exc}",
                "recommendation": "Reessayer prudemment ou consulter un autre specialiste.",
                "actions_for_player": [],
            }
            break
        if expertise.declined(response):
            report = expertise.refusal(nest_name, response, input_report, session_id, next_seq)
            report.data["tool_calls"] = tool_history
            return report
        messages.append({"role": "assistant", "content": expertise.compact(response, 1000)})

        call_tool = response.get("call_tool")
        if call_tool and not force_final:
            if isinstance(call_tool, dict):
                tool_name = str(call_tool.get("name") or call_tool.get("tool") or "").strip()
                raw_args = call_tool.get("args")
                if not isinstance(raw_args, dict):
                    raw_args = response.get("args")
            else:
                tool_name = str(call_tool).strip()
                raw_args = response.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            entry = tools.get(tool_name)
            fn = entry.get("fn") if isinstance(entry, dict) else entry
            if fn is None or not callable(fn):
                tool_result: Any = {"error": f"Unknown tool '{tool_name}'. Available: {sorted(tools)}"}
            else:
                call_kwargs = _enrich_tool_args(fn, args, input_report, session_id)
                try:
                    tool_result = fn(**call_kwargs)
                except Exception as exc:
                    tool_result = {"error": f"{type(exc).__name__}: {exc}"}
            tool_history.append(
                {
                    "turn": turn_idx + 1,
                    "call_tool": tool_name,
                    "args": args,
                    "result": tool_result,
                }
            )
            continue

        final_payload = response
        break

    diagnosis = str(final_payload.get("diagnosis") or "").strip()
    recommendation = str(final_payload.get("recommendation") or "").strip()
    actions_for_player = final_payload.get("actions_for_player")
    if not isinstance(actions_for_player, list):
        actions_for_player = []

    summary_parts = [f"### Diagnostic ({nest_name})", diagnosis or "_Non renseigne_"]
    if recommendation:
        summary_parts.extend(["", "### Recommandation", recommendation])
    if actions_for_player:
        summary_parts.extend(
            [
                "",
                "### Actions proposees pour Joueur",
                *[f"- {json.dumps(a, ensure_ascii=False) if isinstance(a, dict) else a}" for a in actions_for_player],
            ]
        )

    return HandoffReport(
        session_id=session_id,
        seq=next_seq,
        from_nest=nest_name,
        to_nest="Resolveur",
        incident_id=input_report.incident_id,
        status="BACKEND_ERROR" if backend_failed else "RESPONSE",
        reason=diagnosis[:240] if diagnosis else f"Specialist {nest_name} response",
        question=input_report.question,
        directive=recommendation,
        summary_md="\n".join(summary_parts),
        screenshot_path=input_report.screenshot_path,
        game_state=dict(input_report.game_state),
        data={
            "thought": final_payload.get("thought", ""),
            "diagnosis": diagnosis,
            "recommendation": recommendation,
            "actions_for_player": actions_for_player,
            "tool_calls": tool_history,
        },
    )
