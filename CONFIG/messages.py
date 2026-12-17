# Messages Configuration
import sys
import os
import logging
import traceback

# Setup logger
logger = logging.getLogger(__name__)

# Add the LANGUAGES directory to the path
sys.path.append(os.path.join(os.path.dirname(__file__), 'LANGUAGES'))

try:
    from CONFIG.LANGUAGES.language_router import get_messages, get_message, set_user_language
except ImportError:
    # Fallback if language router is not available
    def get_messages(user_id=None, language_code=None):
        return {}
    def get_message(message_key, user_id=None, language_code=None):
        return f"[{message_key}]"
    def set_user_language(user_id, language_code):
        return False

_FLEET_BOTS = ("tgytdlp_it_bot", "tgytdlp_uae_bot", "tgytdlp_uk_bot", "tgytdlp_fr_bot", "tgytdlp_de_bot")
# Working bots, in the order users see them. When a restored server goes live,
# add its username here (it must also be in _FLEET_BOTS). A bot that is not
# listed is hidden from everyone else's credits block; its own users still
# see their own line.
_LIVE_FLEET_BOTS = ("tgytdlp_de_bot", "tgytdlp_uk_bot")


def credits_own_bot_only(text):
    """Show only the WORKING bots in a fleet credits block (2026-12-17).

    CREDITS_MSG is shared by all five country servers and lists every bot in
    every language. Users should see the bots that currently work
    (_LIVE_FLEET_BOTS, in that order), not the offline ones. The own bot is
    always shown even if it is not (yet) in the live list. The own bot's
    username comes from Config.BOT_USERNAME / BOT_NAME (e.g. "tgytdlp_de_bot");
    if it cannot be determined, or is not a fleet bot, the text is returned
    unchanged. Lines are taken from the text itself, so flags and per-language
    wording are kept.
    """
    if not text or "tgytdlp_" not in text:
        return text
    own = ""
    try:
        from CONFIG.config import Config
        own = (getattr(Config, "BOT_USERNAME", "") or getattr(Config, "BOT_NAME", "") or "").strip().lstrip("@").lower()
    except Exception:
        pass
    if not own:
        own = os.environ.get("BOT_USERNAME", "").strip().lstrip("@").lower()
    if own not in _FLEET_BOTS:
        return text
    lines = text.split(chr(10))
    core = {}      # bot -> its line cut right after the username
    suffix = ""    # what follows the username on the last fleet line (e.g. "</blockquote>")
    first = last = None
    for i, ln in enumerate(lines):
        for b in _FLEET_BOTS:
            tag = "@" + b
            pos = ln.find(tag)
            if pos != -1:
                core.setdefault(b, ln[:pos + len(tag)])
                suffix = ln[pos + len(tag):]
                if first is None:
                    first = i
                last = i
    if first is None:
        return text
    shown = [b for b in _LIVE_FLEET_BOTS if b in core]
    if own in core and own not in shown:
        shown.append(own)
    block = [core[b] for b in shown]
    block[-1] += suffix
    out = []
    for i, ln in enumerate(lines):
        if i == first:
            out.extend(block)
        if first <= i <= last and any("@" + b in ln for b in _FLEET_BOTS):
            continue
        out.append(ln)
    return chr(10).join(out)


