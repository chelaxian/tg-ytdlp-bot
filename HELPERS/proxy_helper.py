from HELPERS.cookie_file import validated_cookie_options
import yt_dlp
import logging
import os
import random
from urllib.parse import quote
from COMMANDS.proxy_cmd import get_proxy_config
from CONFIG.messages import Messages, safe_get_messages
from HELPERS.pot_helper import add_pot_to_ytdl_opts
from HELPERS.safe_messeger import safe_send_message
from URL_PARSERS.youtube import is_youtube_url
from HELPERS.proxy_utils import test_proxy_url, redact_proxy_url_for_logs

logger = logging.getLogger(__name__)

PROXY_TEST_TIMEOUT = 5

_proxy_failed_for_task = {}

_auto_proxy_cache = {}

def _auto_proxy_cache_key(user_id, url):
    domain = extract_domain_from_url(url)
    return (user_id, domain)

def get_cached_auto_proxy(user_id, url):
    import time
    from CONFIG.limits import LimitsConfig
    key = _auto_proxy_cache_key(user_id, url)
    entry = _auto_proxy_cache.get(key)
    if not entry:
        return None
    ttl = getattr(LimitsConfig, 'AUTO_PROXY_CACHE_TTL', 300)
    if time.monotonic() - entry['timestamp'] > ttl:
        _auto_proxy_cache.pop(key, None)
        return None
    return entry['proxy_url']

def set_cached_auto_proxy(user_id, url, proxy_url):
    import time
    from CONFIG.limits import LimitsConfig
    key = _auto_proxy_cache_key(user_id, url)
    _auto_proxy_cache[key] = {'proxy_url': proxy_url, 'timestamp': time.monotonic()}
    logger.info(f"[AUTO_PROXY_CACHE] Cached proxy for {key}: will reuse for {getattr(LimitsConfig, 'AUTO_PROXY_CACHE_TTL', 300)}s")

def get_direct_link_with_proxy(url: str, format_spec: str = "bv+ba/best", user_id: int = None) -> dict:
    """
    Get direct stream link using proxy
    
    Args:
        url (str): Video URL
        format_spec (str): Format specification for yt-dlp
        
    Returns:
        dict: Dictionary with direct links for different players
    """
    try:
        # Get proxy configuration
        proxy_config = get_proxy_config()
        
        # Configure yt-dlp options with proxy
        ydl_opts = {
            'format': format_spec,
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
            'nocheckcertificate': True,
            'ignoreerrors': False,
            'socket_timeout': 60,
        }
        
        # Add proxy configuration
        if proxy_config and 'type' in proxy_config and 'ip' in proxy_config and 'port' in proxy_config:
            proxy_url = build_proxy_url(proxy_config)
            if proxy_url:
                ydl_opts['proxy'] = proxy_url
                logger.info("Using proxy for yt-dlp")
        else:
            _messages = safe_get_messages(user_id)
            logger.warning(_messages.HELPER_PROXY_CONFIG_INCOMPLETE_MSG)
        
        # Add cookie file for YouTube if user_id is provided
        #if user_id and 'youtube.com' in url or 'youtu.be' in url:
        if user_id:
            messages = safe_get_messages(user_id)
            cookie_path = messages.HELPER_PROXY_COOKIE_PATH_MSG.format(user_id=user_id)
            if os.path.exists(cookie_path):
                ydl_opts['cookiefile'] = cookie_path
        
        # Extract video info
        with yt_dlp.YoutubeDL(validated_cookie_options(ydl_opts)) as ydl:
            info = ydl.extract_info(url, download=False)
            
        if not info:
            raise Exception("Failed to extract video information")
            
        # Get the best format URL
        if 'url' in info:
            direct_url = info['url']
        elif 'formats' in info and info['formats']:
            # Get the best format
            best_format = None
            for fmt in info['formats']:
                if fmt.get('vcodec') != 'none' and fmt.get('acodec') != 'none':
                    best_format = fmt
                    break
            if not best_format:
                best_format = info['formats'][0]
            direct_url = best_format['url']
        else:
            raise Exception("No direct URL found")
            
        # Some extractors (e.g. VK Video) return formats whose 'url' field is None
        # (HLS-only / login-required / geo-blocked). Guard before dereferencing it
        # below (quote/urlparse/replace would otherwise crash) — issue #363.
        if not direct_url:
            raise Exception("No direct URL found (format has no playable url)")
        
        # Create player-specific URLs
        encoded_url = quote(direct_url, safe='')
        
        # Parse URL to get host and path for Android intent
        from urllib.parse import urlparse
        parsed_url = urlparse(direct_url)
        scheme = parsed_url.scheme
        host_path = f"{parsed_url.netloc}{parsed_url.path}"
        if parsed_url.query:
            host_path += f"?{parsed_url.query}"
        if parsed_url.fragment:
            host_path += f"#{parsed_url.fragment}"
        
        player_urls = {
            'direct': direct_url,
            'vlc_ios': f"vlc-x-callback://x-callback-url/stream?url={encoded_url}",
            'vlc_android': f"intent://{host_path}#Intent;scheme={scheme};package=org.videolan.vlc;type=video/*;end"
        }
        
        return {
            'success': True,
            'title': info.get('title', 'Unknown'),
            'duration': info.get('duration', 0),
            'player_urls': player_urls
        }
        
    except Exception as e:
        # Known content/extractor conditions (deleted video, upstream extractor
        # crash such as ok.ru's json.loads(dict), issues #469/#471) are expected:
        # WARNING with the category; ERROR only for unclassified failures.
        from HELPERS.ytdlp_errors import classify_retryability
        _category = classify_retryability(str(e))
        if _category:
            logger.warning(f"Error getting direct link with proxy ({_category}): {e}")
        else:
            logger.error(f"Error getting direct link with proxy: {e}")
        return {
            'success': False,
            'error': str(e)
        }

def build_proxy_url(proxy_config):
    """Build proxy URL from configuration dict.
    
    Supports: http, https, socks4, socks5, socks5h.
    Format: <type>://[<user>:<password>@]<ip>:<port>
    """
    if not proxy_config or 'type' not in proxy_config or 'ip' not in proxy_config or 'port' not in proxy_config:
        return None
    # an emptied PROXY_IP / PROXY_PORT means "no proxy", not "http://:port"
    if not str(proxy_config['ip'] or '').strip() or not str(proxy_config['port'] or '').strip():
        return None
    
    ptype = proxy_config['type']
    ip = proxy_config['ip']
    port = proxy_config['port']
    user = proxy_config.get('user')
    password = proxy_config.get('password')
    
    auth = f"{user}:{password}@" if user and password else ""
    return f"{ptype}://{auth}{ip}:{port}"

