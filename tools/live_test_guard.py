"""Back up the game's and the tool's settings before a live test, put them back after.

Every live test on a developer PC should go through this tool so neither game
nor tool settings are left mutated:

    python tools/live_test_guard.py run --name 101 -- <command> [args]
        backup, run the command, then put the settings back even when the
        command fails or is stopped (Ctrl+C). Add --close-game to close the
        game first (it writes its settings back when it closes).
    python tools/live_test_guard.py backup --name 101
    ... test by hand or with your own script ...
    python tools/live_test_guard.py restore            (the newest backup)
    python tools/live_test_guard.py check              (what differs now)

What is backed up (.local-dev/settings-backup/<time>-<name>/):
- registry HKCU\\Software\\ProximaBeta\\NIKKE (and DirectX UserGpuPreferences):
  the game's settings if present;
- the tool's settings: configs/ and yes_nk_config.json of this checkout, plus
  %LOCALAPPDATA%\\yes-nk\\data\\apps\\yes-nk\\working\\configs if installed.

``keep_until_exit()`` provides the same guarantee for Python tools that touch
settings in-process (e.g. ``tools/dev/render_shell.py``).
"""

from __future__ import annotations

import argparse
import atexit
import base64
import datetime as _dt
import filecmp
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR = ROOT / ".local-dev" / "settings-backup"
GAME_KEY = r"Software\ProximaBeta\NIKKE"
GAME_EXE_NAMES = ("nikke.exe",)
SETTING_NAME = re.compile(
    r"screenmanager|unityselectmonitor|fullscreen|resolution|quality|language|"
    r"volume|sound|bgm|sfx|voice|graphic|fps|framerate|vsync|bright|display|"
    r"option|setting|autohdr",
    re.IGNORECASE,
)
EXIT_GAME_OPEN = 3


def print(*parts, **kwargs):  # noqa: A001
    """print that never fails on a console that cannot encode Chinese (cp1252, cp950)."""
    import builtins

    stream = kwargs.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    text = kwargs.get("sep", " ").join(str(part) for part in parts)
    text = text.encode(encoding, "replace").decode(encoding, "replace")
    builtins.print(text, **{k: v for k, v in kwargs.items() if k != "sep"})


# ------------------------------------------------------------- registry ---


def _winreg():
    try:
        import winreg
    except ImportError:
        return None
    return winreg


def read_registry(winreg=None, key_path: str = GAME_KEY) -> dict | None:
    """Every value under the key (and its subkeys): {"sub\\name": [type, data]}."""
    winreg = winreg or _winreg()
    if winreg is None:
        return None
    values: dict[str, list] = {}

    def walk(path: str, prefix: str) -> bool:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return False
        with key:
            index = 0
            while True:
                try:
                    name, data, kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                values[prefix + name] = [kind, _encode(data)]
                index += 1
            index = 0
            subkeys = []
            while True:
                try:
                    subkeys.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
        for sub in subkeys:
            walk(path + "\\" + sub, prefix + sub + "\\")
        return True

    if not walk(key_path, ""):
        return None
    return values


def _encode(data):
    if isinstance(data, bytes):
        return {"b64": base64.b64encode(data).decode("ascii")}
    return data


def _decode(data):
    if isinstance(data, dict) and "b64" in data:
        return base64.b64decode(data["b64"])
    return data


def is_setting(name: str) -> bool:
    return bool(SETTING_NAME.search(name.rsplit("\\", 1)[-1]))


def registry_diff(before: dict | None, now: dict | None) -> dict:
    """{"changed": [...], "removed": [...], "added": [...]} value names."""
    before = before or {}
    now = now or {}
    return {
        "changed": sorted(n for n in before if n in now and before[n] != now[n]),
        "removed": sorted(n for n in before if n not in now),
        "added": sorted(n for n in now if n not in before),
    }


