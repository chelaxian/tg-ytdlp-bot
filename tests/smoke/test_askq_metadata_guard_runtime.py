"""Isolated runtime check of the new guard in askq_callback_logic (DE CT108,
log audit 2026-11-30). The real `try/except` block is cut out of the module
with ast and executed with stubs, so no pyrogram/CONFIG import is needed.

Run:  python3 tests/smoke/test_askq_metadata_guard_runtime.py <repo_root>
"""
import ast
import os
import sys
import types

REPO = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else '.')
SRC = os.path.join(REPO, 'DOWN_AND_UP', 'always_ask_menu.py')

tree = ast.parse(open(SRC, encoding='utf-8-sig').read())
fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'askq_callback_logic')


def _is_info_call(n):
    return isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, 'id', None) == 'get_video_formats'


guard = None
for n in ast.walk(fn):
    if isinstance(n, ast.Try) and len(n.body) == 1 and _is_info_call(n.body[0]) and len(n.handlers) == 1:
        guard = n
assert guard is not None, 'guard try/except not found'
assert guard.handlers[0].type is None or ast.unparse(guard.handlers[0].type) == 'Exception'

# ---- stubs -----------------------------------------------------------------
sent, logged = [], []
GEO_MSG = '<localized: geo restricted>'
GENERIC = '<generic error retrieving info>'
class _Msgs:
    ALWAYS_ASK_GEO_RESTRICTED_MSG = GEO_MSG
    ALWAYS_ASK_ERROR_RETRIEVING_VIDEO_INFO_MSG = 'err'
    ALWAYS_ASK_ERROR_RETRIEVING_VIDEO_INFO_SHORT_MSG = 'short'
    ALWAYS_ASK_TRY_CLEAN_COMMAND_MSG = 'try /clean'
    ALWAYS_ASK_MENU_ERROR_LOG_MSG = 'menu error url={url} error={error}'
    def __getattr__(self, k):
        raise AttributeError(k)

class _Logger:
    def warning(self, m): logged.append(('warn', m))
    def error(self, m): logged.append(('error', m))
    def info(self, m): pass

def _classify(err, url):
    return 'GEO_RESTRICTED' if 'not made this video available in your country' in err else None
def _ask_msg(uid, cat):
    return {'GEO_RESTRICTED': GEO_MSG}.get(cat)
def _safe_send(uid, text, **kw):
    sent.append(('user', text, kw.get('parse_mode'), kw.get('message')))
def _send_to_logger(msg, m): logged.append(('log', m))
def _log_err(msg, m, url=None): logged.append(('exc', m))
def _sanitize(e): return e.replace('token=xyz', 'token=***')

ns = dict(
    user_id=1, url='https://youtu.be/vid', original_message='<orig>',
    enums=types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML='html')),
    safe_get_messages=lambda uid: _Msgs(),
    _classify_ask_error=_classify, _ask_error_message=_ask_msg,
    safe_send_message=_safe_send, send_to_logger=_send_to_logger,
    log_error_to_channel=_log_err, logger=_Logger(),
    __builtins__=__builtins__,
)
# HELPERS.logger import inside the handler -> stub module
hl = types.ModuleType('HELPERS.logger'); hl.sanitize_error_message = _sanitize
hm = types.ModuleType('HELPERS'); hm.__path__ = []
sys.modules['HELPERS'] = hm; sys.modules['HELPERS.logger'] = hl

mod = ast.Module(body=[ast.FunctionDef(
    name='_guard', args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
    body=[ast.copy_location(guard, guard), ast.parse('return info').body[0]], decorator_list=[])], type_ignores=[])
code = compile(ast.fix_missing_locations(mod), SRC, 'exec')

class DownloadError(Exception):
    pass

results = []

# Case 1: geo-blocked -> localized message, classified log, returns before the rest
sent.clear(); logged.clear()
ns['get_video_formats'] = lambda *a, **k: (_ for _ in ()).throw(DownloadError(
    'ERROR: [youtube] abc: The uploader has not made this video available in your country. This video is available in Andorra, ...'))
ns['load_ask_info'] = lambda uid, u: None
exec(code, ns); ns['_guard']()
ok1 = sent == [('user', GEO_MSG, 'html', '<orig>')] and logged == [
    ('warn', 'askq quality callback metadata error for user 1 [GEO_RESTRICTED]: ERROR: [youtube] abc: The uploader has not made this video available in your country. This video is available in Andorra, ...'),
    ('log', '[GEO_RESTRICTED] menu error url=https://youtu.be/vid error=ERROR: [youtube] abc: The uploader has not made this video available in your country. This video is available in Andorra, ...')]
results.append(ok1); print(f"[{'PASS' if ok1 else 'FAIL'}] geo-block: user gets ALWAYS_ASK_GEO_RESTRICTED_MSG, classified log only (no LOG_EXCEPTION)")

# Case 2: unclassified error -> sanitized generic text, LOG_EXCEPTION
sent.clear(); logged.clear()
ns['get_video_formats'] = lambda *a, **k: (_ for _ in ()).throw(DownloadError('ERROR: weird thing token=xyz'))
exec(code, ns); ns['_guard']()
ok2 = (len(sent) == 1 and 'token=***' in sent[0][1] and 'token=xyz' not in sent[0][1]
       and [l[0] for l in logged] == ['error', 'exc'])
results.append(ok2); print(f"[{'PASS' if ok2 else 'FAIL'}] unclassified: sanitized generic text to user, LOG_EXCEPTION via log_error_to_channel")

# Case 3: success path -> info assigned, nothing sent
sent.clear(); logged.clear()
ns['get_video_formats'] = lambda *a, **k: {'id': 'abc', 'formats': []}
exec(code, ns); _info = ns['_guard']()
ok3 = _info == {'id': 'abc', 'formats': []} and not sent and not logged
results.append(ok3); print(f"[{'PASS' if ok3 else 'FAIL'}] success: info assigned, no user/log output")

print(f"{'ALL PASS' if all(results) else 'FAILURES'}: {sum(results)}/{len(results)}")
sys.exit(0 if all(results) else 1)