def add_proxy_to_ytdl_opts(ytdl_opts: dict, url: str, user_id: int = None) -> dict:
    """Add proxy to yt-dlp options if proxy is enabled for user or domain requires it"""
    logger.info(f"add_proxy_to_ytdl_opts called: user_id={user_id}, url={url}")
    
    if is_no_proxy_domain(url):
        logger.info(f"Domain is in NO_PROXY_DOMAINS - skipping proxy for {url}")
        ytdl_opts.pop('proxy', None)
        return ytdl_opts
    
    if needs_auto_proxy(url):
        cached = get_cached_auto_proxy(user_id, url) if user_id else None
        if cached:
            if cached == '__direct__':
                logger.info(f"[AUTO_PROXY_CACHE] Reusing cached direct connection for {url}")
                ytdl_opts.pop('proxy', None)
            else:
                logger.info(f"[AUTO_PROXY_CACHE] Reusing cached proxy for {url}")
                ytdl_opts['proxy'] = cached
        else:
            logger.info(f"Domain needs auto-proxy (AUTO_PROXY_DOMAINS or NSFW) - skipping initial proxy for {url}")
            ytdl_opts.pop('proxy', None)
        return ytdl_opts
    
    # ГЛОБАЛЬНАЯ ЗАЩИТА: Инициализируем messages
    messages = safe_get_messages(user_id)
    
    # Priority 1: Check if user has selected a country from proxy file
    if user_id:
        try:
            from COMMANDS.proxy_cmd import get_proxy_url_for_user_country
            country_proxy_url, selected_country = get_proxy_url_for_user_country(user_id)
            if country_proxy_url:
                ytdl_opts['proxy'] = country_proxy_url
                logger.info(f"Using proxy from file for country {selected_country}")
                return ytdl_opts
        except Exception as e:
            logger.warning(f"Error checking country proxy for user {user_id}: {e}")
            pass
    
    # Priority 2: When user has proxy enabled but no country (AUTO mode) - do NOT add proxy to initial request.
    # First request goes without proxy; proxy is used only on retry when YouTube returns geo-error with country list (retry_download_with_proxy).
    if user_id:
        try:
            from COMMANDS.proxy_cmd import is_proxy_enabled
            proxy_enabled = is_proxy_enabled(user_id)
            logger.info(f"User {user_id} proxy enabled: {proxy_enabled}")
            if proxy_enabled:
                # AUTO: no proxy on first request; retry with proxy only when geo-error with country list
                logger.info(f"User {user_id} in AUTO mode (no country) - not adding proxy to initial request")
                return ytdl_opts
        except Exception as e:
            logger.warning(f"Error checking proxy for user {user_id}: {e}")
            pass
    
    # Priority 3: Check if domain requires specific proxy (only if user proxy is OFF or no user)
    logger.info(f"Checking domain-specific proxy for {url}")
    proxy_config = select_proxy_for_domain(url)
    if proxy_config:
        proxy_url = build_proxy_url(proxy_config)
        if proxy_url:
            ytdl_opts['proxy'] = proxy_url
            logger.info(f"Added domain-specific proxy for {url}: [redacted]")
        else:
            # never log the whole config: it holds the proxy password
            logger.warning(f"Failed to build proxy URL from config: {proxy_config.get('type')}://{proxy_config.get('ip')}:{proxy_config.get('port')}")
    else:
        logger.info(f"No domain-specific proxy found for {url}")
    
    return ytdl_opts

from HELPERS.download_watchdog import DownloadWatchdogExpired


def _is_route_independent_error(exc) -> bool:
    """True when an error looks the same through every proxy / direct route.

    Uses the shared classifier (HELPERS/ytdlp_errors.py). Rate limits are
    excluded on purpose: they are per-IP, so another proxy can genuinely help.
    """
    from HELPERS.ytdlp_errors import should_abort_retries, classify_retryability, RATE_LIMITED
    error_text = str(exc)
    return should_abort_retries(error_text) and classify_retryability(error_text) != RATE_LIMITED


def _is_repeat_pointless(exc) -> bool:
    """True when running the same download again can only waste time.

    The user cancelled it, it hit the download time or size limit, or its
    files were removed while it ran (the server quota cleanup).
    """
    from HELPERS.ytdlp_errors import is_download_limit, is_user_cancelled
    return isinstance(exc, FileNotFoundError) or is_user_cancelled(exc) or is_download_limit(exc)


def has_alternative_proxy_route(url: str, user_id: int = None) -> bool:
    """True when try_with_proxy_fallback() would try a route different from
    the initial request built by add_proxy_to_ytdl_opts().

    False for NO_PROXY domains, users without proxy, AUTO mode without a
    selected country and countries without proxies: in all those cases
    try_with_proxy_fallback() only re-runs the identical request, which is a
    pure retry storm when used as a *fallback* (issues #362, #436, #479).
    """
    if is_no_proxy_domain(url):
        return False
    if needs_auto_proxy(url):
        return True
    if not user_id:
        return False
    try:
        from COMMANDS.proxy_cmd import is_proxy_enabled, get_user_selected_country, get_proxies_for_country
        if not is_proxy_enabled(user_id):
            return False
        selected_country = get_user_selected_country(user_id)
        return bool(selected_country and get_proxies_for_country(selected_country))
    except Exception as e:
        logger.warning(f"Could not determine proxy route for user {user_id}: {e}")
        return False


