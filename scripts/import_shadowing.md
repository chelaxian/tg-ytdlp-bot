# Import scope regression checks

Python makes imports inside a function local to that entire function. A read
before such a binding, or outside a conditional binding, can raise
UnboundLocalError or (from a nested callback) NameError. PR #623 and #624
fixed this class of regression.

Run offline, without importing the bot or installing any packages:

    python -m unittest discover -s tests -p test_size_guard_scope.py -v
    python -m unittest discover -s tests -p test_shadowing_imports.py -v
    python -m unittest discover -s tests -p test_import_shadowing_checker.py -v
    python scripts/check_import_shadowing.py

The checker looks for potentially unbound reads of names imported at module
level and re-imported locally in tracked, non-test Python files. It is a
conservative scope and statement-order check, not a full control-flow proof;
some findings can be safe after manual review. It handles nested callback
captures, aliases, conditional branches and independent function scopes.

import_shadowing_baseline.json records pre-existing candidates on main when
the check was introduced, not confirmed runtime exceptions. CI fails for
new finding keys and for stale entries; when a candidate is fixed, remove
its corresponding baseline key. Do not regenerate the baseline to suppress
a regression. To inspect the current inventory: python scripts/check_import_shadowing.py --inventory.
