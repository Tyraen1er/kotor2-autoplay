"""Basalt LLM server management, memory telemetry, single-agent lock, and LLM backends."""

from __future__ import annotations

import base64
import copy
import ctypes
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import requests

from core.paths import (
    ALL_NESTS,
    BASALT_CONFIG_PATH,
    BASALT_EXE,
    BASALT_URL,
    LOCK_FILE_PATH,
    RELAY_STATUS_PATH,
    RUNTIME_DIR,
    ensure_runtime_dirs,
)

# Le plafond de génération couvre la réflexion et le JSON final.
PLAYER_MAX_TOKENS = 4096
SPECIALIST_MAX_TOKENS = 8192
VISION_MAX_WIDTH = 1024

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_BASALT_PID_FILE = RUNTIME_DIR / "basalt_server.pid"
_BASALT_LOG_FILE = RUNTIME_DIR / "basalt_server.log"
_LAST_MEM_TELEMETRY: dict[str, Any] | None = None
_LAST_MEM_MONOTONIC: float = 0.0


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_memory_telemetry(max_age_s: float = 5.0) -> dict[str, Any]:
    """Return host RAM (via GlobalMemoryStatusEx) and GPU VRAM (via nvidia-smi) telemetry in MiB."""
    global _LAST_MEM_TELEMETRY, _LAST_MEM_MONOTONIC
    now_mono = time.monotonic()
    if (
        _LAST_MEM_TELEMETRY is not None
        and max_age_s > 0
        and (now_mono - _LAST_MEM_MONOTONIC) < max_age_s
    ):
        return dict(_LAST_MEM_TELEMETRY)

    telemetry: dict[str, Any] = {
        "ram_total_mib": None,
        "ram_free_mib": None,
        "ram_used_mib": None,
        "ram_load_pct": None,
        "vram_total_mib": None,
        "vram_free_mib": None,
        "vram_used_mib": None,
        "timestamp": _utc_now_iso(),
    }

    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            total_mib = int(stat.ullTotalPhys // (1024 * 1024))
            free_mib = int(stat.ullAvailPhys // (1024 * 1024))
            telemetry["ram_total_mib"] = total_mib
            telemetry["ram_free_mib"] = free_mib
            telemetry["ram_used_mib"] = max(0, total_mib - free_mib)
            telemetry["ram_load_pct"] = int(stat.dwMemoryLoad)
    except Exception:
        pass

    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.free,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first_line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            if len(parts) >= 3:
                telemetry["vram_total_mib"] = int(float(parts[0]))
                telemetry["vram_free_mib"] = int(float(parts[1]))
                telemetry["vram_used_mib"] = int(float(parts[2]))
    except Exception:
        pass

    _LAST_MEM_TELEMETRY = dict(telemetry)
    _LAST_MEM_MONOTONIC = now_mono
    return telemetry


def _is_pid_alive(pid: int) -> bool:
    """Check whether a Windows (or POSIX) process ID is currently alive."""
    if not isinstance(pid, int) or pid <= 0:
        return False

    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _safe_update_relay_lock_status(lock_held: bool, active_agent: str | None) -> None:
    """Best-effort update of relay_status.json when acquiring/releasing the lock."""
    try:
        from core.handoff import update_relay_status

        update_relay_status(lock_held=lock_held, active_agent=active_agent)
    except Exception:
        pass


class SingleAgentLock:
    """Atomic file lock ensuring at most one Mistral agent runs at any instant."""

    def __init__(
        self,
        lock_path: Path | str = LOCK_FILE_PATH,
        agent_name: str = "unknown",
        timeout_s: float = 30.0,
        poll_interval_s: float = 0.2,
    ) -> None:
        self.lock_path = Path(lock_path)
        self.agent_name = agent_name
        self.timeout_s = float(timeout_s)
        self.poll_interval_s = float(poll_interval_s)
        self._acquired = False

    def _read_lock_info(self) -> dict[str, Any] | None:
        try:
            raw = self.lock_path.read_text(encoding="utf-8").strip()
            if not raw:
                return None
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _try_create_lock(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "agent": self.agent_name,
                "acquired_at": _utc_now_iso(),
            },
            ensure_ascii=False,
        )
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
        except Exception:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return True

    def acquire(self) -> "SingleAgentLock":
        ensure_runtime_dirs()
        deadline = time.monotonic() + self.timeout_s
        empty_seen_since: float | None = None

        while True:
            if self._try_create_lock():
                self._acquired = True
                if self.lock_path == LOCK_FILE_PATH:
                    _safe_update_relay_lock_status(lock_held=True, active_agent=self.agent_name)
                return self

            info = self._read_lock_info()
            if info is None:
                # Another process may be mid-write right after O_CREAT; allow a brief grace window.
                now = time.monotonic()
                if empty_seen_since is None:
                    empty_seen_since = now
                elif now - empty_seen_since >= 1.0:
                    try:
                        self.lock_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    empty_seen_since = None
                    continue
            else:
                empty_seen_since = None
                holder_pid = info.get("pid")
                if isinstance(holder_pid, int) and not _is_pid_alive(holder_pid):
                    # Stale lock from a crashed process: clean up and retry immediately.
                    try:
                        self.lock_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue

            if time.monotonic() >= deadline:
                holder_desc = json.dumps(info, ensure_ascii=False) if info else "unknown"
                raise RuntimeError(
                    f"SingleAgentLock timeout ({self.timeout_s}s) for agent '{self.agent_name}'; "
                    f"lock '{self.lock_path}' is still held by {holder_desc}"
                )

            time.sleep(self.poll_interval_s)

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            info = self._read_lock_info()
            if info is None or info.get("pid") == os.getpid():
                self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            self._acquired = False
            if self.lock_path == LOCK_FILE_PATH:
                _safe_update_relay_lock_status(lock_held=False, active_agent=None)

    def __enter__(self) -> "SingleAgentLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any]:
    """Strip <think> tags and Markdown fences, then parse the first balanced JSON object."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Cannot extract JSON object from empty text.")

    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    if "<think>" in cleaned.lower():
        # Unclosed <think> tag (model truncated before </think>): only trust JSON BEFORE <think>.
        # Never extract random JSON snippets (e.g. {"STR": 12, ...}) quoted inside an unclosed <think> block!
        idx = cleaned.lower().find("<think>")
        before = cleaned[:idx].strip()
        if "{" in before:
            cleaned = before
        else:
            raise ValueError("Truncated inside unclosed <think> block before final JSON output.")

    candidates: list[str] = []
    for match in _FENCE_RE.finditer(cleaned):
        block = match.group(1).strip()
        if block:
            candidates.append(block)
    candidates.append(cleaned)

    _PREFERRED_KEYS = ("actions", "action", "decision", "done", "next_key", "call_tool", "answer")
    decoder = json.JSONDecoder()
    for candidate in candidates:
        found: list[dict[str, Any]] = []
        pos = 0
        length = len(candidate)
        while pos < length:
            start = candidate.find("{", pos)
            if start == -1:
                break
            try:
                obj, end = decoder.raw_decode(candidate, start)
                if isinstance(obj, dict):
                    found.append(obj)
                    pos = end
                    continue
            except json.JSONDecodeError:
                pass
            pos = start + 1
        if found:
            for obj in reversed(found):
                if any(k in obj for k in _PREFERRED_KEYS):
                    return obj
            return found[-1]

    preview = cleaned[:300].replace("\n", " ")
    raise ValueError(f"No valid JSON object found in LLM output: {preview!r}")


def _encode_image_file(
    image_path: str | Path,
    max_width: int = VISION_MAX_WIDTH,
    prefer_jpeg: bool = False,
    jpeg_quality: int = 88,
) -> tuple[str, str]:
    path = Path(image_path)
    try:
        from PIL import Image as PILImage

        with PILImage.open(path) as img:
            mime, encoded = encode_pil_image_b64(
                img, max_width=max_width, fmt="JPEG" if prefer_jpeg else "PNG", quality=jpeg_quality,
            )
        if mime and encoded:
            return mime, encoded
    except (ImportError, OSError):
        pass
    mime, _ = mimetypes.guess_type(str(path))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return mime, b64


def encode_pil_image_b64(
    image: Any,
    *,
    max_width: int = VISION_MAX_WIDTH,
    fmt: str = "PNG",
    quality: int = 85,
) -> tuple[str, str] | tuple[None, None]:
    """Conserver les petits textes de l’interface en PNG à la résolution de référence."""
    if image is None:
        return None, None
    try:
        import io
        from PIL import Image as PILImage

        work_img = image.convert("RGB") if hasattr(image, "convert") else image
        if max_width > 0 and getattr(work_img, "width", 0) > max_width:
            new_h = max(1, int(round(work_img.height * (max_width / float(work_img.width)))))
            work_img = work_img.resize((max_width, new_h), PILImage.Resampling.LANCZOS)
        buf = io.BytesIO()
        target_fmt = (fmt or "PNG").upper()
        if target_fmt in ("JPG", "JPEG"):
            work_img.save(buf, format="JPEG", quality=int(quality), optimize=True)
            mime = "image/jpeg"
        else:
            work_img.save(buf, format="PNG", optimize=True)
            mime = "image/png"
        return mime, base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None, None


def _counters() -> dict:
    try:
        j = json.loads(BASALT_CONFIG_PATH.with_suffix(".totals.json").read_text(encoding="utf-8-sig"))
        return {k: j[k] for k in ("requests", "prompt", "reused", "written", "prompt_ms", "decode_ms")
                if type(j[k]) in (int, float)}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _profile(before: dict, response: dict, start: float, vision: bool) -> dict:
    stats = {"wall_s": round(time.monotonic() - start, 3), "vision": vision}
    usage = response.get("usage")
    if isinstance(usage, dict):
        for k in ("prompt_tokens", "completion_tokens"):
            if type(usage.get(k)) is int:
                stats[k] = usage[k]
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict) and type(details.get("cached_tokens")) is int:
            stats["cached_tokens"] = details["cached_tokens"]
    after = _counters()
    if (before and before.keys() == after.keys() and after.get("requests", 0) - before.get("requests", 0) == 1
            and all(after[k] >= before[k] for k in before)):
        stats.update({k: round(after[k] - before[k], 2) for k in before if k != "requests"})
    return stats


class BasaltHTTPBackend:
    """OpenAI-compatible HTTP client for the local Basalt inference server."""

    def __init__(
        self,
        base_url: str = BASALT_URL,
        model: str | None = None,
        timeout_s: float = 1800.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = float(timeout_s)
        self._session = requests.Session()

    def health(self) -> dict[str, Any]:
        url = f"{self.base_url}/health"
        try:
            resp = self._session.get(url, timeout=5)
            try:
                body: Any = resp.json()
            except ValueError:
                body = resp.text.strip()
            http_ok = resp.status_code == 200
            loaded = http_ok and isinstance(body, dict) and body.get("loaded") is True
            return {
                "ok": http_ok,
                "loaded": loaded,
                "loading": bool(http_ok and not loaded),
                "status_code": resp.status_code,
                "body": body,
            }
        except Exception as exc:
            return {"ok": False, "loaded": False, "loading": False, "status_code": 0, "error": str(exc)}

    def chat_json(
        self,
        system_prompt: str,
        user_text: str,
        image_path: str | Path | None = None,
        image_b64: str | None = None,
        image_mime: str = "image/png",
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        agent_name: str | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        mime = image_mime or "image/png"
        encoded_b64 = image_b64
        if encoded_b64 is None and image_path is not None:
            mime, encoded_b64 = _encode_image_file(image_path)

        if messages is not None:
            final_messages = copy.deepcopy(messages)
        else:
            if encoded_b64:
                user_content: Any = [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded_b64}"}},
                ]
            else:
                user_content = user_text
            final_messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ]

        effective_max_tokens = (
            int(max_tokens)
            if max_tokens is not None
            else (PLAYER_MAX_TOKENS if agent_name == "Joueur" else SPECIALIST_MAX_TOKENS)
        )
        effective_effort = reasoning_effort if reasoning_effort is not None else "max"

        last_exc: Exception | None = None
        for attempt in range(2):
            attempt_max_tokens = (
                effective_max_tokens + 512
                if (attempt > 0 and max_tokens is None and isinstance(last_exc, ValueError))
                else effective_max_tokens
            )
            payload: dict[str, Any] = {
                "messages": final_messages,
                "temperature": 0.1,
                "max_tokens": attempt_max_tokens,
                "reasoning_effort": effective_effort,
            }
            if self.model:
                payload["model"] = self.model

            try:
                before = _counters()
                start = time.monotonic()
                tracked = os.environ.get("KOTOR2_MONITOR")
                if tracked:
                    from core.live_state import mark_request
                    mark_request(agent_name, True)
                try:
                    resp = self._session.post(
                        f"{self.base_url}/v1/chat/completions",
                        json=payload,
                        timeout=self.timeout_s,
                    )
                finally:
                    if tracked:
                        mark_request(agent_name, False)
                if resp.status_code >= 500 and attempt == 0:
                    last_exc = requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
                    time.sleep(1.5)
                    continue
                resp.raise_for_status()
                data = resp.json()
                self.last_profile = _profile(before, data, start, bool(encoded_b64))
                choices = data.get("choices") or []
                if not choices:
                    raise ValueError(f"Basalt returned empty choices: {data}")
                finish_reason = str(choices[0].get("finish_reason") or "").strip().lower()
                if finish_reason == "length":
                    raise ValueError("Basalt response truncated (finish_reason=length).")
                message = choices[0].get("message") or {}
                content = message.get("content", "")
                if isinstance(content, list):
                    text_parts = [
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict) and part.get("type") == "text"
                    ]
                    content = "\n".join(text_parts)
                return extract_json_object(str(content))
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(1.0 if isinstance(exc, requests.RequestException) else 0.2)
                    continue
                raise
        assert last_exc is not None
        raise last_exc


class OpenCodeCLIBackend:
    """Optional CLI wrapper invoking `opencode run --model ... --format json`."""

    def __init__(
        self,
        model: str = "basalt/Mistral-5-Nano-Preview-MXFP4.basalt",
        timeout_s: float = 180.0,
    ) -> None:
        self.model = model
        self.timeout_s = float(timeout_s)

    def health(self) -> dict[str, Any]:
        exe = shutil.which("opencode")
        return {"ok": bool(exe), "executable": exe}

    def chat_json(
        self,
        system_prompt: str,
        user_text: str,
        image_path: str | Path | None = None,
        image_b64: str | None = None,
        image_mime: str = "image/png",
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        agent_name: str | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        del image_b64, image_mime, max_tokens, reasoning_effort, agent_name, messages
        prompt_parts = [
            "SYSTEM INSTRUCTIONS:",
            system_prompt.strip(),
            "",
            "USER REQUEST:",
            user_text.strip(),
        ]
        if image_path is not None:
            prompt_parts.append(f"\nATTACHED SCREENSHOT PATH: {Path(image_path)}")
        full_prompt = "\n".join(prompt_parts)

        cmd = [
            "opencode",
            "run",
            "--model",
            self.model,
            "--format",
            "json",
            full_prompt,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"opencode CLI failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )

        # opencode --format json may emit NDJSON events; try extracting assistant text first.
        collected_text: list[str] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                if isinstance(ev, dict):
                    part = ev.get("part") or {}
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        collected_text.append(part["text"])
                    elif isinstance(ev.get("text"), str):
                        collected_text.append(ev["text"])
                    elif isinstance(ev.get("content"), str):
                        collected_text.append(ev["content"])
            except json.JSONDecodeError:
                collected_text.append(line)

        combined = "\n".join(collected_text) if collected_text else proc.stdout
        return extract_json_object(combined)


class MockScriptedBackend:
    """Deterministic scripted backend supporting in-memory queues and cross-process JSON files."""

    def __init__(
        self,
        responses: dict[str, list[dict[str, Any]]] | list[dict[str, Any]] | None = None,
        script_path: str | Path | None = None,
        state_path: str | Path | None = None,
        default_nest: str = "default",
    ) -> None:
        self.default_nest = default_nest
        self.script_path = Path(script_path) if script_path else None
        if state_path is not None:
            self.state_path: Path | None = Path(state_path)
        elif self.script_path is not None:
            self.state_path = self.script_path.with_suffix(self.script_path.suffix + ".state.json")
        else:
            self.state_path = None

        self._in_memory_queues: dict[str, list[dict[str, Any]]] = {}
        self._in_memory_cursors: dict[str, int] = {}

        if responses is not None:
            if isinstance(responses, list):
                self._in_memory_queues[default_nest] = [copy.deepcopy(item) for item in responses]
            elif isinstance(responses, dict):
                for key, val in responses.items():
                    if isinstance(val, list):
                        self._in_memory_queues[key] = [copy.deepcopy(item) for item in val]
                    else:
                        self._in_memory_queues[key] = [copy.deepcopy(val)]

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "backend": "mock",
            "script_path": str(self.script_path) if self.script_path else None,
        }

    def _infer_nest_key(
        self,
        available_keys: dict[str, Any],
        agent_name: str | None,
        system_prompt: str,
    ) -> str:
        if agent_name and agent_name in available_keys:
            return agent_name
        if agent_name:
            lowered = agent_name.lower()
            for key in available_keys:
                if key.lower() == lowered:
                    return key
        for nest in ALL_NESTS:
            if nest in available_keys and nest.lower() in system_prompt.lower():
                return nest
        if self.default_nest in available_keys:
            return self.default_nest
        if "default" in available_keys:
            return "default"
        if available_keys:
            return next(iter(available_keys))
        return self.default_nest

    def _pop_from_script_file(self, agent_name: str | None, system_prompt: str) -> dict[str, Any]:
        assert self.script_path is not None
        raw = json.loads(self.script_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            script_map: dict[str, list[dict[str, Any]]] = {self.default_nest: raw}
        elif isinstance(raw, dict):
            script_map = {
                k: (v if isinstance(v, list) else [v]) for k, v in raw.items()
            }
        else:
            raise ValueError(f"Unsupported mock script format in {self.script_path}")

        key = self._infer_nest_key(script_map, agent_name, system_prompt)
        queue = script_map.get(key) or []
        if not queue:
            raise IndexError(f"Mock script has no responses for key '{key}' in {self.script_path}")

        state: dict[str, int] = {}
        if self.state_path and self.state_path.exists():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state = {str(k): int(v) for k, v in loaded.items()}
            except Exception:
                state = {}

        idx = state.get(key, 0)
        item = queue[idx] if idx < len(queue) else queue[-1]
        state[key] = idx + 1

        if self.state_path:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.state_path.with_suffix(f".tmp.{os.getpid()}")
            tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.state_path)

        return copy.deepcopy(item)

    def chat_json(
        self,
        system_prompt: str,
        user_text: str,
        image_path: str | Path | None = None,
        image_b64: str | None = None,
        image_mime: str = "image/png",
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        agent_name: str | None = None,
        messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        del user_text, image_path, image_b64, image_mime, max_tokens, reasoning_effort, messages

        if self.script_path is not None:
            return self._pop_from_script_file(agent_name=agent_name, system_prompt=system_prompt)

        key = self._infer_nest_key(self._in_memory_queues, agent_name, system_prompt)
        queue = self._in_memory_queues.get(key) or []
        if not queue:
            raise IndexError(f"MockScriptedBackend has no scripted response for '{key}'.")
        idx = self._in_memory_cursors.get(key, 0)
        item = queue[idx] if idx < len(queue) else queue[-1]
        self._in_memory_cursors[key] = idx + 1
        return copy.deepcopy(item)


def build_backend(
    backend_mode: str = "http",
    mock_script_path: str | Path | None = None,
    mock_state_path: str | Path | None = None,
    mock_responses: dict[str, list[dict[str, Any]]] | list[dict[str, Any]] | None = None,
    default_nest: str = "default",
) -> BasaltHTTPBackend | OpenCodeCLIBackend | MockScriptedBackend:
    """Factory returning the configured LLM backend."""
    mode = (backend_mode or "http").strip().lower()
    if mode == "http":
        return BasaltHTTPBackend()
    if mode == "opencode":
        return OpenCodeCLIBackend()
    if mode == "mock":
        return MockScriptedBackend(
            responses=mock_responses,
            script_path=mock_script_path,
            state_path=mock_state_path,
            default_nest=default_nest,
        )
    raise ValueError(f"Unknown backend_mode: {backend_mode!r}")


def _is_basalt_model_ready(status: dict[str, Any]) -> bool:
    if not status.get("ok"):
        return False
    if "loaded" in status:
        return status.get("loaded") is True
    body = status.get("body")
    return isinstance(body, dict) and body.get("loaded") is True


def start_basalt_server(
    config_path: Path | str = BASALT_CONFIG_PATH,
    wait_ready_s: float = 60.0,
) -> dict[str, Any]:
    """Launch Basalt server detached (if not reachable) and wait until model is actually loaded."""
    ensure_runtime_dirs()
    client = BasaltHTTPBackend()
    status = client.health()
    if _is_basalt_model_ready(status):
        return {
            "started": False,
            "already_running": True,
            "ready": True,
            "health": status,
            "config_path": str(config_path),
        }

    # Serveur deja joignable mais modele encore en cours de chargement (loaded=False, ex. percent=12) :
    # ne surtout pas lancer une 2e instance ; attendre la fin du chargement dans le delai imparti.
    if status.get("ok"):
        deadline = time.monotonic() + float(wait_ready_s)
        last_health = status
        while time.monotonic() < deadline:
            time.sleep(0.5)
            last_health = client.health()
            if _is_basalt_model_ready(last_health):
                return {
                    "started": False,
                    "already_running": True,
                    "ready": True,
                    "waited_for_load": True,
                    "health": last_health,
                    "config_path": str(config_path),
                }
            if not last_health.get("ok"):
                break
        return {
            "started": False,
            "already_running": False,
            "ready": False,
            "loading": bool(last_health.get("ok") and not _is_basalt_model_ready(last_health)),
            "health": last_health,
            "config_path": str(config_path),
        }

    cfg = Path(config_path)
    if not BASALT_EXE.is_file():
        raise FileNotFoundError(f"Basalt executable not found: {BASALT_EXE}")
    if not cfg.is_file():
        raise FileNotFoundError(f"Basalt config not found: {cfg}")

    creation_flags = 0
    if os.name == "nt":
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    log_handle = _BASALT_LOG_FILE.open("ab")
    try:
        proc = subprocess.Popen(
            [str(BASALT_EXE), "serve", "--config", str(cfg)],
            cwd=str(BASALT_EXE.parent),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
            close_fds=True,
        )
    finally:
        log_handle.close()

    _BASALT_PID_FILE.write_text(str(proc.pid), encoding="utf-8")

    deadline = time.monotonic() + float(wait_ready_s)
    last_health = {"ok": False, "loaded": False}
    while time.monotonic() < deadline:
        last_health = client.health()
        if _is_basalt_model_ready(last_health):
            return {
                "started": True,
                "already_running": False,
                "ready": True,
                "pid": proc.pid,
                "health": last_health,
                "log_file": str(_BASALT_LOG_FILE),
            }
        if not _is_pid_alive(proc.pid):
            break
        time.sleep(0.5)

    return {
        "started": False,
        "already_running": False,
        "ready": False,
        "loading": bool(last_health.get("ok") and not _is_basalt_model_ready(last_health)),
        "pid": proc.pid,
        "health": last_health,
        "log_file": str(_BASALT_LOG_FILE),
    }


def stop_basalt_server() -> dict[str, Any]:
    """Stop the detached Basalt server recorded in basalt_server.pid (or via basalt.exe)."""
    stopped_pids: list[int] = []
    if _BASALT_PID_FILE.is_file():
        try:
            pid = int(_BASALT_PID_FILE.read_text(encoding="utf-8").strip())
            if _is_pid_alive(pid):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                stopped_pids.append(pid)
        except Exception:
            pass
        finally:
            try:
                _BASALT_PID_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    health = BasaltHTTPBackend().health()
    return {
        "stopped_pids": stopped_pids,
        "still_running": bool(health.get("ok")),
        "health": health,
    }