def try_with_proxy_fallback(ytdl_opts: dict, url: str, user_id: int = None, operation_func=None, *args, **kwargs):
    """
    Try operation with different proxies in case of failure when user proxy is enabled
    
    Args:
        ytdl_opts: yt-dlp options
        url: URL to process
        user_id: User ID
        operation_func: Function to call with ytdl_opts
        *args, **kwargs: Additional arguments for operation_func
    
    Returns:
        Result of operation_func or None if all proxies failed
    """
    messages = safe_get_messages(user_id)
    if not operation_func:
        return None
    
    if is_no_proxy_domain(url):
        logger.info(f"Domain is in NO_PROXY_DOMAINS - calling operation directly without proxy for {url}")
        opts_no_proxy = ytdl_opts.copy()
        opts_no_proxy.pop('proxy', None)
        return operation_func(opts_no_proxy, *args, **kwargs)
    
    if needs_auto_proxy(url):
        logger.info(f"Domain needs auto-proxy (AUTO_PROXY_DOMAINS or NSFW) - using auto-proxy fallback for {url}")
        return try_auto_proxy_fallback(ytdl_opts, url, user_id, operation_func, *args, **kwargs)
    
    # Check if user has proxy enabled
    if not user_id:
        # No user ID, try without proxy fallback
        return operation_func(ytdl_opts, *args, **kwargs)
    
    try:
        from COMMANDS.proxy_cmd import is_proxy_enabled
        proxy_enabled = is_proxy_enabled(user_id)
    except Exception as e:
        logger.warning(f"Error checking proxy for user {user_id}: {e}")
        return operation_func(ytdl_opts, *args, **kwargs)
    if not proxy_enabled:
        # User proxy is disabled, try without proxy fallback
        try:
            return operation_func(ytdl_opts, *args, **kwargs)
        except Exception as e:
            if _is_repeat_pointless(e):
                raise
            # A fresh extraction often fixes a 403 on the media URL.
            logger.warning(f"Operation failed for user {user_id}, repeating once: {e}")
        return operation_func(ytdl_opts, *args, **kwargs)
    
    # Check if user has selected a country from proxy file
    try:
        from COMMANDS.proxy_cmd import get_user_selected_country, get_proxies_for_country
        from CONFIG.limits import LimitsConfig
        selected_country = get_user_selected_country(user_id)
        if selected_country:
            # User selected country - try proxies from file (HTTP first, then SOCKS5)
            proxies = get_proxies_for_country(selected_country)
            if proxies:
                # В рамках одной задачи (user_id, url) каждый прокси пробуем только один раз
                task_key = (user_id, url)
                failed_for_task = _proxy_failed_for_task.setdefault(task_key, set())
                proxies = [p for p in proxies if p['proxy_url'] not in failed_for_task]
                if not proxies:
                    logger.info(f"All {len(failed_for_task)} proxies for this task were already tried and failed, skipping")
                    _proxy_failed_for_task.pop(task_key, None)
                    return None
                # Для балансировки нагрузки прокси одной страны перебираем в случайном порядке
                random.shuffle(proxies)
                # Применяем лимит на количество прокси в рамках одной страны
                max_per_country = getattr(LimitsConfig, "MAX_PROXIES_PER_COUNTRY", 3)
                if len(proxies) > max_per_country:
                    proxies = proxies[:max_per_country]
                logger.info(
                    f"User {user_id} selected country {selected_country}, "
                    f"trying {len(proxies)} proxies from file (already failed in this task: {len(failed_for_task)})"
                )
                total_proxies = len(proxies)
                for i, proxy_info in enumerate(proxies):
                    try:
                        proxy_url = proxy_info['proxy_url']
                        if not test_proxy_url(proxy_url, timeout=PROXY_TEST_TIMEOUT):
                            logger.warning(f"Skipping proxy (unreachable): {proxy_info.get('country', '?')} {proxy_info.get('type', '?')}")
                            continue
                        # Сообщение пользователю: какой прокси используется (страна, без технических деталей)
                        try:
                            proxy_country = proxy_info.get('country', selected_country)
                            msg_template = getattr(safe_get_messages(user_id), 'PROXY_TRYING_COUNTRY_MSG', None)
                            if msg_template:
                                safe_send_message(user_id, msg_template.format(country=proxy_country, current=i + 1, total=total_proxies))
                        except Exception as notify_e:
                            logger.debug("Could not send proxy progress to user: %s", notify_e)
                        current_opts = ytdl_opts.copy()
                        current_opts['proxy'] = proxy_url
                        # Добавляем PO token provider для YouTube (если еще не добавлен)
                        if is_youtube_url(url):
                            current_opts = add_pot_to_ytdl_opts(current_opts, url)
                        
                        # Если это HLS-стрим - добавляем параметры для быстрого прерывания при ошибках 403
                        if "m3u8" in url.lower() or current_opts.get("downloader") == "ffmpeg" or current_opts.get("hls_prefer_native") is False:
                            logger.info("HLS stream with proxy detected in fallback - adding fast-fail options")
                            # Используем native HLS downloader вместо ffmpeg, чтобы параметры работали
                            current_opts["hls_prefer_native"] = True
                            current_opts["downloader"] = "native"  # Используем native downloader для HLS
                            current_opts["fragment_retries"] = 3
                            current_opts["hls_fragment_retries"] = 3
                            current_opts["abort_on_unavailable_fragment"] = True
                            # Добавляем таймаут для downloader_args
                            if "downloader_args" not in current_opts:
                                current_opts["downloader_args"] = {}
                            current_opts["downloader_args"]["ffmpeg"] = ["-timeout", "10000000"]  # 10 секунд таймаут для ffmpeg
                        
                        logger.info(f"Trying {url} with proxy from file {i+1}/{len(proxies)} ({proxy_info['type']}): [redacted]")
                        result = operation_func(current_opts, *args, **kwargs)
                        
                        if result is not None:
                            logger.info(f"Success with proxy from file {i+1}/{len(proxies)} ({proxy_info['type']}): [redacted]")
                            _proxy_failed_for_task.pop(task_key, None)
                            return result
                        else:
                            logger.warning(f"Operation returned None with proxy from file {i+1}/{len(proxies)} ({proxy_info['type']}): [redacted]")
                            failed_for_task.add(proxy_url)
                    except Exception as e:
                        # Avoid logging exception messages that may contain full proxy URLs with credentials
                        logger.warning(
                            "Failed with proxy from file %d/%d (%s): %s",
                            i + 1,
                            len(proxies),
                            proxy_info.get('type', '?'),
                            type(e).__name__,
                        )
                        failed_for_task.add(proxy_url)
                        if _is_route_independent_error(e):
                            # Same answer through every proxy: stop rotating and
                            # surface the real error (issues #362, #436, #475, #479).
                            logger.warning(f"Route-independent error via proxy for {url}, stopping proxy rotation")
                            _proxy_failed_for_task.pop(task_key, None)
                            raise
                        continue
                
                # All proxies from file failed for selected country - do NOT fall back to config proxies
                # User explicitly selected a country, so we should only use proxies from that country
                logger.warning(f"All proxies from file for country {selected_country} failed, not trying config proxies (user selected specific country)")
                _proxy_failed_for_task.pop(task_key, None)
                # Try without proxy as last resort
                try:
                    logger.info(f"Trying {url} without proxy as last resort (selected country proxies failed)")
                    current_opts = ytdl_opts.copy()
                    if 'proxy' in current_opts:
                        del current_opts['proxy']
                    # Добавляем PO token provider для YouTube (если еще не добавлен)
                    if is_youtube_url(url):
                        current_opts = add_pot_to_ytdl_opts(current_opts, url)
                    return operation_func(current_opts, *args, **kwargs)
                except DownloadWatchdogExpired:
                    raise
                except Exception as e:
                    logger.error(f"Failed without proxy for {url}: {e}")
                    return None
            else:
                # Selected country but no proxies found - return None
                logger.warning(f"User selected country {selected_country} but no proxies found for this country")
                return None
        else:
            # No country selected (AUTO mode) - do NOT try all proxies; let caller handle geo error and use retry_download_with_proxy (matching countries only)
            logger.info(f"User {user_id} in AUTO mode (no country) - not iterating over all proxies; geo retry will use only countries from YouTube error")
            return None
    except DownloadWatchdogExpired:
        raise
    except Exception as e:
        logger.warning(f"Error checking user selected country: {e}")
    
    return None

