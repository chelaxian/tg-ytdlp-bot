"""Offline behavior regressions for the import-scope audit after #626.

Compile selected, original AST statements to avoid loading Telegram, yt-dlp
or any production modules. Stub only the external calls; no network or user
data are needed. The cuts preserve CPython's local/closure binding rules.
"""
import ast
import builtins
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8-sig"), filename=path)


def only(nodes):
    result = list(nodes)
    if len(result) != 1:
        raise AssertionError(f"Expected one AST node, got {len(result)}")
    return result[0]


def function(scope, name):
    return only(n for n in ast.walk(scope) if isinstance(n, ast.FunctionDef) and n.name == name)


def assignment(scope, name):
    return only(n for n in scope.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))


def statement(code):
    return ast.parse(code).body[0]


def compile_cut(name, args, body, env):
    wrapper = ast.parse(f"def {name}({args}):\n    pass").body[0]
    wrapper.body = body
    exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])),
                 "<scope cut>", "exec"), env)
    return env[name]


def compile_functions(functions, env):
    exec(compile(ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[])),
                 "<scope cut>", "exec"), env)


def mocked_import(name, *args, **kwargs):
    if name == "HELPERS.logger":
        return NS(send_to_user=lambda *a, **k: NS(id=2))
    if name == "HELPERS.safe_messeger":
        return NS(safe_send_message=lambda *a, **k: NS(id=2))
    if name == "pyrogram":
        return NS(enums=NS(ParseMode=NS(HTML="html")))
    if name == "URL_PARSERS.youtube":
        return NS(is_youtube_url=lambda u: True)
    return builtins.__import__(name, *args, **kwargs)


SAFE_BUILTINS = {**vars(builtins), "__import__": mocked_import}


