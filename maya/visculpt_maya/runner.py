"""Opt-in external vision worker. The panel confirms transmission before start()."""
import os
from pathlib import Path
import subprocess
import threading


_ROOT = Path(__file__).resolve().parents[2]
_JOB = threading.Lock()
_TIMEOUT = 20 * 60


def busy():
    return _JOB.locked()


def _environment(python):
    # Use the repository's virtual environment, never Maya's Python or DLL path.
    required = {
        "SYSTEMROOT", "WINDIR", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME",
        "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "HTTPS_PROXY",
        "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
        "GEMINI_API_KEY", "CUSTOM_API_KEY", "DASHSCOPE_API_KEY", "LMSTUDIO_API_KEY",
        "XAI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in required}
    env.update(PATH=str(python.parent) + os.pathsep + os.defpath,
               PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1")
    return env


def _result(folder, proc):
    # Report only the CLI's known outcomes, never provider output, stderr or argv.
    lines = proc.stdout.splitlines()
    if len(lines) >= 2 and lines[-2].startswith("Audit: "):
        audit = Path(lines[-2][len("Audit: "):])
        if audit.parent == folder and audit.match("agent-*.json") and audit.is_file():
            prefix = "For manual review in Maya: "
            if proc.returncode == 0 and lines[-1].startswith(prefix):
                proposal = Path(lines[-1][len(prefix):])
                if (proposal.parent.parent == folder and proposal.match("candidate-*/proposal.json")
                        and proposal.is_file()):
                    return True, "\n".join(lines[-2:])
            if proc.returncode == 1 and lines[-1] in (
                "No recommendation: abstained", "No recommendation: exhausted"
            ):
                return False, "\n".join(lines[-2:])
    return False, "No verified result. Check the case, ViSculpt .env, vision model and uv sync."


def start(folder, goal, on_done):
    """Launch one approved job. Defer on_done(success, message) to the Maya UI."""
    if not callable(on_done) or not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
        raise ValueError("Provide a callback and a goal of 1–2000 characters.")
    if "\0" in goal:
        raise ValueError("Invalid goal.")
    folder = Path(folder).resolve()
    if not (folder / "case.json").is_file():
        raise ValueError("Save a Maya case before planning.")
    script = _ROOT / "maya" / "agent_cli.py"
    python = _ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not script.is_file() or not python.is_file():
        raise RuntimeError("Open Maya tools from the ViSculpt checkout and run uv sync there first.")
    from maya.utils import executeDeferred

    def worker():
        try:
            proc = subprocess.run(
                [str(python), str(script), str(folder), "--goal=" + goal, "--send-views"],
                cwd=str(_ROOT), env=_environment(python), shell=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", errors="replace", timeout=_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            result = _result(folder, proc)
        except subprocess.TimeoutExpired:
            result = False, "Planner timed out after 20 minutes. No proposal loaded."
        except Exception:
            # A subprocess exception can contain the goal or credentials.
            result = False, "Planner failed. Check the external environment and case."
        finally:
            _JOB.release()
        executeDeferred(lambda: on_done(*result))

    if not _JOB.acquire(blocking=False):
        raise RuntimeError("A Maya planner job is already running.")
    try:
        threading.Thread(target=worker, name="ViSculptPlanner", daemon=True).start()
    except Exception:
        _JOB.release()
        raise