def is_proxy_domain(url: str) -> bool:
    """Check if the domain is in PROXY_1_DOMAINS or PROXY_2_DOMAINS"""
    from CONFIG.domains import DomainsConfig
    
    domain = extract_domain_from_url(url)
    
    # Check PROXY_1_DOMAINS
    if hasattr(DomainsConfig, 'PROXY_1_DOMAINS') and DomainsConfig.PROXY_1_DOMAINS:
        if is_domain_in_list(domain, DomainsConfig.PROXY_1_DOMAINS):
            return True
    
    # Check PROXY_2_DOMAINS
    if hasattr(DomainsConfig, 'PROXY_2_DOMAINS') and DomainsConfig.PROXY_2_DOMAINS:
        if is_domain_in_list(domain, DomainsConfig.PROXY_2_DOMAINS):
            return True
    
    return False

def is_no_proxy_domain(url: str) -> bool:
    """Check if domain should NEVER use proxy (e.g. PornHub breaks through proxy)"""
    from CONFIG.domains import DomainsConfig
    
    if not hasattr(DomainsConfig, 'NO_PROXY_DOMAINS') or not DomainsConfig.NO_PROXY_DOMAINS:
        return False
    
    domain = extract_domain_from_url(url)
    return is_domain_in_list(domain, DomainsConfig.NO_PROXY_DOMAINS)

def is_auto_proxy_domain(url: str) -> bool:
    """Check if domain should use AUTO_PROXY mode (try direct first, then all proxies in random order)"""
    from CONFIG.domains import DomainsConfig
    
    if not hasattr(DomainsConfig, 'AUTO_PROXY_DOMAINS') or not DomainsConfig.AUTO_PROXY_DOMAINS:
        return False
    
    domain = extract_domain_from_url(url)
    return is_domain_in_list(domain, DomainsConfig.AUTO_PROXY_DOMAINS)

_nsfw_proxy_cache = {}

def is_nsfw_auto_proxy(url: str) -> bool:
    """Check if PROXY_ALL_NSFW is enabled and URL is detected as NSFW (same auto-proxy behaviour as AUTO_PROXY_DOMAINS)"""
    try:
        from CONFIG.domains import DomainsConfig
        if not getattr(DomainsConfig, 'PROXY_ALL_NSFW', False):
            return False

        domain = extract_domain_from_url(url)

        cached = _nsfw_proxy_cache.get(domain)
        if cached is not None:
            return cached

        from HELPERS.porn import is_porn
        result = is_porn(url, "", "", None)

        _nsfw_proxy_cache[domain] = result
        if result:
            logger.info(f"[PROXY_ALL_NSFW] NSFW detected for {domain}, enabling auto-proxy")
        return result
    except Exception as e:
        logger.warning(f"is_nsfw_auto_proxy check failed: {e}")
        return False

def needs_auto_proxy(url: str) -> bool:
    """Combined check: AUTO_PROXY_DOMAINS or NSFW auto-proxy"""
    return is_auto_proxy_domain(url) or is_nsfw_auto_proxy(url)

def get_all_available_proxies():
    """Collect all proxies from config + proxy file, return list of {'proxy_url': str, 'source': str}"""
    proxies = []
    
    # Config proxies
    try:
        configs = get_all_proxy_configs()
        for cfg in configs:
            url = build_proxy_url(cfg)
            if url:
                proxies.append({'proxy_url': url, 'source': 'config'})
    except Exception as e:
        logger.warning(f"Error collecting config proxies: {e}")
    
    # File proxies
    try:
        from HELPERS.proxy_file_helper import get_all_proxies_from_file
        file_proxies = get_all_proxies_from_file()
        for p in file_proxies:
            if p.get('proxy_url'):
                proxies.append({'proxy_url': p['proxy_url'], 'source': 'file'})
    except Exception as e:
        logger.warning(f"Error collecting file proxies: {e}")
    
    return proxies

