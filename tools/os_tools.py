import ctypes
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from tools import hud

PROJECTS_DIR = Path(r"D:\Projects")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Win32 virtual-key codes for media and volume keys
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MEDIA_KEYS = {
    "play": 0xB3,
    "pause": 0xB3,
    "play_pause": 0xB3,
    "resume": 0xB3,
    "next": 0xB0,
    "skip": 0xB0,
    "prev": 0xB1,
    "previous": 0xB1,
    "stop": 0xB2,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
}


def _with_audio_device(fn):
    """Initialize COM on the current worker thread and pass (device, endpoint_volume)."""
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        device = AudioUtilities.GetSpeakers()
        if hasattr(device, "EndpointVolume"):
            volume = device.EndpointVolume
        else:
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume

            interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = interface.QueryInterface(IAudioEndpointVolume)
        return fn(device, volume)
    finally:
        comtypes.CoUninitialize()


def _tap_key(vk_code: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY, 0)
    time.sleep(0.03)
    user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


# ---------------- VOLUME & MEDIA CONTROL ----------------

def get_volume() -> str:
    """Check the current Windows master speaker volume percentage and mute state."""
    try:
        pct, muted = _with_audio_device(
            lambda dev, vol: (
                round(dev.volume_percent)
                if hasattr(dev, "volume_percent")
                else round(vol.GetMasterVolumeLevelScalar() * 100),
                bool(vol.GetMute()),
            )
        )
    except Exception as err:
        return f"Couldn't read volume: {err}"

    state = " (muted)" if muted else ""
    return f"System volume is at {pct}%{state}, Sir."


def set_volume(level: int) -> str:
    """Set the Windows master volume to an exact percentage from 0 to 100.

    Args:
        level: Target volume percentage (0 to 100)
    """
    target = max(0, min(100, int(level)))
    try:
        def _apply(dev, vol):
            if hasattr(dev, "volume_percent"):
                dev.volume_percent = target
            else:
                vol.SetMasterVolumeLevelScalar(target / 100.0, None)
            if target > 0 and vol.GetMute():
                vol.SetMute(0, None)

        _with_audio_device(_apply)
    except Exception as err:
        return f"Couldn't set volume: {err}"

    hud.log(f"Volume set to {target}%")
    return f"Volume set to {target} percent, Sir."


def change_volume(delta: int) -> str:
    """Raise or lower the current Windows volume by a relative amount (e.g. +15 or -20).

    Args:
        delta: Positive number to increase volume, negative number to decrease it
    """
    try:
        def _adjust(dev, vol):
            cur = (
                dev.volume_percent
                if hasattr(dev, "volume_percent")
                else vol.GetMasterVolumeLevelScalar() * 100.0
            )
            new_val = max(0, min(100, round(cur + int(delta))))
            if hasattr(dev, "volume_percent"):
                dev.volume_percent = new_val
            else:
                vol.SetMasterVolumeLevelScalar(new_val / 100.0, None)
            if new_val > 0 and vol.GetMute():
                vol.SetMute(0, None)
            return new_val

        updated = _with_audio_device(_adjust)
    except Exception as err:
        return f"Couldn't adjust volume: {err}"

    hud.log(f"Volume adjusted to {updated}%")
    return f"Volume is now {updated} percent, Sir."


def set_mute(muted: bool) -> str:
    """Mute or unmute the Windows master speakers.

    Args:
        muted: True to mute audio, False to unmute
    """
    flag = 1 if muted else 0
    try:
        _with_audio_device(lambda _dev, vol: vol.SetMute(flag, None))
    except Exception as err:
        return f"Couldn't change mute state: {err}"

    label = "muted" if muted else "unmuted"
    hud.log(f"System audio {label}")
    return f"Audio {label}, Sir."


def media_control(action: str) -> str:
    """Control media playback (YouTube, Spotify, VLC, browser audio) using Windows media keys.

    Args:
        action: One of: play_pause, play, pause, next, prev, stop
    """
    key_name = action.lower().strip().replace(" ", "_").replace("-", "_")
    vk = MEDIA_KEYS.get(key_name)
    if vk is None:
        return "Valid actions: play_pause, play, pause, next, prev, stop."

    _tap_key(vk)
    hud.log(f"Media key: {key_name}")
    return f"Sent {key_name.replace('_', ' ')} command, Sir."


# ---------------- SAFE PYTHON RUNNER ----------------

def _find_project_python(script_path: Path) -> str:
    """Use the project's own venv Python if one exists inside D:\\Projects, else sys.executable."""
    root = PROJECTS_DIR.resolve()
    for parent in script_path.parents:
        for venv_name in ("venv", ".venv"):
            candidate = parent / venv_name / "Scripts" / "python.exe"
            if candidate.exists():
                return str(candidate)
        if parent == root:
            break
    return sys.executable


