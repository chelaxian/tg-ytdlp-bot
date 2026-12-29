"""Conservative check for function-local imports shadowing module imports.

The check is deliberately about *potential unbound reads*, not all redundant
imports. It understands statement-suite dominance and CPython's scope tables.
It does not prove path reachability or infer when a nested function is called.
"""
from __future__ import annotations

import argparse
import ast
import json
import subprocess
import symtable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "import_shadowing_baseline.json"
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(frozen=True)
class Finding:
    scope: str
    name: str
    imports: tuple[int, ...]
    reads: tuple[int, ...]


def imported_names(node):
    return (alias.asname or (alias.name.split(".")[0]
            if isinstance(node, ast.Import) else alias.name)
            for alias in node.names if alias.name != "*")


def walk_suite(body, prefix=()):
    """Yield nodes and their enclosing statement-list positions, without crossing scopes."""
    for index, stmt in enumerate(body):
        yield from walk_node(stmt, prefix + ((id(body), index),))


def walk_node(node, position):
    yield node, position
    for field, child in ast.iter_fields(node):
        if isinstance(node, SCOPES) and field == "body":
            continue
        if isinstance(node, ast.Lambda) and field == "body":
            continue
        if isinstance(child, list):
            if child and all(isinstance(x, ast.stmt) for x in child):
                yield from walk_suite(child, position)
            else:
                for x in child:
                    if isinstance(x, ast.AST):
                        yield from walk_node(x, position)
        elif isinstance(child, ast.AST):
            yield from walk_node(child, position)


def dominates(binding, read):
    """A prior statement in an enclosing suite necessarily ran before this read.

    Branches, handlers, loops and finally suites are distinct. A conditional
    import never dominates a read outside that same suite.
    """
    depth = len(binding) - 1
    return (depth < len(read) and binding[:depth] == read[:depth]
            and binding[depth][0] == read[depth][0]
            and binding[depth][1] < read[depth][1])


def symbol(table, name):
    try:
        return table.lookup(name)
    except KeyError:
        return None


def child_table(table, node):
    name = "lambda" if isinstance(node, ast.Lambda) else node.name
    return next((c for c in table.get_children()
                 if c.get_name() == name and c.get_lineno() == node.lineno), None)


def find_shadowing(source, filename="<string>"):
    root = ast.parse(source, filename)
    tables = symtable.symtable(source, filename, "exec")
    module_names = {name for n, _ in walk_suite(root.body)
                    if isinstance(n, (ast.Import, ast.ImportFrom))
                    for name in imported_names(n)}

    def scan(body, table, scope):
        nodes = list(walk_suite(body))
        if table.get_type() == "function":
            bindings = {}
            for node, pos in nodes:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    for name in imported_names(node):
                        sym = symbol(table, name)
                        if (name in module_names and sym and sym.is_local()
                                and not sym.is_parameter() and not sym.is_declared_global()):
                            bindings.setdefault(name, []).append((node.lineno, pos))
            reads = {name: [] for name in bindings}
            for node, pos in nodes:
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    if node.id in reads:
                        reads[node.id].append((node.lineno, pos))
                elif isinstance(node, (*SCOPES, ast.Lambda)):
                    # A closure that captures the local name before it is bound
                    # can be invoked before the import; treat that as a risk.
                    child = child_table(table, node)
                    if child is not None:
                        for name in reads:
                            sym = symbol(child, name)
                            if sym and sym.is_free():
                                reads[name].append((node.lineno, pos))
            for name, items in bindings.items():
                risky = tuple(sorted({line for line, pos in reads[name]
                                     if not any(dominates(bpos, pos) for _, bpos in items)}))
                if risky:
                    yield Finding(scope, name, tuple(sorted({line for line, _ in items})), risky)

        for node, _ in nodes:
            if isinstance(node, SCOPES):
                child = child_table(table, node)
                if child is not None:
                    path = f"{scope}.{node.name}" if scope else node.name
                    yield from scan(node.body, child, path)

    return sorted(scan(root.body, tables, ""), key=lambda f: (f.scope, f.name, f.imports))


def tracked_python_files():
    raw = subprocess.check_output(["git", "ls-files", "-z", "--", "*.py"], cwd=ROOT)
    for entry in raw.decode("utf-8").split("\0"):
        if entry and not entry.startswith(("tests/", "test/", ".github/")):
            yield entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", action="store_true", help="Print current finding keys as JSON, without checking baseline")
    args = parser.parse_args()
    found = {}
    for rel in tracked_python_files():
        source = (ROOT / rel).read_text(encoding="utf-8-sig")
        for item in find_shadowing(source, rel):
            key = f"{rel}:{item.scope}:{item.name}"
            found[key] = item
    if args.inventory:
        print(json.dumps(sorted(found), indent=2))
        return 0
    baseline = set(json.loads(BASELINE.read_text(encoding="utf-8")))
    new = sorted(found.keys() - baseline)
    stale = sorted(baseline - found.keys())
    for key in new:
        item = found[key]
        print(f"NEW import shadowing risk: {key}; imports {item.imports}; reads {item.reads}")
    for key in stale:
        print(f"Remove resolved baseline entry: {key}")
    print(f"Import shadowing: {len(found)} existing risks, {len(new)} new, {len(stale)} resolved")
    return int(bool(new or stale))


if __name__ == "__main__":
    raise SystemExit(main())