def try_auto_proxy_fallback(ytdl_opts: dict, url: str, user_id: int = None, operation_func=None, *args, **kwargs):
    """
    For AUTO_PROXY domains: try operation directly first, then iterate ALL available proxies
    in random order until success or limits exceeded. Caches working proxy for reuse.
    """
    import time
    from CONFIG.limits import LimitsConfig
    
    if not operation_func:
        return None
    
    max_time = getattr(LimitsConfig, 'AUTO_PROXY_MAX_TIME', 300)
    max_attempts = getattr(LimitsConfig, 'AUTO_PROXY_MAX_ATTEMPTS', 100)
    start_time = time.monotonic()
    
    # Step 0: Try cached proxy first
    cached = get_cached_auto_proxy(user_id, url) if user_id else None
    if cached:
        logger.info(f"[AUTO_PROXY_CACHE] Trying cached proxy for {url}")
        try:
            opts_cached = ytdl_opts.copy()
            opts_cached['proxy'] = cached
            result = operation_func(opts_cached, *args, **kwargs)
            if result is not None:
                logger.info(f"[AUTO_PROXY_CACHE] Cached proxy succeeded for {url}")
                return result
        except DownloadWatchdogExpired:
            raise
        except Exception as e:
            logger.warning(f"[AUTO_PROXY_CACHE] Cached proxy failed for {url}: {type(e).__name__} - invalidating cache")
            _auto_proxy_cache.pop(_auto_proxy_cache_key(user_id, url), None)
    
    # Step 1: Try direct (no proxy)
    logger.info(f"[AUTO_PROXY] Trying {url} directly (no proxy)")
    try:
        opts_direct = ytdl_opts.copy()
        opts_direct.pop('proxy', None)
        result = operation_func(opts_direct, *args, **kwargs)
        if result is not None:
            logger.info(f"[AUTO_PROXY] Direct connection succeeded for {url}")
            if user_id:
                set_cached_auto_proxy(user_id, url, '__direct__')
            return result
    except Exception as e:
        logger.warning(f"[AUTO_PROXY] Direct failed for {url}: {type(e).__name__}")
        if _is_route_independent_error(e):
            # Deleted / private / 4xx content is the same through any of the
            # (up to AUTO_PROXY_MAX_ATTEMPTS) proxies: do not rotate.
            logger.warning(f"[AUTO_PROXY] Route-independent error for {url}, not trying proxies")
            raise
    
    # Step 2: Collect and shuffle all proxies
    all_proxies = get_all_available_proxies()
    if not all_proxies:
        logger.warning(f"[AUTO_PROXY] No proxies available for {url}")
        return None
    
    random.shuffle(all_proxies)
    total = len(all_proxies)
    logger.info(f"[AUTO_PROXY] Collected {total} proxies, starting random iteration (limit: {max_time}s / {max_attempts} attempts)")
    
    for i, proxy_info in enumerate(all_proxies):
        if i >= max_attempts:
            logger.warning(f"[AUTO_PROXY] Reached max attempts ({max_attempts}) for {url}")
            break
        elapsed = time.monotonic() - start_time
        if elapsed >= max_time:
            logger.warning(f"[AUTO_PROXY] Reached time limit ({max_time}s) for {url}")
            break
        
        proxy_url = proxy_info['proxy_url']
        proxy_source = proxy_info.get('source', '?')
        
        if not test_proxy_url(proxy_url, timeout=PROXY_TEST_TIMEOUT):
            logger.debug(f"[AUTO_PROXY] Skipping unreachable proxy {i+1}/{total} ({proxy_source})")
            continue
        
        try:
            current_opts = ytdl_opts.copy()
            current_opts['proxy'] = proxy_url
            logger.info(f"[AUTO_PROXY] Trying proxy {i+1}/{total} ({proxy_source}) for {url}")
            result = operation_func(current_opts, *args, **kwargs)
            if result is not None:
                logger.info(f"[AUTO_PROXY] Success with proxy {i+1}/{total} ({proxy_source}) for {url}")
                if user_id:
                    set_cached_auto_proxy(user_id, url, proxy_url)
                return result
        except Exception as e:
            logger.debug(f"[AUTO_PROXY] Proxy {i+1}/{total} ({proxy_source}) failed: {type(e).__name__}")
            if _is_route_independent_error(e):
                logger.warning(f"[AUTO_PROXY] Route-independent error via proxy for {url}, stopping proxy rotation")
                raise
            continue
    
    logger.warning(f"[AUTO_PROXY] All proxies exhausted for {url}")
    return None

def _config_proxy(prefix):
    """PROXY_* / PROXY_2_* from config, or None when the IP or port is empty or unset."""
    from CONFIG.config import Config
    ip = str(getattr(Config, prefix + 'IP', '') or '').strip()
    port = getattr(Config, prefix + 'PORT', '')
    if not ip or not str(port or '').strip():
        return None
    return {
        'type': getattr(Config, prefix + 'TYPE', 'http') or 'http',
        'ip': ip,
        'port': port,
        'user': getattr(Config, prefix + 'USER', ''),
        'password': getattr(Config, prefix + 'PASSWORD', ''),
    }

def get_proxy_config():
    """Get proxy configuration from config (None if PROXY_IP / PROXY_PORT is empty)"""
    return _config_proxy('PROXY_')

def get_proxy_2_config():
    """Get second proxy configuration from config (None if PROXY_2_IP / PROXY_2_PORT is empty)"""
    return _config_proxy('PROXY_2_')

def get_all_proxy_configs():
    """Get all available proxy configurations"""
    from CONFIG.config import Config
    
    configs = []
    
    # First proxy
    if hasattr(Config, 'PROXY_TYPE') and hasattr(Config, 'PROXY_IP') and hasattr(Config, 'PROXY_PORT'):
        if Config.PROXY_IP and Config.PROXY_PORT:
            configs.append({
                'type': Config.PROXY_TYPE,
                'ip': Config.PROXY_IP,
                'port': Config.PROXY_PORT,
                'user': Config.PROXY_USER,
                'password': Config.PROXY_PASSWORD
            })
    
    # Second proxy
    if hasattr(Config, 'PROXY_2_TYPE') and hasattr(Config, 'PROXY_2_IP') and hasattr(Config, 'PROXY_2_PORT'):
        if Config.PROXY_2_IP and Config.PROXY_2_PORT:
            configs.append({
                'type': Config.PROXY_2_TYPE,
                'ip': Config.PROXY_2_IP,
                'port': Config.PROXY_2_PORT,
                'user': Config.PROXY_2_USER,
                'password': Config.PROXY_2_PASSWORD
            })
    
    return configs

def extract_domain_from_url(url):
    """Extract domain from URL, handling subdomains properly"""
    if '://' in url:
        domain = url.split('://')[1].split('/')[0]
    else:
        domain = url.split('/')[0]
    
    # Remove www. prefix if present
    if domain.startswith('www.'):
        domain = domain[4:]
    
    return domain

def is_domain_in_list(domain, domain_list):
    """Check if domain or any of its subdomains match entries in domain_list"""
    if not domain_list:
        return False
    
    # Direct match
    if domain in domain_list:
        return True
    
    # Check if any domain in the list is a subdomain of the current domain
    for listed_domain in domain_list:
        if domain.endswith('.' + listed_domain):
            return True
    
    return False

def select_proxy_for_domain(url):
    """Select appropriate proxy for domain based on PROXY_1_DOMAINS and PROXY_2_DOMAINS"""
    from CONFIG.domains import DomainsConfig
    
    if is_no_proxy_domain(url):
        logger.info(f"select_proxy_for_domain: domain is in NO_PROXY_DOMAINS, skipping proxy for {url}")
        return None
    
    if needs_auto_proxy(url):
        logger.info(f"select_proxy_for_domain: domain needs auto-proxy (AUTO_PROXY_DOMAINS or NSFW), skipping static proxy for {url}")
        return None
    
    domain = extract_domain_from_url(url)
    
    logger.info(f"select_proxy_for_domain: URL={url}, extracted_domain={domain}")
    logger.info(f"PROXY_2_DOMAINS: {getattr(DomainsConfig, 'PROXY_2_DOMAINS', 'NOT_FOUND')}")
    logger.info(f"PROXY_1_DOMAINS: {getattr(DomainsConfig, 'PROXY_1_DOMAINS', 'NOT_FOUND')}")
    
    # Check PROXY_2_DOMAINS first
    if hasattr(DomainsConfig, 'PROXY_2_DOMAINS') and DomainsConfig.PROXY_2_DOMAINS:
        if is_domain_in_list(domain, DomainsConfig.PROXY_2_DOMAINS):
            logger.info(f"Domain {domain} found in PROXY_2_DOMAINS, using proxy 2")
            return get_proxy_2_config()
    
    # Check PROXY_1_DOMAINS
    if hasattr(DomainsConfig, 'PROXY_1_DOMAINS') and DomainsConfig.PROXY_1_DOMAINS:
        if is_domain_in_list(domain, DomainsConfig.PROXY_1_DOMAINS):
            logger.info(f"Domain {domain} found in PROXY_1_DOMAINS, using proxy 1")
            return get_proxy_config()
    
    logger.info(f"Domain {domain} not found in any proxy domain lists")
    return None

