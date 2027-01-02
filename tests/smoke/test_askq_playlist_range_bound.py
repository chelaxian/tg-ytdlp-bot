"""ask_quality_menu must have `playlist_range` bound before the main try/except.

DE/UK log audit 2027-01-02: when ``app.send_message`` (processing message,
the first statement inside the main ``try``) raises ``USER_IS_BLOCKED``, the
``except`` handler calls ``create_cached_qualities_menu(..., playlist_range, ...)``
with a name that was only assigned *after* the failing call -> ``UnboundLocalError:
cannot access local variable 'playlist_range'`` logged as
"Error creating cached qualities menu" and the real cause masked.

Run:  python3 tests/smoke/test_askq_playlist_range_bound.py <repo_root>
"""
import ast
import os
import sys


class _Logger:
    def __getattr__(self, k):
        return lambda *a, **kw: None

REPO = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else '.')
SRC = os.path.join(REPO, 'DOWN_AND_UP', 'always_ask_menu.py')

tree = ast.parse(open(SRC, encoding='utf-8-sig').read())
fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'ask_quality_menu')


def _assigned_names(stmts):
    names = set()
    for st in stmts:
        for n in ast.walk(st):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                names.add(n.id)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    names.add((a.asname or a.name).split('.')[0])
    return names


# The main try: its handler mentions create_cached_qualities_menu and playlist_range.
main_try = None
for st in fn.body:
    if isinstance(st, ast.Try) and any(
        isinstance(n, ast.Call) and getattr(n.func, 'id', None) == 'create_cached_qualities_menu'
        for h in st.handlers for n in ast.walk(h)
    ):
        main_try = st
assert main_try is not None, 'main try/except of ask_quality_menu not found'

bound_before = _assigned_names(fn.body[: fn.body.index(main_try)])
assert 'playlist_range' in bound_before, (
    "playlist_range is not bound before the main try/except of ask_quality_menu: "
    "an exception raised by the processing-message send (e.g. USER_IS_BLOCKED) "
    "makes the cached-qualities fallback raise UnboundLocalError"
)

# The handler must pass the name as a positional argument; remember its index.
_cachefn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'create_cached_qualities_menu')
_arg_index = [a.arg for a in _cachefn.args.args].index('playlist_range')
for h in main_try.handlers:
    for n in ast.walk(h):
        if isinstance(n, ast.Call) and getattr(n.func, 'id', None) == 'create_cached_qualities_menu':
            assert _arg_index < len(n.args), 'create_cached_qualities_menu must receive playlist_range positionally'
            assert isinstance(n.args[_arg_index], ast.Name) and n.args[_arg_index].id == 'playlist_range', (
                'create_cached_qualities_menu must receive playlist_range positionally'
            )

# Behavioural check: compile the real handler body inside a probe function whose
# try body raises like the processing-message send. Before the fix the probe has
# no pre-bound `playlist_range`, so the handler's fallback call raises
# UnboundLocalError (NameError); after the fix the handler receives the bound value.
import builtins


def _capture_fallback_call(node):
    """Return a minimal handler that only performs the create_cached_qualities_menu call."""
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and getattr(n.func, 'id', None) == 'create_cached_qualities_menu':
            return ast.Expr(value=n)
    raise AssertionError('no fallback call in handler')


def _run(pre_bound):
    calls = []

    def _create_cached(*args, **kwargs):
        calls.append(args)
        return True

    def _raiser():
        raise RuntimeError('USER_IS_BLOCKED')

    body = []
    if pre_bound:
        body.append(ast.Assign(targets=[ast.Name(id='playlist_range', ctx=ast.Store())], value=ast.Constant(None)))
    body.append(ast.Try(
        body=[ast.Expr(value=ast.Call(func=ast.Name(id='_raiser', ctx=ast.Load()), args=[], keywords=[]))],
        handlers=[ast.ExceptHandler(type=ast.Name(id='Exception', ctx=ast.Load()), name='e',
                                    body=[_capture_fallback_call(h) for h in main_try.handlers
                                          if any(isinstance(n, ast.Call) and getattr(n.func, 'id', None) == 'create_cached_qualities_menu'
                                                 for n in ast.walk(h))])],
        orelse=[], finalbody=[]))
    probe = ast.FunctionDef(name='_probe', args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
                            body=body, decorator_list=[])
    mod = ast.Module(body=[probe], type_ignores=[])
    ast.fix_missing_locations(mod)
    ns = dict(Exception=builtins.Exception, _raiser=_raiser, create_cached_qualities_menu=_create_cached,
              # names used positionally by the real fallback call (except playlist_range itself)
              app=None, message=None, url='u', tags=[], proc_msg=None, user_id=1, original_text='', is_playlist=False,
              original_message_id=None)
    exec(compile(mod, '<probe>', 'exec'), ns)
    err = None
    try:
        ns['_probe']()
    except NameError as exc:
        err = str(exc)
    return err, calls


err_without, _ = _run(pre_bound=False)
assert err_without and 'playlist_range' in err_without, f'probe did not reproduce UnboundLocalError: {err_without!r}'
err_with, calls_with = _run(pre_bound=True)
assert err_with is None, f'fallback still fails with pre-bound name: {err_with!r}'
assert calls_with and calls_with[0][_arg_index] is None, f'fallback received wrong playlist_range: {calls_with[0][_arg_index]!r}'
print('OK: playlist_range bound before main try; fallback reachable on send failure')
