"""Regression: post-download user notifications in down_and_up must go through
safe_send_message, not raw pyrogram app.send_message.

Incident 2026-12-15 15:26:05Z (DE): the send path already knew about an active
Telegram FloodWait (progress edits paused, sender returned None with reason
telegram_flood_wait and notified the user).  Immediately afterwards the
subtitle status branch called raw ``app.send_message(user_id, ...)`` for a
plain info line.  Pyrogram raised FloodWait(772), the exception escaped into
the generic ``except Exception`` of the playlist loop and the user received
``ERROR_SENDING_VIDEO_MSG`` with the raw ``[420 FLOOD_WAIT_X]`` text plus a
44-line traceback in bot.log, although the FloodWait had already been handled.

Rule enforced here: inside the download/upload track of ``down_and_up``
(everything after the PROCESSING message is created and up to the final
playlist summary) there must be no direct ``app.send_message(user_id, ...)``.
``safe_send_message`` swallows FloodWait (writes flood_wait.txt, returns None).
"""
import ast
import io
import os
import tokenize
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(REPO, "DOWN_AND_UP", "down_and_up.py")

# Raw sends BEFORE the processing message is created are rejected earlier by
# the admission gate (flood_wait.txt check in down_and_up) and are out of scope.
ANCHOR = "PROCESSING_MSG"


def _load_source():
    with open(TARGET, "rb") as fh:
        return fh.read().decode("utf-8")


def _line_of(source_lines, node):
    return node.lineno


def _is_raw_user_send(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "send_message"
        and isinstance(func.value, ast.Name)
        and func.value.id == "app"
        and call.args
        and isinstance(call.args[0], ast.Name)
        and call.args[0].id == "user_id"
    )


class PostDownloadSendsAreSafe(unittest.TestCase):
    def test_no_raw_app_send_message_after_processing_msg(self):
        src = _load_source()
        tree = ast.parse(src)
        lines = src.splitlines()

        anchor_line = None
        for i, line in enumerate(lines, 1):
            if ANCHOR in line and "app.send_message" in line:
                anchor_line = i
                break
        self.assertIsNotNone(anchor_line, "processing-message anchor not found")

        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_raw_user_send(node):
                if _line_of(lines, node) > anchor_line:
                    offenders.append(_line_of(lines, node))

        self.assertEqual(
            offenders, [],
            "raw app.send_message(user_id, ...) after the processing message "
            "bypasses safe_send_message and re-raises FloodWait as a user-facing "
            f"video error; offending lines: {offenders}",
        )

    def test_subtitle_status_branch_uses_safe_send(self):
        """The exact incident path: SUBTITLES_NOT_AVAILABLE_LANGUAGE_MSG must
        be sent through safe_send_message."""
        src = _load_source()
        tree = ast.parse(src)
        hits = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and any(
                isinstance(a, ast.Attribute) and a.attr == "SUBTITLES_NOT_AVAILABLE_LANGUAGE_MSG"
                for a in node.args
            )
        ]
        self.assertTrue(hits, "SUBTITLES_NOT_AVAILABLE_LANGUAGE_MSG send not found")
        for call in hits:
            func = call.func
            self.assertFalse(
                isinstance(func, ast.Attribute) and func.attr == "send_message"
                and isinstance(func.value, ast.Name) and func.value.id == "app",
                "SUBTITLES_NOT_AVAILABLE_LANGUAGE_MSG must use safe_send_message",
            )


if __name__ == "__main__":
    unittest.main()