def select_proxy_for_user():
    """Select proxy for user based on PROXY_SELECT method"""
    from CONFIG.config import Config
    import random
    
    configs = get_all_proxy_configs()
    if not configs:
        return None
    
    if len(configs) == 1:
        return configs[0]
    
    # Select method based on PROXY_SELECT
    if hasattr(Config, 'PROXY_SELECT') and Config.PROXY_SELECT == "random":
        return random.choice(configs)
    else:  # default to round_robin
        # Simple round-robin using a global counter
        if not hasattr(select_proxy_for_user, 'counter'):
            select_proxy_for_user.counter = 0
        selected = configs[select_proxy_for_user.counter % len(configs)]
        select_proxy_for_user.counter += 1
        return selected

def add_proxy_to_gallery_dl_config(config: dict, url: str, user_id: int = None) -> dict:
    """Add proxy to gallery-dl config; same logic as add_proxy_to_ytdl_opts: country → file, AUTO → no proxy, domain → proxy"""
    logger.info(f"add_proxy_to_gallery_dl_config called: user_id={user_id}, url={url}")
    
    if is_no_proxy_domain(url):
        logger.info(f"Domain is in NO_PROXY_DOMAINS - skipping proxy for gallery-dl {url}")
        config['extractor'].pop('proxy', None)
        return config
    
    if needs_auto_proxy(url):
        logger.info(f"Domain needs auto-proxy (AUTO_PROXY_DOMAINS or NSFW) - skipping proxy for gallery-dl {url} (auto-proxy not supported for gallery-dl)")
        config['extractor'].pop('proxy', None)
        return config
    
    # Priority 1: User has selected a country from proxy file → use proxy from file
    if user_id:
        try:
            from COMMANDS.proxy_cmd import get_proxy_url_for_user_country
            country_proxy_url, selected_country = get_proxy_url_for_user_country(user_id)
            if country_proxy_url:
                config['extractor']['proxy'] = country_proxy_url
                logger.info(f"Using proxy from file for country {selected_country} (gallery-dl)")
                return config
        except Exception as e:
            logger.warning(f"Error checking country proxy for user {user_id}: {e}")
            pass
    
    # Priority 2: User has proxy enabled but no country (AUTO) → do NOT add proxy to initial request
    if user_id:
        try:
            from COMMANDS.proxy_cmd import is_proxy_enabled
            proxy_enabled = is_proxy_enabled(user_id)
            if proxy_enabled:
                logger.info(f"User {user_id} in AUTO mode (no country) - not adding proxy to gallery-dl initial request")
                return config
        except Exception as e:
            logger.warning(f"Error checking proxy for user {user_id}: {e}")
            pass
    
    # Priority 3: Domain requires specific proxy
    logger.info(f"Checking domain-specific proxy for {url}")
    proxy_config = select_proxy_for_domain(url)
    if proxy_config:
        proxy_url = build_proxy_url(proxy_config)
        if proxy_url:
            config['extractor']['proxy'] = proxy_url
            logger.info(f"Added domain-specific proxy for {url}: [redacted]")
        else:
            # never log the whole config: it holds the proxy password
            logger.warning(f"Failed to build proxy URL from config: {proxy_config.get('type')}://{proxy_config.get('ip')}:{proxy_config.get('port')}")
    else:
        logger.info(f"No domain-specific proxy found for {url}")
    
    return config

def is_cloudflare_error(error_text: str) -> bool:
    """Check if error is related to Cloudflare protection"""
    error_lower = str(error_text).lower()
    cloudflare_indicators = [
        'cloudflare',
        '403',
        'forbidden',
        'anti-bot',
        'challenge',
        'cf-ray',
        'cf-request-id',
        'just a moment',
        'checking your browser'
    ]
    return any(indicator in error_lower for indicator in cloudflare_indicators)


_SPECIFIC_IMPERSONATE_CACHE = None


def available_specific_impersonate_targets(limit: int = 24) -> list:
    """Concrete browser targets ("chrome-152", "safari-18.4", ...) yt-dlp can impersonate now.

    The list used to be hard-coded as "chrome122", "safari17"... yt-dlp parses those
    as unknown clients, so with curl_cffi 0.10+ not one of them was ever available
    and the "specific versions" fallback always stopped after 3 misses (logging that
    curl_cffi was broken). Newest first, browsers interleaved, cached per process.
    """
    global _SPECIFIC_IMPERSONATE_CACHE
    if _SPECIFIC_IMPERSONATE_CACHE is None:
        names = []
        try:
            with yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True}) as ydl:
                targets = [target for target, _ in ydl._get_available_impersonate_targets()]
            per_client = {}
            for target in targets:
                if not target.client or not target.version:
                    continue
                per_client.setdefault(target.client, set()).add(target.version)

            def version_key(version):
                return tuple(int(part) for part in version.replace('-', '.').split('.') if part.isdigit())

            queues = {client: sorted(versions, key=version_key, reverse=True)
                      for client, versions in sorted(per_client.items())}
            while any(queues.values()):
                for client, versions in queues.items():
                    if versions:
                        names.append(f"{client}-{versions.pop(0)}")
        except Exception as e:  # private yt-dlp API: never break the download path
            logger.debug(f"Could not list impersonate targets: {e}")
        _SPECIFIC_IMPERSONATE_CACHE = names
    return list(_SPECIFIC_IMPERSONATE_CACHE[:limit])


