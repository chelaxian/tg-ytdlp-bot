"""Smoke test: CREDITS_MSG shows only the WORKING bots (offline).

The credits block lists all five country bots in every language file and is the
same on all five servers; users see the bots that currently work (DE and UK, in
that order). The own bot is always shown; offline bots are hidden.
Run: python tests/smoke/test_x_credits_own_bot.py
"""
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from CONFIG.messages import credits_own_bot_only, _FLEET_BOTS, _LIVE_FLEET_BOTS  # noqa: E402

ok = fail = 0


def check(name, cond, info=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}")
    else:
        fail += 1
        print(f"FAIL {name} {info}")


EN = ("<blockquote><i>Managed by</i> @iilililiiillliiliililliilliliiil\n"
      "🇮🇹 @tgytdlp_it_bot\n🇦🇪 @tgytdlp_uae_bot\n🇬🇧 @tgytdlp_uk_bot\n"
      "🇫🇷 @tgytdlp_fr_bot\n🇩🇪 @tgytdlp_de_bot</blockquote>\n"
      "<b>🌍 Change language: /lang</b>")


def with_own(username):
    mod = types.ModuleType("CONFIG.config")
    mod.Config = type("Config", (), {}) if username is None else type(
        "Config", (), {"BOT_USERNAME": username})
    old = sys.modules.get("CONFIG.config")
    sys.modules["CONFIG.config"] = mod
    try:
        return credits_own_bot_only(EN)
    finally:
        if old is not None:
            sys.modules["CONFIG.config"] = old
        else:
            sys.modules.pop("CONFIG.config", None)


LIVE = ("tgytdlp_de_bot", "tgytdlp_uk_bot")
check("live list is DE then UK", tuple(_LIVE_FLEET_BOTS) == LIVE, _LIVE_FLEET_BOTS)
for own in ("@tgytdlp_de_bot", "tgytdlp_uk_bot"):
    out = with_own(own)
    check(f"{own}: both working bots shown", "@tgytdlp_de_bot" in out and "@tgytdlp_uk_bot" in out, out)
    check(f"{own}: offline bots hidden", all(f"@{b}" not in out for b in ("tgytdlp_it_bot", "tgytdlp_uae_bot", "tgytdlp_fr_bot")), out)
    check(f"{own}: DE line before UK line", out.index("tgytdlp_de_bot") < out.index("tgytdlp_uk_bot"), out)
    check(f"{own}: flags kept", "🇩🇪 @tgytdlp_de_bot\n🇬🇧 @tgytdlp_uk_bot" in out, out)
    check(f"{own}: manager and /lang kept", "@iilililiiillliiliililliilliliiil" in out and "/lang" in out)
    check(f"{own}: no empty lines left", "\n\n" not in out.replace("</blockquote>\n<b>", "X"), out)

out = with_own("tgytdlp_it_bot")
check("offline own bot (IT) is still shown, after the working ones",
      "@tgytdlp_it_bot" in out and out.index("tgytdlp_de_bot") < out.index("tgytdlp_uk_bot") < out.index("tgytdlp_it_bot")
      and "tgytdlp_fr_bot" not in out and "tgytdlp_uae_bot" not in out, out)

check("unknown bot -> text unchanged", with_own("@some_other_bot") == EN)
check("no BOT_USERNAME -> text unchanged", with_own(None) == EN)
check("text without fleet bots passes through", credits_own_bot_only("plain message") == "plain message")
check("empty text ok", credits_own_bot_only("") == "")

# the real per-server source: BOT_NAME (config.py has BOT_NAME="tgytdlp_de_bot")
mod = types.ModuleType("CONFIG.config")
mod.Config = type("Config", (), {"BOT_NAME": "tgytdlp_de_bot"})
old = sys.modules.get("CONFIG.config")
sys.modules["CONFIG.config"] = mod
try:
    out = credits_own_bot_only(EN)
finally:
    if old is not None:
        sys.modules["CONFIG.config"] = old
    else:
        sys.modules.pop("CONFIG.config", None)
check("BOT_NAME fallback works (DE config.py)", "@tgytdlp_de_bot" in out and "@tgytdlp_uk_bot" in out and "tgytdlp_it_bot" not in out, out)

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
