"""Runtime size guard must not die with NameError inside yt-dlp progress hooks.

Log audit 2026-12-28: PR #619 used ``should_apply_limits_to_admin`` inside the nested
``progress_func`` while the enclosing ``down_and_up`` re-imported the same name locally
(far below). Python therefore treats it as a free variable of ``down_and_up`` that is
unbound until that late import executes, so every progress tick raised
``NameError: cannot access free variable 'should_apply_limits_to_admin'`` and the
download attempt failed (DE 2767 lines / UK in 24h).

The check uses :mod:`symtable` on the real source, i.e. the exact scoping rules of
CPython, so it fails on the regression and passes once the shadowing import is gone.

Run: python -m unittest tests.test_size_guard_scope -v
"""
import os
import symtable
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SOURCE = os.path.join(ROOT, "DOWN_AND_UP", "down_and_up.py")
NAME = "should_apply_limits_to_admin"


def _child(table, name):
    for child in table.get_children():
        if child.get_name() == name:
            return child
    raise AssertionError(f"function {name!r} not found in {SOURCE}")


class SizeGuardScope(unittest.TestCase):
    def test_progress_hook_name_is_bound_before_down_and_up_runs(self):
        with open(SOURCE, encoding="utf-8") as fh:
            root = symtable.symtable(fh.read(), SOURCE, "exec")

        down_and_up = _child(root, "down_and_up")
        progress_func = _child(down_and_up, "progress_func")
        symbol = progress_func.lookup(NAME)
        self.assertTrue(symbol.is_referenced(),
                        f"{NAME} is expected to be referenced by progress_func")

        # The hook must see the module-level import, not a closure cell of down_and_up.
        self.assertFalse(symbol.is_free(),
                         f"{NAME} is a free variable of progress_func: down_and_up binds it "
                         f"locally (import/assignment) somewhere in its body, so the nested "
                         f"progress hook raises NameError until that binding executes")

    def test_down_and_up_does_not_shadow_module_level_limitter_import(self):
        with open(SOURCE, encoding="utf-8") as fh:
            root = symtable.symtable(fh.read(), SOURCE, "exec")
        module_symbol = root.lookup(NAME)
        self.assertTrue(module_symbol.is_imported(), "module-level import of the limitter helper is expected")
        down_and_up = _child(root, "down_and_up")
        inner = down_and_up.lookup(NAME)
        self.assertFalse(inner.is_assigned() and not inner.is_global(),
                         f"{NAME} must not be re-bound inside down_and_up (shadows the module import)")


if __name__ == "__main__":
    unittest.main()