class Messages(object):
    def __init__(self, user_id=None, language_code=None):
        """
        Initialize Messages with user-specific language
        """
        self.user_id = user_id
        self.language_code = language_code
        self._loading = False
        try:
            if self._loading:
                # logger.warning(f"⚠️ [Messages.__init__] Recursive call detected, returning empty dict")
                self._messages = {}
                return
            
            self._loading = True
            # logger.info(f"🔍 [Messages.__init__] Loading messages for user_id={user_id}, language_code={language_code}")
            self._messages = get_messages(user_id, language_code)
            # logger.info(f"🔍 [Messages.__init__] Got messages dict with {len(self._messages)} keys")
            # Debug: log if messages dict is empty
            if not self._messages:
                # logger.warning(f"⚠️ Warning: Empty messages dict for user_id={user_id}, language_code={language_code}")
                # Try to get default language only if we're not already loading default
                if language_code and language_code != 'en':
                    # logger.info(f"🔄 Trying to load default language 'en'...")
                    self._loading = False  # Reset flag before recursive call
                    default_messages = get_messages(None, 'en')
                    self._loading = True
                    if default_messages:
                        self._messages = default_messages
                        # logger.info(f"🔍 [Messages.__init__] Default language dict has {len(self._messages)} keys")
                    else:
                        logger.error(f"❌ Default language 'en' also returned empty dict!")
            self._loading = False
        except Exception as e:
            self._loading = False
            logger.error(f"Error getting messages for user_id={user_id}, language_code={language_code}: {e}")
            logger.error(traceback.format_exc())
            self._messages = {}
    
    def __getattr__(self, name):
        """
        Get message by name from user's selected language ONLY
        """
        if name.startswith('_'):
            return super().__getattribute__(name)
        
        if hasattr(self, '_messages') and self._messages and name in self._messages:
            value = self._messages[name]
            if name == "CREDITS_MSG":
                value = credits_own_bot_only(value)
            return value

        # Key missing in the selected locale (new message not translated yet,
        # or the locale failed to load): show English instead of a raw
        # "[KEY]" placeholder to the user.
        if self.language_code != 'en':
            try:
                english = get_messages(None, 'en')
            except Exception:
                english = None
            if english and name in english:
                return english[name]

        # Debug: log missing message (only first few to avoid spam)
        if hasattr(self, '_messages') and self._messages:
            if not hasattr(self, '_missing_logged'):
                self._missing_logged = set()
            if name not in self._missing_logged and len(self._missing_logged) < 5:
                # logger.warning(f"⚠️ Message '{name}' not found in language dict (user_id={self.user_id}, lang={self.language_code}, dict_size={len(self._messages)})")
                # logger.info(f"🔍 Sample keys in dict: {list(self._messages.keys())[:10]}")
                self._missing_logged.add(name)
        elif not hasattr(self, '_messages') or not self._messages:
            if not hasattr(self, '_empty_logged'):
                logger.error(f"❌ Messages dict is empty or missing! (user_id={self.user_id}, lang={self.language_code})")
                self._empty_logged = True
        
        # If message not found in selected language, return placeholder
        return f"[{name}]"
    
    # All messages are now loaded dynamically from language-specific files
    # through the language router. No static variables needed here.

# Global function to get Messages instance with user language
def get_messages_instance(user_id=None, language_code=None):
    """
    Get Messages instance with user-specific language
    """
    return Messages(user_id, language_code)

# GLOBAL PROTECTION: Safe function that NEVER fails
def safe_get_messages(user_id=None, language_code=None):
    """
    SAFE function that NEVER raises NameError for 'messages'
    This function is GUARANTEED to return a Messages object
    """
    try:
        # Convert user_id to int if it's a string (for compatibility)
        if user_id is not None and isinstance(user_id, str):
            try:
                user_id = int(user_id)
            except (ValueError, TypeError):
                pass  # Keep as string if conversion fails
        
        return get_messages_instance(user_id, language_code)
    except Exception as e:
        logger.error(f"Error in safe_get_messages: {e}")
        logger.error(traceback.format_exc())
        # If everything fails, return a minimal Messages object
        return Messages(None, None)

# GLOBAL PROTECTION: Safe function for any context
def safe_messages(user_id=None):
    """
    ULTRA-SAFE function that works in ANY context
    """
    try:
        return get_messages_instance(user_id)
    except Exception:
        try:
            return get_messages_instance(None)
        except Exception:
            # Last resort - return a dummy object
            class DummyMessages:
                def __getattr__(self, name):
                    return f"[{name}]"
            return DummyMessages()

# Backward compatibility - create default instance lazily to avoid import-time issues
# Note: This is created on first access, not at import time
_messages_instance = None

def _get_messages():
    """Get or create default messages instance (lazy initialization)"""
    global _messages_instance
    if _messages_instance is None:
        _messages_instance = Messages(None, 'en')
    return _messages_instance

# For backward compatibility - use a class that lazily creates the instance
class _MessagesProxy:
    def __getattr__(self, name):
        return getattr(_get_messages(), name)

messages = _MessagesProxy()