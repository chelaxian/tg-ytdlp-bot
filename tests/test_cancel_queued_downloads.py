"""Exercise the real queue, heavy decorator and bot callback without Telegram."""
import ast
import importlib.util
import re
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase, mock


ROOT = Path(__file__).resolve().parent.parent
OWNER = (42, 42)
FOREIGN = (43, 43)
from CONFIG.LANGUAGES.queue_messages import _TRANSLATIONS, queue_messages

MESSAGES = queue_messages("en")


def load_module():
    stubs = {
        "HELPERS.app_instance": {"get_app": lambda: None},
        "HELPERS.logger": {"logger": mock.Mock()},
        "HELPERS.safe_messeger": {
            name: mock.Mock() for name in ("safe_callback_answer", "safe_edit_message_text",
                                           "safe_edit_reply_markup", "safe_send_message")
        },
        "CONFIG.messages": {"Messages": object, "safe_get_messages": lambda _id: SimpleNamespace(language_code="en")},
        "CONFIG.config": {"Config": SimpleNamespace(ADMIN=[])},
        "DATABASE.firebase_init": {
            "is_user_blocked": mock.Mock(return_value=False),
            "is_user_ignored": mock.Mock(return_value=False),
        },
    }
    modules = {}
    for name, attrs in stubs.items():
        modules[name] = ModuleType(name)
        vars(modules[name]).update(attrs)
    name = "queue_decorators_under_test"
    spec = importlib.util.spec_from_file_location(name, ROOT / "HELPERS" / "decorators.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {**modules, name: module}):
        spec.loader.exec_module(module)
    return module


def message(chat_id=42):
    return SimpleNamespace(id=1, chat=SimpleNamespace(id=chat_id), from_user=SimpleNamespace(id=42),
                           text="https://example.invalid/video")


def callback(ticket, sender=42, chat_id=42):
    return SimpleNamespace(data=f"qcancel|{ticket}", message=message(chat_id),
                           from_user=SimpleNamespace(id=sender))


class QueueCancelTests(TestCase):
    def setUp(self):
        self.mod = load_module()
        self.executor = self.mod._PriorityExecutor(1, 1, "queue-test")
        self.addCleanup(self.shutdown)
        self.release = threading.Event()
        self.entered = threading.Event()

        def busy():
            self.entered.set()
            self.release.wait(3)

        self.assertIsNone(self.executor.submit(busy, owner=OWNER))
        self.assertTrue(self.entered.wait(2))

    def shutdown(self):
        self.release.set()

    def test_only_owner_can_cancel_and_release_slot_once(self):
        victim, on_cancel = mock.Mock(), mock.Mock()
        ticket = self.executor.submit(victim, owner=OWNER, on_cancel=on_cancel)
        self.assertRegex(f"qcancel|{ticket}", self.mod.QUEUE_CANCEL_PATTERN)
        self.assertFalse(self.executor.cancel(ticket, FOREIGN))
        self.assertEqual(self.executor.queue_depth(), 1)
        self.assertTrue(self.executor.cancel(ticket, OWNER))
        self.assertFalse(self.executor.cancel(ticket, OWNER))
        self.assertEqual(self.executor.queue_depth(), 0)
        on_cancel.assert_called_once_with()
        sentinel = threading.Event()
        self.executor.submit(sentinel.set)
        self.release.set()
        self.assertTrue(sentinel.wait(2))
        victim.assert_not_called()

    def test_started_task_cannot_be_cancelled(self):
        started, finish = threading.Event(), threading.Event()
        self.addCleanup(finish.set)
        released = mock.Mock()

        def next_task():
            started.set()
            finish.wait(3)

        ticket = self.executor.submit(next_task, owner=OWNER, on_cancel=released)
        self.release.set()
        self.assertTrue(started.wait(2))
        self.assertFalse(self.executor.cancel(ticket, OWNER))
        self.assertFalse(self.executor.attach_notice(ticket, (42, 1)))
        released.assert_not_called()

    def test_prestart_cancel_keeps_priority_and_other_tasks(self):
        order = []
        finished = threading.Event()
        bulk = (self.mod.PRIORITY_BULK, 1000)
        single = (self.mod.PRIORITY_SINGLE, 10)
        self.executor.submit(order.append, "bulk", priority=bulk)
        ticket = self.executor.submit(order.append, "cancelled", owner=OWNER, priority=single)
        self.executor.submit(order.append, "single", priority=single)
        self.executor.submit(finished.set, priority=bulk)
        self.assertTrue(self.executor.cancel(ticket, OWNER))
        self.release.set()
        self.assertTrue(finished.wait(2))
        self.assertEqual(order, ["single", "bulk"])

    def test_callback_in_dm_updates_notice_after_success(self):
        self.mod._BG_EXECUTOR = self.executor
        ticket = self.executor.submit(mock.Mock(), owner=OWNER)
        query = callback(ticket)
        self.mod.queue_cancel_callback(None, query)
        self.mod.safe_callback_answer.assert_called_once_with(query, MESSAGES.cancelled)
        self.mod.safe_edit_message_text.assert_called_once_with(42, 1, MESSAGES.cancelled, reply_markup=None)
        self.assertEqual(self.executor.queue_depth(), 0)

    def test_stale_and_group_clicks_do_not_remove_tasks_or_markup(self):
        self.mod._BG_EXECUTOR = self.executor
        ticket = self.executor.submit(mock.Mock(), owner=OWNER)
        self.mod.queue_cancel_callback(None, callback(ticket, chat_id=-10042))
        self.mod.safe_callback_answer.assert_not_called()
        foreign = callback(ticket, sender=43, chat_id=43)
        self.mod.queue_cancel_callback(None, foreign)
        self.mod.safe_callback_answer.assert_called_once_with(foreign, MESSAGES.unavailable)
        self.mod.safe_edit_message_text.assert_not_called()
        self.assertEqual(self.executor.queue_depth(), 1)

    def test_background_handler_cancel_restores_both_capacity_limits(self):
        self.mod._BG_EXECUTOR = self.executor
        self.mod._BG_INFLIGHT_SEM = threading.BoundedSemaphore(1)
        self.mod._BG_BULK_SEM = threading.BoundedSemaphore(1)
        ui = self.mod._queue_ui = mock.Mock()
        handler = mock.Mock()
        wrapped = self.mod.background_handler(handler, label="media", cancel_if=lambda _update: True)
        msg = message()
        msg.text += " https://example.invalid/second"
        wrapped(None, msg)
        self.assertEqual(self.mod.background_queue_depth(), 1)
        self.assertFalse(self.mod._BG_BULK_SEM.acquire(blocking=False))
        self.assertFalse(self.mod._BG_INFLIGHT_SEM.acquire(blocking=False))
        (_, _, ticket, owner, original), _ = ui.call_args
        self.assertEqual(owner, OWNER)
        self.assertIs(original, msg)
        query = callback(ticket)
        self.mod.queue_cancel_callback(None, query)
        self.assertEqual(self.mod.background_queue_depth(), 0)
        for slot in (self.mod._BG_BULK_SEM, self.mod._BG_INFLIGHT_SEM):
            self.assertTrue(slot.acquire(blocking=False))
            self.assertFalse(slot.acquire(blocking=False))
        handler.assert_not_called()

    def test_notice_send_that_finishes_after_start_edits_text_and_button(self):
        should_run = threading.Event()
        ticket = self.executor.submit(should_run.set, owner=OWNER)
        fake_types = ModuleType("pyrogram.types")
        fake_types.InlineKeyboardButton = lambda text, **kw: (text, kw)
        fake_types.InlineKeyboardMarkup = lambda rows: rows

        def send(*_args, **_kwargs):
            self.release.set()
            self.assertTrue(should_run.wait(2))
            return SimpleNamespace(id=7)

        self.mod.safe_send_message.side_effect = send
        with mock.patch.dict(sys.modules, {"pyrogram.types": fake_types}):
            self.mod._send_queue_notice(self.executor, ticket, OWNER, message())
        markup = self.mod.safe_send_message.call_args.kwargs["reply_markup"]
        self.assertEqual(markup[0][0][1]["callback_data"], f"qcancel|{ticket}")
        self.mod.safe_edit_message_text.assert_called_once_with(42, 7, MESSAGES.started, reply_markup=None)
        self.mod.safe_edit_reply_markup.assert_not_called()

    def test_notice_attached_before_start_is_edited_off_worker(self):
        started = threading.Event()
        ticket = self.executor.submit(started.set, owner=OWNER)
        self.assertTrue(self.executor.attach_notice(ticket, (42, 7, MESSAGES.started)))
        ui = self.mod._queue_ui = mock.Mock()
        self.release.set()
        self.assertTrue(started.wait(2))
        ui.assert_called_once_with(self.mod._finish_queue_notice, 42, 7, MESSAGES.started)
        self.mod.safe_edit_message_text.assert_not_called()

    def test_cancel_before_send_returns_never_shows_started(self):
        self.mod._BG_EXECUTOR = self.executor
        download = mock.Mock()
        ticket = self.executor.submit(download, owner=OWNER)
        fake_types = ModuleType("pyrogram.types")
        fake_types.InlineKeyboardButton = mock.Mock()
        fake_types.InlineKeyboardMarkup = mock.Mock()

        def send(*_args, **_kwargs):
            self.mod.queue_cancel_callback(None, callback(ticket))
            self.release.set()
            return SimpleNamespace(id=1)

        self.mod.safe_send_message.side_effect = send
        with mock.patch.dict(sys.modules, {"pyrogram.types": fake_types}):
            self.mod._send_queue_notice(self.executor, ticket, OWNER, message())
        self.mod.safe_edit_message_text.assert_called_once_with(42, 1, MESSAGES.cancelled, reply_markup=None)
        self.assertEqual(self.executor.queue_depth(), 0)
        download.assert_not_called()

    def test_button_is_removed_if_edit_text_cannot_complete(self):
        self.mod.safe_edit_message_text.return_value = False
        self.mod._finish_queue_notice(42, 7, MESSAGES.started)
        self.mod.safe_edit_reply_markup.assert_called_once_with(42, 7, reply_markup=None)

    def test_ignored_user_receives_no_queue_notice(self):
        fake_types = ModuleType("pyrogram.types")
        fake_types.InlineKeyboardButton = mock.Mock()
        fake_types.InlineKeyboardMarkup = mock.Mock()
        self.mod.is_user_ignored.return_value = True
        ticket = self.executor.submit(mock.Mock(), owner=OWNER)
        with mock.patch.dict(sys.modules, {"pyrogram.types": fake_types}):
            self.mod._send_queue_notice(self.executor, ticket, OWNER, message())
        self.mod.safe_send_message.assert_not_called()

    def test_registered_cancel_callback_matches_only_its_own_prefix(self):
        magic = (ROOT / "magic.py").read_text()
        self.assertIn("app.on_callback_query(filters.regex(QUEUE_CANCEL_PATTERN))(queue_cancel_callback)", magic)
        self.assertTrue(re.fullmatch(self.mod.QUEUE_CANCEL_PATTERN, "qcancel|" + "f" * 32))
        self.assertFalse(re.fullmatch(self.mod.QUEUE_CANCEL_PATTERN, "qcancel|" + "f" * 31))
        self.assertFalse(re.fullmatch(self.mod.QUEUE_CANCEL_PATTERN, "askq|" + "f" * 32))

    def test_all_25_bot_locales_have_five_translated_strings(self):
        router = ast.parse((ROOT / "CONFIG/LANGUAGES/language_router.py").read_text())
        available = next(
            ast.literal_eval(node.value) for node in ast.walk(router)
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Attribute) and t.attr == "available_languages" for t in node.targets)
        )
        self.assertEqual(set(available), set(_TRANSLATIONS))
        self.assertEqual(len(_TRANSLATIONS), 25)
        for lang in available:
            strings = queue_messages(lang)
            self.assertEqual(len(strings), 5)
            self.assertTrue(all(strings))
            self.assertLess(len(strings.started), 200)
            if lang != "en":
                self.assertTrue(all(s != en for s, en in zip(strings, MESSAGES)))
            self.assertLess(len(strings.cancelled), 200)
            self.assertLess(len(strings.unavailable), 200)