def write_registry_values(values: dict, names, winreg=None, key_path: str = GAME_KEY) -> list[str]:
    """Put ``names`` back as in ``values``; return the names written."""
    winreg = winreg or _winreg()
    written = []
    for name in names:
        kind, data = values[name]
        sub, _, value_name = name.rpartition("\\")
        path = key_path + ("\\" + sub if sub else "")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, value_name, 0, kind, _decode(data))
        written.append(name)
    return written


def delete_registry_values(names, winreg=None, key_path: str = GAME_KEY) -> list[str]:
    """Remove values the backup did not have; return the names removed."""
    winreg = winreg or _winreg()
    removed = []
    for name in names:
        sub, _, value_name = name.rpartition("\\")
        path = key_path + ("\\" + sub if sub else "")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, value_name)
        except FileNotFoundError:
            continue
        removed.append(name)
    return removed


# ---------------------------------------------------------------- files ---


def config_folders() -> dict[str, Path]:
    """The tool's settings folders: this checkout's and the installed tool's."""
    folders = {"checkout": ROOT / "configs"}
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders["installed"] = (
            Path(local) / "yes-nk" / "data" / "apps" / "yes-nk" / "working" / "configs"
        )
    return folders


def _files(folder: Path) -> dict[str, Path]:
    if not folder.is_dir():
        return {}
    return {
        path.relative_to(folder).as_posix(): path for path in folder.rglob("*") if path.is_file()
    }


def copy_folder(source: Path, target: Path) -> int:
    count = 0
    for relative, path in _files(source).items():
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        count += 1
    return count


def folder_diff(saved: Path, live: Path) -> dict:
    saved_files, live_files = _files(saved), _files(live)
    return {
        "changed": sorted(
            name
            for name in saved_files
            if name in live_files
            and not filecmp.cmp(saved_files[name], live_files[name], shallow=False)
        ),
        "removed": sorted(name for name in saved_files if name not in live_files),
        "added": sorted(name for name in live_files if name not in saved_files),
    }


def restore_folder(saved: Path, live: Path, *, remove_added: bool = False) -> list[str]:
    """Copy changed and removed files back; with ``remove_added`` also delete added files."""
    diff = folder_diff(saved, live)
    put_back = diff["changed"] + diff["removed"]
    for name in put_back:
        destination = live / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(saved / name, destination)
    if remove_added:
        for name in diff["added"]:
            (live / name).unlink()
    return put_back


# ----------------------------------------------------------------- game ---


