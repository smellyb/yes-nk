"""Unit tests never touch the real PC.

``yes_nk.compat.real_pc_guard`` stands in for Win32 input/window/registry/
process calls and protected ``%LOCALAPPDATA%\\yes-nk`` writes while unit tests
run. These tests verify the guard blocks real input, dangerous subprocesses,
registry mutations, and protected filesystem writes during test mode, while
staying disabled in normal app entrypoints.
"""

from __future__ import annotations

import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from yes_nk.compat import real_pc_guard as guard

# Ensure the guard is active during this unittest run even if yes_nk/__init__.py
# has not yet installed it automatically.
guard.install()

ROOT = Path(__file__).resolve().parents[1]

DLLS = r"user32|kernel32|shell32|advapi32|wtsapi32|win32api|win32gui|win32process|winreg"
CALL = re.compile(rf"\b(?:{DLLS})\.([A-Za-z_]\w*)")
FROM_IMPORT = re.compile(rf"^\s*from\s+(?:{DLLS})\s+import\s+(.+)$", re.MULTILINE)
NOT_CALLS = {"HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE", "argtypes", "restype", "errcheck"}


def windows_calls(text: str) -> set[str]:
    names = set(CALL.findall(text))
    for group in FROM_IMPORT.findall(text):
        names.update(part.strip().split(" as ")[0] for part in group.strip("()").split(","))
    return {
        name
        for name in names
        if name
        and name not in NOT_CALLS
        and not name.isupper()
        and not name.startswith(("REG_", "KEY_"))
    }


class GuardIsOnTest(unittest.TestCase):
    def test_on_in_this_test_process(self):
        self.assertTrue(guard.installed())
        self.assertEqual("1", os.environ.get(guard.CHILD_ENV))

    def test_the_calls_that_change_the_pc_are_stand_ins(self):
        mark = "__real_pc_guard__"
        targets = []
        if hasattr(ctypes, "windll"):
            targets.extend(
                [
                    (ctypes.windll.user32, "SendInput"),
                    (ctypes.windll.user32, "SetCursorPos"),
                    (ctypes.windll.user32, "BlockInput"),
                    (ctypes.windll.user32, "MessageBoxW"),
                    (ctypes.windll.user32, "PostMessageW"),
                    (ctypes.windll.user32, "SetWindowPos"),
                    (ctypes.windll.shell32, "ShellExecuteW"),
                ]
            )
        for mod_name, attrs in (
            ("win32api", ("SetCursorPos", "keybd_event")),
            ("win32gui", ("PostMessage", "SetForegroundWindow")),
            ("winreg", ("SetValueEx", "CreateKeyEx")),
        ):
            try:
                mod = __import__(mod_name)
            except ImportError:
                continue
            for attr in attrs:
                targets.append((mod, attr))

        for owner, name in targets:
            with self.subTest(name=name):
                self.assertTrue(
                    getattr(owner.__dict__.get(name, getattr(owner, name)), mark, False)
                )
        self.assertTrue(getattr(subprocess.Popen.__init__, mark, False))
        self.assertTrue(getattr(io.open, mark, False))

    def test_a_program_a_test_starts_is_guarded_too(self):
        code = "import yes_nk.compat.real_pc_guard as g; print(g.unit_test_process())"
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
        )
        self.assertEqual("True", result.stdout.strip(), result.stderr)


