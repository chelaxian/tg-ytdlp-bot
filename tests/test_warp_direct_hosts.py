"""Regression: main referenced WARP direct-host symbols that only existed on DE.

CONFIG/_config.py reads DomainsConfig.NO_WARP_DOMAINS and
DOWN_AND_UP/gallery_dl_hook.py imports warp_tunnel.set_force_direct; both must
exist in the repository, and direct hosts must bypass the tunnel.
"""
import logging
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Isolate from the deployment-only CONFIG/config.py and the bot logger.
_STUBS = {
    "CONFIG.config": types.SimpleNamespace(Config=types.SimpleNamespace()),
    "HELPERS.logger": types.SimpleNamespace(logger=logging.getLogger("test_warp")),
}
_saved = {k: sys.modules.get(k) for k in _STUBS}
for _k, _v in _STUBS.items():
    sys.modules[_k] = _v
sys.modules.pop("HELPERS.warp_tunnel", None)
try:
    from CONFIG.domains import DomainsConfig  # noqa: E402
    from HELPERS import warp_tunnel  # noqa: E402
finally:
    for _k, _v in _saved.items():
        if _v is None:
            sys.modules.pop(_k, None)
        else:
            sys.modules[_k] = _v


class WarpDirectHostsTest(unittest.TestCase):
    def tearDown(self):
        warp_tunnel.set_force_direct(False)

    def test_no_warp_domains_defined(self):
        hosts = tuple(DomainsConfig.NO_WARP_DOMAINS)
        self.assertIn("vk.com", hosts)
        self.assertTrue(all(isinstance(h, str) and h for h in hosts))

    def test_force_direct_disables_proxy(self):
        with mock.patch.object(warp_tunnel, "enabled", return_value=True), \
             mock.patch.object(warp_tunnel, "_shared_proxy_url", return_value="socks5://127.0.0.1:1"):
            self.assertEqual(warp_tunnel.proxy_url(), "socks5://127.0.0.1:1")
            warp_tunnel.set_force_direct(True)
            self.assertTrue(warp_tunnel.is_force_direct())
            self.assertIsNone(warp_tunnel.proxy_url())

    def test_subprocess_env_excludes_direct_hosts(self):
        orig_cfg = warp_tunnel._cfg

        def cfg(name):
            if name == "WARP_DIRECT_HOSTS":
                return ("VK.com", "userapi.com")
            return orig_cfg(name)

        with mock.patch.object(warp_tunnel, "proxy_url", return_value="socks5://127.0.0.1:1"), \
             mock.patch.object(warp_tunnel, "_cfg", side_effect=cfg):
            env = warp_tunnel.subprocess_env({})
        self.assertEqual(env["HTTPS_PROXY"], "socks5://127.0.0.1:1")
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,::1,vk.com,userapi.com")
        self.assertEqual(env["no_proxy"], env["NO_PROXY"])


if __name__ == "__main__":
    unittest.main()