def game_running() -> bool:
    """Whether nikke.exe is running on this PC (main desktop or 桌面分身)."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        for process in psutil.process_iter(["name"]):
            if (process.info.get("name") or "").lower() in GAME_EXE_NAMES:
                return True
        return False
    if os.name != "nt":
        return False
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq nikke.exe", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return "nikke.exe" in out.lower()


def _session_of(pid: int) -> int | None:
    """Windows login session of a process."""
    try:
        import ctypes

        session = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(int(pid), ctypes.byref(session)):
            return session.value
    except (AttributeError, OSError, ValueError):
        pass
    return None


def game_sessions() -> dict[int, int | None]:
    """{pid: session} of every running game."""
    try:
        import psutil
    except ImportError:
        return {}
    return {
        p.pid: _session_of(p.pid)
        for p in psutil.process_iter(["name"])
        if (p.info.get("name") or "").lower() in GAME_EXE_NAMES
    }


CLOSED, NOT_CLOSED, IN_CLONE = "closed", "not_closed", "in_clone"
CLOSE_MESSAGES = {
    NOT_CLOSED: "游戏没有关掉（可能有游戏自己的弹窗）：请手动关闭后再运行 restore。",
    IN_CLONE: (
        "游戏在桌面分身中运行（另一个 Windows 会话），无法从主桌面直接关闭。"
        "请通过工具自带的流程结束分身（或在分身内关闭游戏）后再运行 restore。"
    ),
}


def close_game(wait: float = 30.0) -> str:
    """Close the game cleanly via SC_CLOSE (never by force)."""
    if not game_running():
        return CLOSED
    sessions = game_sessions()
    own = _session_of(os.getpid())
    if (
        own is not None
        and sessions
        and all(session is not None and session != own for session in sessions.values())
    ):
        return IN_CLONE
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return NOT_CLOSED
    pids = {pid for pid, session in sessions.items() if session in (own, None)}

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            if win32process.GetWindowThreadProcessId(hwnd)[1] in pids:
                win32gui.PostMessage(hwnd, win32con.WM_SYSCOMMAND, win32con.SC_CLOSE, 0)

    win32gui.EnumWindows(visit, None)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not game_running():
            return CLOSED
        time.sleep(1)
    if all(pid not in pids for pid in game_sessions()):
        return IN_CLONE
    return NOT_CLOSED


# --------------------------------------------------------------- backup ---


def backup(name: str = "", *, folders: dict[str, Path] | None = None, winreg=None) -> Path:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / (stamp + (f"-{_safe(name)}" if name else ""))
    suffix = 1
    while target.exists():
        suffix += 1
        target = target.with_name(f"{target.name}-{suffix}")
    target.mkdir(parents=True)
    registry = read_registry(winreg)
    folders = config_folders() if folders is None else folders
    override_file = ROOT / "yes_nk_config.json"
    meta = {
        "name": name,
        "at": stamp,
        "registry_key": "HKCU\\" + GAME_KEY,
        "registry_found": registry is not None,
        "folders": {label: str(path) for label, path in folders.items() if path.is_dir()},
        "override_config": str(override_file) if override_file.is_file() else "",
        "game_running": game_running(),
    }
    (target / "registry.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for label, path in folders.items():
        if path.is_dir():
            copy_folder(path, target / "configs" / label)
    if override_file.is_file():
        shutil.copy2(override_file, target / "yes_nk_config.json")
    (target / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return target


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", name)[:40]


def latest_backup() -> Path | None:
    if not BACKUP_DIR.is_dir():
        return None
    found = sorted(path for path in BACKUP_DIR.iterdir() if (path / "meta.json").is_file())
    return found[-1] if found else None


def _load(target: Path) -> tuple[dict, dict | None]:
    meta = json.loads((target / "meta.json").read_text(encoding="utf-8"))
    registry = json.loads((target / "registry.json").read_text(encoding="utf-8"))
    return meta, registry


def check(target: Path, *, winreg=None) -> dict:
    """What differs now from the backup."""
    meta, registry = _load(target)
    now = read_registry(winreg) if meta.get("registry_found") else None
    report: dict = {"registry": registry_diff(registry, now) if registry is not None else None}
    for label, path in meta.get("folders", {}).items():
        report[f"configs:{label}"] = folder_diff(target / "configs" / label, Path(path))
    saved_override = target / "yes_nk_config.json"
    live_override = Path(meta["override_config"]) if meta.get("override_config") else None
    if saved_override.is_file() and live_override is not None:
        if not live_override.is_file():
            report["yes_nk_config.json"] = {"changed": [], "removed": ["yes_nk_config.json"], "added": []}
        elif not filecmp.cmp(saved_override, live_override, shallow=False):
            report["yes_nk_config.json"] = {"changed": ["yes_nk_config.json"], "removed": [], "added": []}
        else:
            report["yes_nk_config.json"] = {"changed": [], "removed": [], "added": []}
    return report


def restore(target: Path, *, everything: bool = False, winreg=None, game_open=None) -> dict:
    """Put the settings back. Returns {"game_open": True} if game is still open."""
    meta, registry = _load(target)
    running = game_running() if game_open is None else game_open
    if running:
        return {"game_open": True}
    result: dict = {
        "game_open": False,
        "registry": [],
        "registry_deleted": [],
        "registry_left": [],
        "configs": {},
        "configs_deleted": {},
    }
    if registry is not None:
        diff = registry_diff(registry, read_registry(winreg))
        names = diff["changed"] + diff["removed"]
        wanted = [n for n in names if everything or is_setting(n)]
        result["registry"] = write_registry_values(registry, wanted, winreg)
        extra = [n for n in diff["added"] if everything or is_setting(n)]
        result["registry_deleted"] = delete_registry_values(extra, winreg)
        result["registry_left"] = [
            n for n in names + diff["added"] if n not in wanted and n not in extra
        ]
    for label, path in meta.get("folders", {}).items():
        saved = target / "configs" / label
        added = folder_diff(saved, Path(path))["added"]
        result["configs"][label] = restore_folder(saved, Path(path), remove_added=True)
        result["configs_deleted"][label] = added
    saved_override = target / "yes_nk_config.json"
    live_override = Path(meta["override_config"]) if meta.get("override_config") else None
    if saved_override.is_file() and live_override is not None:
        if not live_override.is_file() or not filecmp.cmp(saved_override, live_override, shallow=False):
            shutil.copy2(saved_override, live_override)
            result["configs"]["yes_nk_config.json"] = ["yes_nk_config.json"]
    return result


def _print_restore(result: dict, target: Path) -> int:
    if result.get("game_open"):
        print(
            "游戏还在运行，未执行还原（游戏关闭时会覆写设置）。\n"
            f"关闭游戏后再跑：python tools/live_test_guard.py restore --backup {target}\n"
            "当前差异："
        )
        _print_check(check(target))
        return EXIT_GAME_OPEN
    print(f"已还原（备份 {target.name}）：")
    print(f"  游戏注册表还原 {len(result['registry'])} 项：{', '.join(result['registry']) or '无'}")
    if result.get("registry_deleted"):
        print(
            f"  测试新增的游戏设置已删除 {len(result['registry_deleted'])} 项："
            f"{', '.join(result['registry_deleted'])}"
        )
    if result.get("registry_left"):
        print(
            f"  另有 {len(result['registry_left'])} 项未动（账号/进度等）："
            f"{', '.join(result['registry_left'][:10])}；如需一并还原请加 --all"
        )
    for label, files in result.get("configs", {}).items():
        print(f"  工具配置 {label} 还原：{', '.join(files) or '无'}")
        deleted = result.get("configs_deleted", {}).get(label)
        if deleted:
            print(f"    测试新增的文件已删除：{', '.join(deleted)}")
    return 0


def _print_check(report: dict) -> bool:
    clean = True
    for part, diff in report.items():
        if diff is None:
            print(f"{part}: 无备份（本机无对应游戏注册表）")
            continue
        lines = [f"{kind} {', '.join(names)}" for kind, names in diff.items() if names]
        if part == "registry" and diff:
            settings = [n for kind in ("changed", "removed", "added") for n in diff[kind]]
            if any(is_setting(n) for n in settings):
                clean = False
        elif any(diff.get(kind) for kind in ("changed", "removed", "added")):
            clean = False
        print(f"{part}: {'; '.join(lines) if lines else '与备份一致'}")
    return clean


# ------------------------------------------------------------ in-process ---


MANIFEST = "keep.json"


def keep_until_exit(paths, *, name: str = "", after_exit: bool = False):
    """Copy ``paths`` (files or folders) now; return a callable that puts them
    back and removes what did not exist before. Also runs at normal exit."""
    saved = BACKUP_DIR / (
        "keep-"
        + _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        + (f"-{_safe(name)}" if name else "")
    )
    saved.mkdir(parents=True, exist_ok=True)
    entries = []
    for index, raw in enumerate(paths):
        path = Path(raw).resolve()
        copy = saved / str(index)
        if path.is_dir():
            copy_folder(path, copy)
            kind = "dir"
        elif path.is_file():
            shutil.copy2(path, copy)
            kind = "file"
        else:
            kind = "missing"
        entries.append({"path": str(path), "copy": str(copy), "kind": kind})
    (saved / MANIFEST).write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    def put_back() -> None:
        put_back_kept(saved)

    atexit.register(put_back)
    if after_exit:
        _start_put_back_after(saved, os.getpid())
    return put_back


def put_back_kept(saved: Path) -> list[str]:
    """Restore what keep_until_exit copied to ``saved`` (idempotent)."""
    manifest = saved / MANIFEST
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    try:
        manifest.unlink()
    except OSError:
        return []
    problems = []
    for entry in entries:
        path, copy, kind = Path(entry["path"]), Path(entry["copy"]), entry["kind"]
        try:
            if kind == "missing":
                if path.is_dir():
                    shutil.rmtree(path)
                elif path.exists():
                    path.unlink()
            elif kind == "file":
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy, path)
            else:
                restore_folder(copy, path, remove_added=True)
        except OSError as exc:
            problems.append(f"{path}：{exc}")
            print(f"live_test_guard: 没能还原 {path}：{exc}", file=sys.stderr)
    shutil.rmtree(saved, ignore_errors=True)
    return problems


def _start_put_back_after(saved: Path, pid: int) -> None:
    command = [sys.executable, str(Path(__file__).resolve()), "put-back", str(saved), str(pid)]
    options: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        options["start_new_session"] = True
    try:
        subprocess.Popen(command, **options)
    except OSError as exc:
        print(f"live_test_guard: 没能启动还原辅助进程：{exc}", file=sys.stderr)


def _wait_for_exit(pid: int, limit: float = 6 * 3600) -> None:
    try:
        import psutil
    except ImportError:
        psutil = None
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if psutil is not None:
            if not psutil.pid_exists(pid):
                return
        else:
            try:
                os.kill(pid, 0)
            except OSError:
                return
        time.sleep(0.2)


# ------------------------------------------------------------------ CLI ---


def _say_close(result: str) -> None:
    if result != CLOSED:
        print(CLOSE_MESSAGES[result])


def _pick(arg: str | None) -> Path:
    target = Path(arg) if arg else latest_backup()
    if target is None or not (target / "meta.json").is_file():
        raise SystemExit("找不到备份：请先跑 python tools/live_test_guard.py backup")
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("backup")
    one.add_argument("--name", default="")
    for command in ("restore", "check"):
        sub = commands.add_parser(command)
        sub.add_argument("--backup", help="backup folder (default: the newest)")
        if command == "restore":
            sub.add_argument("--all", action="store_true", help="also non-setting values")
            sub.add_argument("--close-game", action="store_true")
    later = commands.add_parser("put-back", help=argparse.SUPPRESS)
    later.add_argument("saved")
    later.add_argument("pid", type=int)
    run = commands.add_parser("run")
    run.add_argument("--name", default="")
    run.add_argument("--close-game", action="store_true", help="close the game before restoring")
    run.add_argument("--all", action="store_true")
    run.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if args.command == "put-back":
        _wait_for_exit(args.pid)
        return 1 if put_back_kept(Path(args.saved)) else 0
    if args.command == "backup":
        target = backup(args.name)
        print(f"已备份到 {target}")
        return 0
    if args.command == "check":
        clean = _print_check(check(_pick(args.backup)))
        return 0 if clean else 1
    if args.command == "restore":
        target = _pick(args.backup)
        if args.close_game:
            _say_close(close_game())
        return _print_restore(restore(target, everything=args.all), target)

    command = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not command:
        parser.error("run needs a command after --")
    target = backup(args.name)
    print(f"已备份到 {target}")
    code = 1
    previous = signal.getsignal(signal.SIGINT)
    try:
        code = subprocess.call(command)
    except KeyboardInterrupt:
        code = 130
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if args.close_game:
            _say_close(close_game())
        restored = _print_restore(restore(target, everything=args.all), target)
        signal.signal(signal.SIGINT, previous)
    return code or restored


if __name__ == "__main__":
    sys.exit(main())
