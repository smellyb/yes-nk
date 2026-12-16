"""No name in yes_nk is used without being defined or imported.

Pure stdlib ``symtable`` check across all Python files under ``yes_nk/``:
a name a function reads as a global must be defined at the module's top level
or be a builtin, catching ``NameError`` bugs from missing local imports or typos.
"""

import builtins
import symtable
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "yes_nk"
BUILTINS = set(dir(builtins)) | {
    "__file__",
    "__name__",
    "__doc__",
    "__spec__",
    "__path__",
    "__builtins__",
    "__loader__",
    "__package__",
    "__annotations__",
}


def _module_names(table: symtable.SymbolTable) -> set[str]:
    return {
        symbol.get_name()
        for symbol in table.get_symbols()
        if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()
    }


def _global_reads(table: symtable.SymbolTable):
    for child in table.get_children():
        for symbol in child.get_symbols():
            if symbol.is_referenced() and (symbol.is_global() or symbol.is_declared_global()):
                if not symbol.is_assigned() or symbol.is_global():
                    yield child.get_name(), child.get_lineno(), symbol.get_name()
        yield from _global_reads(child)


def undefined_names(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return []
    table = symtable.symtable(source, str(path), "exec")
    if "import *" in source:
        return []  # a star import can bring any name
    known = _module_names(table) | BUILTINS
    return sorted(
        f"{path.relative_to(SRC.parent).as_posix()}:{line} {scope}() uses {name}"
        for scope, line, name in set(_global_reads(table))
        if name not in known
    )


class UndefinedNamesTest(unittest.TestCase):
    def test_every_name_used_in_yes_nk_is_defined(self):
        found = []
        for path in sorted(SRC.rglob("*.py")):
            if not path.is_file():
                continue
            found += undefined_names(path)
        self.assertEqual([], found)

    def test_the_check_finds_a_name_missing_from_a_local_import(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "yes_nk" / "sample.py"
            path.parent.mkdir()
            path.write_text(
                "def look():\n"
                "    from os.path import join\n"
                "    return join, MISSING\n",
                encoding="utf-8",
            )
            global SRC
            saved, SRC = SRC, path.parent
            try:
                self.assertEqual(["yes_nk/sample.py:1 look() uses MISSING"], undefined_names(path))
            finally:
                SRC = saved


if __name__ == "__main__":
    unittest.main()