class NeverInTheToolTest(unittest.TestCase):
    def _process(self, main, env_on=False):
        env = {k: v for k, v in os.environ.items() if k != guard.CHILD_ENV}
        if env_on:
            env[guard.CHILD_ENV] = "1"
        with (
            mock.patch.dict(sys.modules, {"__main__": main}),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.dict(sys.modules, {"_pytest": None}),
        ):
            sys.modules.pop("_pytest")
            return guard.unit_test_process()

    def test_the_tool_main_py_is_not_a_test(self):
        for name in ("main.py", "main_debug.py"):
            with self.subTest(name=name):
                main = SimpleNamespace(__spec__=None, __file__=str(ROOT / name))
                self.assertFalse(self._process(main))

    def test_python_c_without_a_test_parent_is_not_a_test(self):
        self.assertFalse(self._process(SimpleNamespace(__spec__=None)))

    def test_unittest_and_a_test_file_are(self):
        self.assertTrue(
            self._process(SimpleNamespace(__spec__=SimpleNamespace(name="unittest.__main__")))
        )
        test_file = SimpleNamespace(__spec__=None, __file__=str(ROOT / "tests" / "test_x.py"))
        self.assertTrue(self._process(test_file))
        self.assertTrue(self._process(SimpleNamespace(__spec__=None), env_on=True))

    def test_refuse_does_nothing_when_not_installed(self):
        with mock.patch.object(guard, "_installed", False):
            self.assertFalse(guard.refuse("x"))


