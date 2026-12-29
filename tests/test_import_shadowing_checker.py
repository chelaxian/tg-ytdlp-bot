"""Regression tests for the dependency-free import shadowing policy."""
import textwrap
import unittest

from scripts.check_import_shadowing import find_shadowing


def risks(code):
    return {(f.scope, f.name) for f in find_shadowing(textwrap.dedent(code))}


class ImportShadowingCheckerTests(unittest.TestCase):
    def test_read_before_late_local_import(self):
        self.assertEqual(risks("""
            import re
            def action():
                re.search("a", "a")
                import re
        """), {("action", "re")})

    def test_nested_progress_callback_before_import(self):
        self.assertEqual(risks("""
            from limits import allow
            def download():
                def progress():
                    return allow()
                start(progress)
                if paid:
                    from limits import allow
        """), {("download", "allow")})

    def test_import_in_one_branch_and_read_in_other(self):
        self.assertEqual(risks("""
            from tool import send
            def action(flag):
                if flag:
                    from tool import send
                else:
                    send()
        """), {("action", "send")})

    def test_if_import_does_not_dominate_later_read(self):
        self.assertEqual(risks("""
            import json
            def action(flag):
                if flag:
                    import json
                return json.loads("{}")
        """), {("action", "json")})

    def test_try_import_does_not_dominate_exception_handler(self):
        self.assertEqual(risks("""
            import json
            def action():
                try:
                    raise_error()
                    import json
                except json.JSONDecodeError:
                    pass
        """), {("action", "json")})

    def test_safe_unconditional_import_before_read(self):
        self.assertFalse(risks("""
            import re
            def action():
                import re
                if flag:
                    return re.search("a", "a")
        """))

    def test_safe_branch_local_usage(self):
        self.assertFalse(risks("""
            import re
            def action(flag):
                if flag:
                    import re
                    return re.search("a", "a")
                return None
        """))

    def test_safe_capture_after_import(self):
        self.assertFalse(risks("""
            from limits import allow
            def download():
                from limits import allow
                def progress():
                    return allow()
                return progress
        """))

    def test_nested_function_has_independent_local(self):
        self.assertFalse(risks("""
            import re
            def outer():
                def inner():
                    import re
                    return re.search("a", "a")
                if flag:
                    import re
                return inner()
        """))

    def test_global_declaration_and_parameter_exempt(self):
        self.assertFalse(risks("""
            import re
            def action(re):
                re.search("a", "a")
                import re
            def another():
                global re
                re.search("b", "b")
                import re
        """))

    def test_async_method_and_alias(self):
        self.assertEqual(risks("""
            import urllib.parse as url
            class Downloader:
                async def action(self):
                    result = url.urlparse("https://example.org")
                    import urllib.parse as url
                    return result
        """), {("Downloader.action", "url")})

    def test_scope_name_and_import_alias(self):
        self.assertEqual(risks("""
            from limits import enabled as allow
            def outer():
                def inner():
                    allow()
                    from limits import enabled as allow
        """), {("outer.inner", "allow")})


if __name__ == "__main__":
    unittest.main()
