"""A function-local import must not hide a module-level name that is used elsewhere in it.

Same defect class as tests/test_size_guard_scope.py: Python makes the name local to the
whole function, so a use outside the importing branch raises UnboundLocalError. Broad
``except`` blocks hid it: the #nsfw tag was ignored for audio, the gallery-dl fallback of
url_distractor never ran, the ffmpeg duration fallback returned 0.

Run: python -m unittest tests.test_shadowing_imports -v
"""
import os
import symtable
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CASES = [
    ("DOWN_AND_UP/down_and_audio.py", "down_and_audio", "extract_url_range_tags"),
    ("DOWN_AND_UP/down_and_up.py", "down_and_up", "re"),
    ("URL_PARSERS/url_extractor.py", "url_distractor", "image_command"),
    ("URL_PARSERS/url_extractor.py", "url_distractor", "cookies_from_browser"),
]


class ShadowingImports(unittest.TestCase):
    def test_name_resolves_to_the_module_level_import(self):
        for path, function, name in CASES:
            with self.subTest(path=path, name=name):
                source = os.path.join(ROOT, *path.split("/"))
                with open(source, encoding="utf-8-sig") as fh:
                    module = symtable.symtable(fh.read(), source, "exec")
                self.assertTrue(module.lookup(name).is_imported())
                table = next(c for c in module.get_children() if c.get_name() == function)
                symbol = table.lookup(name)
                self.assertTrue(symbol.is_referenced())
                self.assertTrue(symbol.is_global(), f"{name} is local to {function}")


if __name__ == "__main__":
    unittest.main()