def try_with_impersonate_fallback(ytdl_opts: dict, url: str, user_id: int = None, operation_func=None, *args, skip_original_attempt=False, **kwargs):
    """
    Try operation with different impersonate versions in case of Cloudflare 403 error
    
    Args:
        ytdl_opts: yt-dlp options
        url: URL to process
        user_id: User ID
        operation_func: Function to call with ytdl_opts
        *args, **kwargs: Additional arguments for operation_func
    
    Returns:
        Result of operation_func or None if all impersonate versions failed
    """
    if not operation_func:
        return None
    
    # List of impersonate versions to try
    # Start with basic versions that work without curl_cffi (available by default)
    # Then try specific versions if curl_cffi is installed
    basic_versions = [
        'chrome',
        'edge',
        'firefox',
        'safari',
    ]
    
    # Specific versions (require curl_cffi to be installed)
    # Only try these if basic versions fail and we detect curl_cffi availability
    specific_versions = available_specific_impersonate_targets()
    
    # Check if curl_cffi is available (for specific versions)
    curl_cffi_available = False
    curl_cffi_version = None
    curl_cffi_working = False  # Track if curl_cffi actually works (not just installed)
    try:
        import curl_cffi
        curl_cffi_available = True
        try:
            curl_cffi_version = getattr(curl_cffi, '__version__', 'unknown')
        except Exception:
            pass
        
        # Try to check if curl_cffi actually works by checking available browser versions
        try:
            from curl_cffi import Curl
            # Try to create a curl instance to verify it works
            test_curl = Curl()
            curl_cffi_working = True
            test_curl.close()
            
            # Try to check available browser versions (if supported)
            try:
                from curl_cffi import const
                # Check if we can access browser versions
                if hasattr(const, 'BROWSERS') or hasattr(const, 'BrowserType'):
                    logger.debug("curl_cffi browser versions check available")
            except Exception:
                pass
        except Exception as e:
            logger.warning(f"curl_cffi is installed but may not be working properly: {str(e)[:200]}")
            curl_cffi_working = False
        
        if curl_cffi_version:
            if curl_cffi_working:
                logger.info(f"curl_cffi is available (version {curl_cffi_version}), will try specific impersonate versions")
            else:
                logger.warning(f"curl_cffi is installed (version {curl_cffi_version}) but may not be working. Try reinstalling: pip install --upgrade --force-reinstall curl-cffi")
        else:
            if curl_cffi_working:
                logger.info("curl_cffi is available, will try specific impersonate versions")
            else:
                logger.warning("curl_cffi is installed but may not be working. Try reinstalling: pip install --upgrade --force-reinstall curl-cffi")
    except ImportError:
        logger.info("curl_cffi is not available, will only try basic impersonate versions. Install with: pip install curl-cffi")
    
    # Check yt-dlp version for compatibility
    ytdlp_version = None
    try:
        import yt_dlp
        ytdlp_version = getattr(yt_dlp, '__version__', 'unknown')
        if ytdlp_version and ytdlp_version != 'unknown':
            logger.debug(f"yt-dlp version: {ytdlp_version}")
            # Check if version is recent enough (should support curl_cffi)
            try:
                version_parts = ytdlp_version.split('.')
                major = int(version_parts[0]) if version_parts else 0
                minor = int(version_parts[1]) if len(version_parts) > 1 else 0
                if major < 2024 or (major == 2024 and minor < 1):
                    logger.warning(f"yt-dlp version {ytdlp_version} may be too old for proper curl_cffi support. Consider updating: pip install --upgrade --pre yt-dlp")
            except Exception:
                pass
    except Exception:
        pass
    
    # Build list: basic versions first, then specific if curl_cffi is available
    # Note: When curl_cffi is installed, yt-dlp may try to use it for basic versions,
    # but curl_cffi only supports specific versions. We'll try basic versions first,
    # and if they're unavailable, skip to specific versions.
    impersonate_versions = basic_versions.copy()
    if curl_cffi_available:
        impersonate_versions.extend(specific_versions)
        logger.info(f"Will try {len(impersonate_versions)} impersonate versions (including {len(specific_versions)} specific)")
    else:
        logger.info(f"Will try only {len(basic_versions)} basic impersonate versions. Install curl-cffi to enable specific versions: pip install curl-cffi")
    
    # Log first few versions for debugging
    logger.debug(f"First 5 impersonate versions to try: {impersonate_versions[:5]}")
    
    # Try with original options first (skip if we already know it's a Cloudflare error)
    # skip_original_attempt: the caller already ran ytdl_opts unchanged and got
    # a Cloudflare-like error, so do not repeat that identical request.
    if not skip_original_attempt:
        try:
            logger.info(f"Trying {url} with original impersonate settings")
            result = operation_func(ytdl_opts, *args, **kwargs)
            if result is not None:
                return result
        except Exception as e:
            error_text = str(e)
            if not is_cloudflare_error(error_text):
                # Not a Cloudflare error, re-raise
                raise e
            logger.warning(f"Cloudflare error detected with original settings: {error_text[:200]}")
    
    # Track if we've tried basic versions
    basic_versions_tried = False
    basic_versions_all_failed = True
    basic_versions_unavailable = False  # Track if basic versions are unavailable (when curl_cffi is installed)
    
    # Try with different impersonate versions
    unavailable_specific_count = 0  # Track only specific versions
    max_unavailable_before_skip = 3  # Skip remaining if 3+ consecutive specific versions unavailable
    
    for impersonate_version in impersonate_versions:
        # Check if we're moving from basic to specific versions
        is_basic_version = impersonate_version in basic_versions
        if is_basic_version:
            basic_versions_tried = True
            if unavailable_specific_count > 0:
                logger.debug(f"Resetting unavailable_specific_count when trying basic version {impersonate_version}")
            unavailable_specific_count = 0  # Reset counter when trying basic versions
        elif basic_versions_tried and not curl_cffi_available:
            # If basic versions failed and curl_cffi is not available, skip specific versions
            logger.info("Basic impersonate versions failed and curl_cffi is not installed. Skipping specific versions.")
            logger.info("To enable specific impersonate versions, install: pip install curl-cffi")
            break
        elif basic_versions_unavailable and is_basic_version:
            # Skip basic versions if they're unavailable (when curl_cffi is installed)
            logger.debug(f"Skipping basic version {impersonate_version} (unavailable when curl_cffi is installed)")
            continue
        try:
            # Create a deep copy of options to avoid modifying original
            import copy
            current_opts = copy.deepcopy(ytdl_opts)
            
            # Ensure extractor_args structure exists
            if 'extractor_args' not in current_opts:
                current_opts['extractor_args'] = {}
            if 'generic' not in current_opts['extractor_args']:
                current_opts['extractor_args']['generic'] = {}
            
            # Update impersonate version
            current_opts['extractor_args']['generic']['impersonate'] = [impersonate_version]
            
            # Preserve all other extractor_args (youtubetab, etc.)
            original_extractor_args = ytdl_opts.get('extractor_args', {})
            for key, value in original_extractor_args.items():
                if key != 'generic':
                    current_opts['extractor_args'][key] = copy.deepcopy(value)
            
            logger.info(f"Trying {url} with impersonate={impersonate_version}")
            result = operation_func(current_opts, *args, **kwargs)
            
            if result is not None:
                logger.info(f"Success with impersonate={impersonate_version}")
                return result
            else:
                logger.warning(f"Operation returned None with impersonate={impersonate_version}")
                
        except Exception as e:
            error_text = str(e)
            is_basic = impersonate_version in basic_versions
            
            # Check if error indicates impersonate version is not available
            # Note: yt-dlp outputs "none of these impersonate targets are available" to stderr,
            # which may not be in the exception text. For specific versions (chrome122, etc.),
            # if we get Cloudflare error, it's likely the version is unavailable.
            explicit_unavailable = "none of these impersonate targets are available" in error_text.lower()
            
            # A specific version is only "unavailable" if yt-dlp explicitly says so.
            # A plain HTTP 403/Cloudflare challenge means the TARGET site refused
            # this attempt — curl_cffi and the target are fine (they were just
            # verified via _get_available_impersonate_targets), so this must be a
            # retried failure, not "unavailable" evidence.
            is_specific_version = not is_basic and any(char.isdigit() for char in impersonate_version)
            likely_unavailable = False

            # Transport-level errors (SSL/TLS/cert) that NO impersonate version can
            # fix — a browser fingerprint cannot repair a self-signed certificate or a
            # TLS handshake failure. Counting these toward the abort threshold prevents
            # a 120+ version retry storm from a single URL (issue #411, e.g. erome.com).
            _transport_unfixable = is_specific_version and any(
                _marker in error_text.lower() for _marker in (
                    'ssl certificate', 'self-signed', 'self signed',
                    'ssl connect', 'tls connect', 'certificate verify failed',
                    'curl: (35)', 'curl: (60)', 'curl: (77)',
                )
            )

            if explicit_unavailable or likely_unavailable or _transport_unfixable:
                if _transport_unfixable:
                    logger.debug(f"Impersonate version {impersonate_version} hit an impersonate-incapable transport error (SSL/TLS), skipping")
                else:
                    logger.debug(f"Impersonate version {impersonate_version} is not available, skipping")
                
                # If basic version is unavailable and curl_cffi is installed, mark all basic versions as unavailable
                # This is normal: curl_cffi only supports specific versions (chrome122, chrome121, etc.), not basic ones (chrome, edge, etc.)
                if is_basic and curl_cffi_available and explicit_unavailable:
                    basic_versions_unavailable = True
                    logger.info(f"ℹ️ Basic version {impersonate_version} unavailable (this is normal when curl_cffi is installed).")
                    logger.info(f"   curl_cffi only supports specific versions (chrome122, chrome121, etc.), not basic ones (chrome, edge, etc.).")
                    logger.info(f"   Skipping remaining basic versions and trying specific versions instead...")
                    # Skip remaining basic versions and continue to specific versions
                    continue
                
                # Only track unavailable count for specific versions
                if not is_basic:
                    unavailable_specific_count += 1
                    _reason = "impersonate-incapable transport error (SSL/TLS)" if _transport_unfixable else "unavailable"
                    logger.warning(f"⚠️ Specific version {impersonate_version} {_reason} (consecutive failures: {unavailable_specific_count}/{max_unavailable_before_skip})")
                    
                    # If too many consecutive specific versions are unavailable, skip remaining
                    if unavailable_specific_count >= max_unavailable_before_skip:
                        # Calculate remaining specific versions
                        current_idx = impersonate_versions.index(impersonate_version)
                        remaining_specific = [v for v in impersonate_versions[current_idx+1:] if v not in basic_versions]
                        remaining_count = len(remaining_specific)
                        logger.error(f"❌ {unavailable_specific_count} consecutive specific impersonate versions failed ({_reason}). STOPPING and skipping remaining {remaining_count} specific versions.")
                        break
                continue
            else:
                # Reset counter if version is available but failed for other reasons
                if impersonate_version not in basic_versions:
                    if unavailable_specific_count > 0:
                        logger.debug(f"Resetting unavailable_specific_count (version {impersonate_version} is available)")
                    unavailable_specific_count = 0
            
            if not is_cloudflare_error(error_text):
                # Not a Cloudflare error, might be a different issue - log but continue
                logger.debug(f"Non-Cloudflare error with impersonate={impersonate_version}: {error_text[:200]}")
            else:
                logger.warning(f"Cloudflare error with impersonate={impersonate_version}: {error_text[:200]}")
            continue
    
    logger.error(f"All impersonate versions failed for {url}")
    if not curl_cffi_available:
        logger.error("❌ curl_cffi is not installed. This is required for impersonate functionality.")
        logger.error("📦 Install with: pip install curl-cffi")
        logger.error("   Or update yt-dlp: pip install --upgrade --pre 'yt-dlp[default,curl-cffi]'")
    elif curl_cffi_available:
        version_info = f" (version {curl_cffi_version})" if curl_cffi_version else ""
        
        # Check if basic versions were unavailable
        if basic_versions_unavailable:
            logger.error(f"❌ curl_cffi{version_info} is installed, but basic browser versions (chrome, edge, firefox, safari) are unavailable.")
            logger.error("   This usually means curl_cffi was installed incorrectly or is incompatible.")
            logger.error("📦 Try reinstalling:")
            logger.error("   1. pip uninstall curl-cffi")
            logger.error("   2. pip install --upgrade --force-reinstall --no-cache-dir curl-cffi")
            logger.error("   3. Or: pip install --upgrade --pre --force-reinstall curl-cffi")
        
        if unavailable_specific_count >= max_unavailable_before_skip:
            logger.error(f"❌ curl_cffi{version_info} is installed, but specific browser versions are unavailable.")
            logger.error("   This usually means curl_cffi needs to be updated or reinstalled.")
            logger.error("📦 Try updating:")
            logger.error("   pip install --upgrade --pre --force-reinstall curl-cffi")
            logger.error("   Or: pip install --upgrade --pre 'yt-dlp[default,curl-cffi]'")
        else:
            logger.warning(f"⚠️ curl_cffi{version_info} is installed, but all impersonate versions failed.")
            logger.warning("   This may indicate that Cloudflare protection is too strong for this site.")
            logger.warning("   Or curl_cffi may need to be reinstalled:")
            logger.warning("   pip install --upgrade --force-reinstall curl-cffi")
    return None