class ImportShadowingBehaviorTests(unittest.TestCase):
    def test_format_menu_accepts_empty_and_short_format_lines(self):
        fn = function(tree("DOWN_AND_UP/always_ask_menu.py"), "extract_button_data")
        env = {"re": re}
        compile_functions([fn], env)
        for line, expected in (("", []), ("unknown", []), ("mp4", ["mp4"])):
            with self.subTest(line=line):
                self.assertEqual(env[fn.name](line), expected)
        self.assertIn("360p", env[fn.name]("url360 mp4"))

    def test_cookie_progress_updates_normal_message_and_callback(self):
        fn = function(tree("COMMANDS/cookies_cmd.py"), "download_and_validate_youtube_cookies")
        initial_try = only(n for n in fn.body if isinstance(n, ast.Try)
                           and "COOKIES_DOWNLOADING_YOUTUBE_MSG" in ast.unparse(n))
        body = [assignment(fn, "initial_msg"), initial_try,
                assignment(fn, "_last_update_text"), function(fn, "update_message"),
                statement('update_message("next", user_id)')]
        for message in (NS(chat=NS(id=1)), NS(from_user=NS(id=1))):
            with self.subTest(message_type=vars(message).keys()):
                edits, errors = [], []
                env = {"__builtins__": SAFE_BUILTINS,
                       "safe_get_messages": lambda _: NS(COOKIES_DOWNLOADING_YOUTUBE_MSG="start {attempt}/{total}"),
                       "LoggerMsg": NS(COOKIES_ERROR_UPDATING_MESSAGE_LOG_MSG="{e}",
                                       COOKIES_ERROR_SENDING_INITIAL_MESSAGE_LOG_MSG="{e}"),
                       "logger": NS(error=errors.append),
                       "enums": NS(ParseMode=NS(HTML="html"))}
                app = NS(edit_message_text=lambda *a, **k: edits.append((a, k)))
                compile_cut("cookie", "app,message,user_id,cookie_urls", body, env)(
                    app, message, 1, ["synthetic"])
                self.assertEqual(len(edits), 1, errors)
                self.assertEqual(edits[0], ((1, 2, "next"), {"parse_mode": "html"}))
                self.assertFalse(errors)

    def test_audio_progress_metadata_is_recorded_before_thumbnail_phase(self):
        fn = function(tree("DOWN_AND_UP/down_and_audio.py"), "down_and_audio")
        progress = function(fn, "progress_hook")
        metadata = function(progress, "build_progress_metadata")
        update = only(n for n in ast.walk(progress) if isinstance(n, ast.Try)
                      and any(ast.unparse(x).startswith("update_download_progress(")
                              and "metadata=build_progress_metadata" in ast.unparse(x)
                              and "progress=percent" in ast.unparse(x) for x in n.body))
        # Preserve any delayed urlparse binding from the actual outer function:
        # importing after this call was precisely the old free-variable bug.
        late_imports = [n for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)
                        and n.module == "urllib.parse"
                        and any((a.asname or a.name) == "urlparse" for a in n.names)]
        errors, updates = [], []
        env = {"urlparse": urlparse, "logger": NS(debug=errors.append),
               "update_download_progress": lambda **kw: updates.append(kw)}
        compile_cut("audio", "d,downloaded,total,user_id,percent,url,title",
                    [metadata, update, *late_imports], env)(
                        {"info_dict": {}}, 100, 200, 1, 50,
                        "https://example.invalid/media", "synthetic")
        self.assertFalse(errors)
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["metadata"]["domain"], "example.invalid")
        self.assertEqual(updates[0]["metadata"]["downloaded_bytes"], 100)

    def test_cache_rejects_non_dict_and_error_payloads_on_both_paths(self):
        source = tree("DOWN_AND_UP/always_ask_menu.py")
        funcs = [function(source, "_is_error_info"), function(source, "load_ask_info")]
        good = {"title": "synthetic", "formats": [{"format_id": "1"}]}
        url = "https://example.invalid/video"
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "ask_formats.json"
            for local_dir in (temp, None):
                env = {"json": json, "os": os, "_ASK_INFO_CACHE_FILE": cache.name,
                       "logger": NS(info=lambda *_: None, warning=lambda *_: None),
                       "get_user_download_dir": lambda _: local_dir,
                       "_ask_cache_path": lambda _: str(cache)}
                compile_functions(funcs, env)
                for value, expected in (("corrupt", None), ([1], None), (True, None), (5, None),
                                        ({"error": "failure"}, None), (good, good)):
                    with self.subTest(download_directory=bool(local_dir), value_type=type(value).__name__):
                        cache.write_text(json.dumps({url: value}), encoding="utf-8")
                        self.assertEqual(env["load_ask_info"](1, url), expected)

    def test_menu_subtitle_probe_does_not_bind_late_local_youtube_predicate(self):
        fn = function(tree("DOWN_AND_UP/always_ask_menu.py"), "ask_quality_menu")
        probe = only(n for n in ast.walk(fn) if isinstance(n, ast.If)
                     and ast.unparse(n.test) == "isinstance(info, dict)"
                     and "has_subs_video" in ast.unparse(n))
        watch = only(n for n in ast.walk(fn) if isinstance(n, ast.If)
                     and "ALWAYS_ASK_WATCH_VIDEO_MSG" in ast.unparse(n)
                     and ast.unparse(n.test).startswith("is_youtube_url(url)"))
        for info in ({"formats": []}, "corrupt"):
            with self.subTest(info_type=type(info).__name__):
                hints = []
                env = {"__builtins__": SAFE_BUILTINS, "is_youtube_url": lambda _: True,
                       "dynamic_hints": hints, "safe_get_messages": lambda _: NS(ALWAYS_ASK_WATCH_VIDEO_MSG="watch"),
                       "user_id": 1}
                compile_cut("menu", "info,url,used_emojis",
                            [statement("has_subs_video = False"), probe, watch], env)(
                                info, "https://example.invalid", ["👁"])
                self.assertEqual(hints, ["watch"])

    def test_sender_dimension_helper_can_probe_without_remuxing(self):
        fn = function(tree("DOWN_AND_UP/sender.py"), "send_videos")
        helper = function(fn, "_get_image_dims")
        # Include any local subprocess import under the optional remux branch
        # without running that branch or launching a real process.
        remux_imports = [n for n in ast.walk(fn) if isinstance(n, ast.Import)
                         and any((a.asname or a.name) == "subprocess" for a in n.names)]
        body = [helper, statement('return _get_image_dims("synthetic")'), *remux_imports]
        calls = []
        env = {"subprocess": NS(run=lambda *a, **kw:
                               (calls.append((a, kw)), NS(returncode=0, stdout="1920x1080"))[1])}
        self.assertEqual(compile_cut("sender", "", body, env)(), (1920, 1080))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0][0], "ffprobe")


if __name__ == "__main__":
    unittest.main()