class StopsEachKindTest(unittest.TestCase):
    """Every call here goes to stand-ins or guarded stubs, never the real PC."""

    def setUp(self):
        self.start = len(guard.blocked_calls())
        self.addCleanup(guard.forget_since, self.start)

    def tried(self):
        return guard.blocked_calls()[self.start :]

    def _fake_owner(self):
        calls = []
        owner = SimpleNamespace()
        for name in (
            "SendInput",
            "SetCursorPos",
            "BlockInput",
            "MessageBoxW",
            "SetValueEx",
            "PostMessageW",
            "TerminateProcess",
            "GetWindowRect",
        ):
            setattr(owner, name, lambda *a, _n=name: calls.append(_n) or 7)
        guard._guard_names(owner, "fake", guard.GUARDED_CALLS)
        return owner, calls

    def test_keys_mouse_block_input_and_messagebox_never_go_through(self):
        owner, calls = self._fake_owner()
        self.assertEqual(0, owner.SendInput(1, None, 0))
        self.assertEqual(0, owner.SetCursorPos(100, 100))
        self.assertEqual(0, owner.BlockInput(True))
        self.assertEqual(0, owner.MessageBoxW(0, "hi", "test", 0))
        self.assertEqual([], calls)
        self.assertEqual(4, len(self.tried()))
        self.assertIn("fake.SendInput", self.tried()[0])
        self.assertIn("fake.SetCursorPos", self.tried()[1])
        self.assertIn("fake.BlockInput", self.tried()[2])
        self.assertIn("fake.MessageBoxW", self.tried()[3])

    def test_registry_writes_raise_and_write_nothing(self):
        owner, calls = self._fake_owner()
        with self.assertRaises(PermissionError):
            owner.SetValueEx(1, "AutoHDREnable", 0, 1, "AutoHDREnable=2097;")
        self.assertEqual([], calls)

    def test_another_programs_window_is_left_alone_and_ours_is_not(self):
        owner, calls = self._fake_owner()
        with mock.patch.object(guard, "_foreign_window", return_value=True):
            self.assertEqual(0, owner.PostMessageW(0x1234, 0x0112, 0xF060, 0))
        self.assertEqual([], calls)
        with mock.patch.object(guard, "_foreign_window", return_value=False):
            self.assertEqual(7, owner.PostMessageW(0x1234, 0x0112, 0xF060, 0))
        self.assertEqual(["PostMessageW"], calls)
        self.assertEqual(1, len(self.tried()))

    def test_reading_is_not_touched(self):
        owner, calls = self._fake_owner()
        self.assertEqual(7, owner.GetWindowRect(1))
        self.assertEqual([], self.tried())

    def test_ctypes_settings_reach_the_real_function(self):
        real = SimpleNamespace()
        wrapped = guard._Guarded(real, "user32", "SendMessageW")
        wrapped.argtypes = [ctypes.c_void_p]
        wrapped.restype = ctypes.c_ssize_t
        self.assertEqual([ctypes.c_void_p], real.argtypes)
        self.assertIs(ctypes.c_ssize_t, wrapped.restype)

    def test_commands_that_change_the_pc(self):
        windows = r"C:\Windows\System32"
        for command, word in (
            ([rf"{windows}\shutdown.exe", "/s", "/t", "60"], "shutdown"),
            (["schtasks", "/Create", "/TN", "YES-NK"], "schtasks"),
            (["powercfg", "/SETACVALUEINDEX"], "powercfg"),
            (["reg", "add", r"HKCU\Software\ProximaBeta\NIKKE"], "reg"),
            ("reg.exe import backup.reg", "reg.exe"),
            (["sc.exe", "config", "TermService"], "sc.exe"),
            ([r"D:\Tools\yes-nk\clone-desktop\CloneDesktop.exe"], "clonedesktop"),
            ([r"D:\Games\NIKKE\nikke.exe"], "nikke.exe"),
            ([r"D:\Program Files\WeGame\wegame.exe"], "wegame.exe"),
            (["taskkill", "/IM", "nikke.exe"], "taskkill"),
            (["mstsc", "/v:127.0.0.2"], "mstsc"),
            (
                ["powershell", "-Command", "Set-ItemProperty -Path HKCU:\\x -Name a -Value 1"],
                "set-itemproperty",
            ),
            (["explorer.exe", r"C:\x"], "explorer.exe"),
        ):
            with self.subTest(command=command):
                self.assertEqual(word, guard.dangerous_command(command))
        for command in (
            ["git", "status"],
            [sys.executable, "-c", "print(1)"],
            ["pwsh", "-File", "x.ps1"],
        ):
            with self.subTest(command=command):
                self.assertIsNone(guard.dangerous_command(command))

    def test_dangerous_subprocesses_are_blocked(self):
        for cmd in (
            ["shutdown.exe", "/?"],
            ["taskkill", "/IM", "nikke.exe"],
            [r"C:\Games\nikke.exe"],
            [r"C:\WeGame\wegame.exe"],
        ):
            with self.subTest(cmd=cmd), self.assertRaises(PermissionError):
                subprocess.run(cmd, capture_output=True, timeout=10)
        self.assertEqual(4, len(self.tried()))

    def test_localappdata_yes_nk_writes_are_blocked(self):
        with tempfile.TemporaryDirectory() as folder:
            fake_local = Path(folder).resolve()
            yes_nk_dir = fake_local / "yes-nk"
            yes_nk_dir.mkdir()
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(fake_local)}):
                roots = guard.protected_roots()
            self.assertIn(yes_nk_dir, roots)
            target = yes_nk_dir / "clone-desktop" / "language.txt"
            with mock.patch.object(guard, "_protected_roots", roots):
                with self.assertRaises(PermissionError):
                    target.parent.mkdir(parents=True, exist_ok=True)
                with guard.allowed():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("zh_CN", encoding="utf-8")
                with self.assertRaises(PermissionError):
                    target.write_text("en_US", encoding="utf-8")
                with self.assertRaises(PermissionError):
                    target.unlink()
                with self.assertRaises(PermissionError):
                    os.replace(yes_nk_dir / "x", target)
                self.assertEqual("zh_CN", target.read_text(encoding="utf-8"))
            self.assertEqual(4, len(self.tried()))

    def test_player_folders_and_files_are_not_created(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            kept = root / "kept"
            kept.mkdir()
            (kept / "a.txt").write_text("a", encoding="utf-8")
            lock = root / "yes-nk.exe.updating"
            with mock.patch.object(guard, "_protected_roots", [root]):
                attempts = {
                    "Path.mkdir": lambda: (root / "clone-desktop").mkdir(parents=True),
                    "os.makedirs": lambda: os.makedirs(root / "a" / "b", exist_ok=True),
                    "os.mkdir": lambda: os.mkdir(root / "c"),
                    "os.open O_CREAT": lambda: os.close(
                        os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    ),
                    "Path.touch": lambda: (root / "t.txt").touch(),
                    "shutil.rmtree": lambda: shutil.rmtree(kept),
                    "shutil.copytree": lambda: shutil.copytree(kept, root / "copy"),
                    "shutil.move": lambda: shutil.move(str(kept), str(root / "moved")),
                    "os.truncate": lambda: os.truncate(kept / "a.txt", 0),
                }
                for what, attempt in attempts.items():
                    with self.subTest(what), self.assertRaises(PermissionError):
                        attempt()
                os.close(os.open(kept / "a.txt", os.O_RDONLY))
                self.assertEqual("a", (kept / "a.txt").read_text(encoding="utf-8"))
            self.assertEqual(["a.txt"], sorted(p.name for p in root.rglob("*") if p.is_file()))
            self.assertEqual(["kept"], sorted(p.name for p in root.iterdir()))
            self.assertGreaterEqual(len(self.tried()), len(attempts), self.tried())

    def test_every_call_that_changes_a_file_is_guarded(self):
        for owner, name, _picks, _when in guard.FILE_CHANGES:
            real = getattr(owner, name, None)
            if real is None:
                continue
            with self.subTest(f"{owner.__name__}.{name}"):
                self.assertTrue(getattr(real, guard._MARK, False))
        listed = {(owner.__name__, name) for owner, name, *_ in guard.FILE_CHANGES}
        for name in (
            "replace rename renames remove unlink rmdir removedirs mkdir makedirs open "
            "truncate chmod lchmod chown lchown chflags lchflags utime link symlink "
            "mkfifo mknod"
        ).split():
            self.assertIn(("os", name), listed)
        for name in ("rmtree", "move", "copytree"):
            self.assertIn(("shutil", name), listed)

    def test_the_protected_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": folder}):
                roots = guard.protected_roots()
        names = {path.name for path in roots}
        self.assertTrue({"yes-nk", "NIKKE", "WeGame"} <= names)

    def test_a_test_that_tried_fails_even_when_the_code_swallowed_it(self):
        class Inner(unittest.TestCase):
            def test_swallowed(self):
                try:
                    with self.assertRaises(PermissionError):
                        subprocess.run(["taskkill", "/IM", "x.exe"])
                except Exception:
                    pass

            def test_clean(self):
                pass

        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Inner).run(result)
        self.assertEqual(1, len(result.failures))
        self.assertIn("test_swallowed", result.failures[0][0].id())
        self.assertIn("taskkill", result.failures[0][1])


