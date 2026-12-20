"""Offline contract checks for the queued-download localizations."""
import ast
from pathlib import Path
from string import Formatter
from unittest import TestCase

from CONFIG.LANGUAGES.queue_messages import QueueMessages, _TRANSLATIONS


ROOT = Path(__file__).resolve().parents[1]
FORMATTER = Formatter()


def supported_languages():
    path = ROOT / "CONFIG/LANGUAGES/language_router.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Attribute) and target.attr == "available_languages"
            for target in node.targets
        ):
            return set(ast.literal_eval(node.value))
    raise AssertionError("Language router has no available_languages mapping")


def format_fields(template):
    fields = set()
    for _, field, spec, _ in FORMATTER.parse(template):
        if field is not None:
            fields.add(field)
        if spec:
            fields.update(format_fields(spec))
    return fields


def translation_errors(language, key, source, translated):
    label = f"{language}.{key}"
    if not isinstance(translated, str) or not translated.strip():
        return [f"{label}: missing or blank translation"]
    try:
        expected = format_fields(source)
    except ValueError as exc:
        return [f"en.{key}: invalid format string ({exc})"]
    try:
        actual = format_fields(translated)
    except ValueError as exc:
        return [f"{label}: invalid format string ({exc})"]
    if expected != actual:
        return [
            f"{label}: placeholders differ "
            f"(missing: {sorted(expected - actual)}, extra: {sorted(actual - expected)})"
        ]
    return []


class QueueLocalizationsTests(TestCase):
    def test_all_router_languages_have_queue_translations(self):
        expected, actual = supported_languages(), set(_TRANSLATIONS)
        self.assertEqual(
            expected, actual,
            f"Missing queue locales: {sorted(expected - actual)}; "
            f"unexpected queue locales: {sorted(actual - expected)}",
        )

    def test_each_queue_message_preserves_english_placeholders(self):
        english = _TRANSLATIONS["en"]
        for language, messages in _TRANSLATIONS.items():
            for key in QueueMessages._fields:
                with self.subTest(language=language, key=key):
                    self.assertEqual(
                        translation_errors(
                            language, key, getattr(english, key), getattr(messages, key, None)
                        ),
                        [],
                    )

    def test_placeholder_check_reports_missing_extra_and_malformed_values(self):
        for translated, expected in (
            ("  ", "missing or blank translation"),
            ("Position", "missing: ['position']"),
            ("Position {index}", "extra: ['index']"),
            ("Position {position", "invalid format string"),
        ):
            with self.subTest(translated=translated):
                errors = translation_errors("ru", "waiting", "{position}", translated)
                self.assertEqual(len(errors), 1)
                self.assertIn("ru.waiting", errors[0])
                self.assertIn(expected, errors[0])

    def test_reordering_escaping_and_nested_fields(self):
        self.assertEqual(
            translation_errors(
                "ru", "waiting", "{name} {position:{width}}",
                "{{очередь}} {position:{width}} {name}",
            ),
            [],
        )
        self.assertIn(
            "missing: ['width']",
            translation_errors("ru", "waiting", "{position:{width}}", "{position}")[0],
        )