def run_python_script(script_path: str, args: str = "", timeout: int = 15) -> str:
    """Run a Python (.py) file inside D:\\Projects and return its stdout, stderr, and exit code.

    Use this to test a script, reproduce a traceback, or verify a fix directly without screenshots.

    Args:
        script_path: Full path to the .py file, or relative path inside D:\\Projects
        args: Optional CLI arguments string (e.g. '--debug input.txt')
        timeout: Max runtime in seconds (3 to 30)
    """
    raw = Path(script_path).expanduser()
    target = (raw if raw.is_absolute() else PROJECTS_DIR / raw).resolve()
    allowed_root = PROJECTS_DIR.resolve()

    if allowed_root not in target.parents:
        return "For safety, I only run Python scripts located inside D:\\Projects."
    if not target.exists() or not target.is_file() or target.suffix.lower() != ".py":
        return f"Python file not found: {target}"

    secs = max(3, min(30, int(timeout)))
    python_exe = _find_project_python(target)
    cmd = [python_exe, str(target)]
    if args.strip():
        try:
            cmd.extend(shlex.split(args, posix=False))
        except ValueError as err:
            return f"Could not parse arguments: {err}"

    hud.log(f"Running {target.name}...")
    start = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(target.parent),
            capture_output=True,
            text=True,
            timeout=secs,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        hud.log(f"Timed out: {target.name}")
        return f"'{target.name}' timed out after {secs} seconds."
    except Exception as err:
        return f"Failed to run '{target.name}': {err}"

    elapsed = time.time() - start
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    parts = [f"Exit code: {proc.returncode} ({elapsed:.1f}s)"]
    if out:
        parts.append("STDOUT:\n" + out[:2200])
    if err:
        parts.append("STDERR:\n" + err[:2200])
    if not out and not err:
        parts.append("(No console output)")

    hud.log(f"Finished {target.name} (exit {proc.returncode})")
    return "\n\n".join(parts)


# ---------------- GIT HELPER ----------------

def _resolve_repo(project: str) -> Path | None:
    name = (project or "ai-assistant").strip()
    raw = Path(name).expanduser()
    candidate = (raw if raw.is_absolute() else PROJECTS_DIR / raw).resolve()
    root = PROJECTS_DIR.resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate if candidate.exists() and candidate.is_dir() else None


def _run_git(repo: Path, args: list[str]) -> str:
    if not shutil.which("git"):
        return "Git is not installed or not on PATH."
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as err:
        return f"Git error: {err}"
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return output[:3500] or "(No output)"


def git_status(project: str = "ai-assistant") -> str:
    """Check git branch and modified/untracked files for a project inside D:\\Projects.

    Args:
        project: Folder name inside D:\\Projects (default: 'ai-assistant')
    """
    repo = _resolve_repo(project)
    if not repo:
        return f"Project folder '{project}' not found inside D:\\Projects."
    hud.log(f"git status ({repo.name})")
    return _run_git(repo, ["status", "-sb"])


def git_diff(project: str = "ai-assistant") -> str:
    """View a summary of uncommitted code changes inside a D:\\Projects git repository.

    Args:
        project: Folder name inside D:\\Projects (default: 'ai-assistant')
    """
    repo = _resolve_repo(project)
    if not repo:
        return f"Project folder '{project}' not found inside D:\\Projects."
    hud.log(f"git diff ({repo.name})")
    return _run_git(repo, ["diff", "--stat"]) + "\n\n" + _run_git(repo, ["diff"])[:2400]


def git_commit(message: str, project: str = "ai-assistant") -> str:
    """Stage all changes and create a git checkpoint commit in a D:\\Projects repository.

    Args:
        message: Clear commit message describing what changed
        project: Folder name inside D:\\Projects (default: 'ai-assistant')
    """
    repo = _resolve_repo(project)
    if not repo:
        return f"Project folder '{project}' not found inside D:\\Projects."
    clean_msg = message.strip()
    if not clean_msg:
        return "Please provide a commit message."

    add_out = _run_git(repo, ["add", "-A"])
    commit_out = _run_git(repo, ["commit", "-m", clean_msg])
    hud.log(f"git commit ({repo.name})")
    return f"{commit_out}" if "nothing to commit" in commit_out.lower() else f"Committed checkpoint in {repo.name}:\n{commit_out}\n{add_out}".strip()


OS_TOOLS = {
    "get_volume": get_volume,
    "set_volume": set_volume,
    "change_volume": change_volume,
    "set_mute": set_mute,
    "media_control": media_control,
    "run_python_script": run_python_script,
    "git_status": git_status,
    "git_diff": git_diff,
    "git_commit": git_commit,
}