class SourceScanTest(unittest.TestCase):
    def test_the_scan_sees_each_way_of_calling(self):
        text = (
            "ctypes.windll.user32.SendInput(1)\n"
            "keybd = ctypes.windll.user32.keybd_event\n"
            "win32gui.PostMessage(h, 1, 2, 3)\n"
            "from win32api import GetCursorPos, SetCursorPos\n"
            "winreg.SetValueEx(key, 'a', 0, winreg.REG_DWORD, 1)\n"
            "user32 = ctypes.WinDLL('user32'); user32.SetWindowPos.argtypes = []\n"
        )
        self.assertEqual(
            {
                "SendInput",
                "keybd_event",
                "PostMessage",
                "GetCursorPos",
                "SetCursorPos",
                "SetValueEx",
                "SetWindowPos",
            },
            windows_calls(text),
        )

    def test_only_this_file_lets_calls_through(self):
        allowed = re.compile(
            r"real_pc_guard\.(allowed|forget_since|_installed|_protected_roots)|CHILD_ENV"
        )
        for path in sorted((ROOT / "tests").glob("*.py")):
            if path.name == "test_real_pc_guard.py":
                continue
            with self.subTest(path=path.name):
                self.assertIsNone(allowed.search(path.read_text(encoding="utf-8")))

    def test_live_test_tools_back_up_and_restore(self):
        changes_settings = re.compile(
            r"Gamfs|Screenmanager|PCFullScreenMode|SetValueEx|Set-ItemProperty"
            r"|ui_config\.json|ok\.cli run_task"
        )
        uses_guard = re.compile(r"live_test_guard")
        skip = {"live_test_guard.py", "setup.ps1"}
        for path in sorted((ROOT / "tools").rglob("*")):
            if (
                not path.is_file()
                or path.suffix not in (".py", ".ps1", ".bat")
                or path.name in skip
                or "linux_tests" in path.parts
            ):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if changes_settings.search(text):
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertRegex(text, uses_guard)


if __name__ == "__main__":
    unittest.main()
