# Limits Configuration

class LimitsConfig(object):
    #######################################################
    # Limits and restrictions
    TURN_OFF_LIMITS_FOR_ADMINS = True
    #######################################################
    MAX_FILE_SIZE_GB = 8  # GiB
    # Total size of all files of one user's parallel downloads (groups: x GROUP_MULTIPLIER); 0 = no limit
    MAX_USER_DISK_GB = 16  # GiB
    # Download timeout in seconds (2 hours = 7200 seconds)
    DOWNLOAD_TIMEOUT = 7200 # in seconds
    # No raw media progress (or metadata completion) for ten minutes.
    # Independent watchdog at cooperative yt-dlp checkpoints; 0 disables idle protection.
    # Applies to regular video attempts, including admins (overall duration still admin-exempt).
    DOWNLOAD_NO_PROGRESS_TIMEOUT = 600
    # Maximum concurrent single-URL downloads per user (playlists/multi-URL: always 1)
    MAX_CONCURRENT_DOWNLOADS = 3
    MAX_SUB_QUALITY = 720 # 720p
    MAX_SUB_DURATION = 5400 # in seconds
    MAX_SUB_SIZE = 500 # in MB      
    # Per-request limits for regular users (groups: x GROUP_COUNT_MULTIPLIER, admins: none)
    MAX_PLAYLIST_COUNT = 10
    MAX_TIKTOK_COUNT = 100
    # Max number of media files to download/send for /img
    MAX_IMG_FILES = 250
    #######################################################
    # Daily quotas per user (successfully delivered items, cached reposts included),
    # reset at 00:00 server local time, persisted on disk. Admins and groups are exempt.
    DAILY_VIDEO_LIMIT = 100   # videos and audio; 0 = no quota
    DAILY_IMAGE_LIMIT = 250   # images (/img, gallery-dl); 0 = no quota
    DAILY_QUOTA_COUNT_CACHED = True  # count reposts from the cache as well
    # Max single video duration in seconds for yt-dlp downloads (default 12 hours)
    MAX_VIDEO_DURATION = 43200
    #######################################################
    # Image download timeouts (in seconds)
    # Maximum wait time for one range (30 minutes) - for large videos
    # Increase this if you have very large video files that take longer to download
    MAX_IMG_RANGE_WAIT_TIME = 1800  # 30 minutes
    
    # Maximum total wait time (4 hours) - for very large collections
    # Increase this if you download very large Instagram accounts with thousands of posts
    MAX_IMG_TOTAL_WAIT_TIME = 14400  # 4 hours
    
    # Maximum inactivity time (5 minutes) - if no new files found
    # If no new files are found for this time, download stops (prevents infinite waiting)
    MAX_IMG_INACTIVITY_TIME = 300  # 5 minutes
    
    # Example configurations for different scenarios:
    # For fast internet and small files: MAX_IMG_RANGE_WAIT_TIME = 600 (10 min), MAX_IMG_TOTAL_WAIT_TIME = 3600 (1 hour)
    # For slow internet and large files: MAX_IMG_RANGE_WAIT_TIME = 3600 (1 hour), MAX_IMG_TOTAL_WAIT_TIME = 28800 (8 hours)
    # For very large accounts: MAX_IMG_TOTAL_WAIT_TIME = 43200 (12 hours)
    ENABLE_LIVE_STREAM_BLOCKING = False
    SPLIT_LIVE_STREAM_BY_HOURS = 1
    MAX_LIVE_STREAM_DURATION = 36000 # 10 hours
    #######################################################
    # Animation and HTTP connection limits (prevents hanging)
    #######################################################
    # Maximum animation duration (4 hours) - after this time animation is forcefully stopped
    MAX_ANIMATION_DURATION = 14400  # 4 hours
    
    # Maximum HTTP connection lifetime (4 hours) - connections are forcefully closed after this time
    MAX_HTTP_CONNECTION_LIFETIME = 14400  # 4 hours
    
    # HTTP session timeout for individual requests 
    HTTP_REQUEST_TIMEOUT = 60  # 60 seconds
    
    # Upload to Telegram configuration
    # Max simultaneous upload operations (prevents session saturation)
    # Dynamically computed in detect_system_resources() — do not hardcode
    MAX_CONCURRENT_UPLOADS = None  # resolved at runtime
    # Hard timeout per upload in seconds (10 min — generous for most uploads;
    # after bytes are sent, Telegram response should come within seconds)
    UPLOAD_TIMEOUT_SECONDS = 1200
    # Shorter timeout for non-critical uploads (log channels, forwarding)
    UPLOAD_TIMEOUT_LOG_SECONDS = 120
    # yt-dlp socket timeout in seconds (prevents hanging on unresponsive servers)
    YTDLP_SOCKET_TIMEOUT = 60

    @staticmethod
    def detect_system_resources():
        """Detect system resources and return recommended worker counts."""
        import os
        try:
            cpu_count = os.cpu_count() or 2
        except Exception:
            cpu_count = 2

        bg_workers = min(cpu_count * 5, 48)
        max_uploads = min(cpu_count, 8)
        # Accepted-but-waiting heavy jobs stay small: with *10 up to 180 jobs
        # queued silently behind busy workers and the bot looked dead.
        inflight = bg_workers * 3
        # Menus/settings/callbacks: cheap, but must never wait for downloads
        light_workers = max(16, min(cpu_count * 8, 64))

        return {
            'bg_workers': bg_workers,
            'max_uploads': max_uploads,
            'inflight': inflight,
            'light_workers': light_workers,
            'cpu_count': cpu_count,
        }

    @classmethod
    def _resolve_dynamic_limits(cls):
        if cls.MAX_CONCURRENT_UPLOADS is None:
            res = cls.detect_system_resources()
            cls.MAX_CONCURRENT_UPLOADS = res['max_uploads']

    #######################################################
    # ChannelGuard (subscribe channel admin-log scanner)
    #######################################################
    # Scheduled run times for ChannelGuard in local server time (HH:MM, 24h).
    # Default: twice a day at 00:05 and 12:05.
    CHANNEL_GUARD_SCHEDULE_TIMES = ("00:05", "12:05")
    # Fallback interval (seconds) if schedule is empty/invalid.
    # The first scan should NOT run immediately after restart.
    CHANNEL_GUARD_SCAN_INTERVAL = 43200  # 12 hours
    #######################################################
    # Cookie cache configuration
    #######################################################
    # Cookie cache duration in seconds (30 seconds for quick operations)
    COOKIE_CACHE_DURATION = 30
    # Maximum cookie cache lifetime in seconds (2 hours) - forced deactivation
    COOKIE_CACHE_MAX_LIFETIME = 7200  # 2 hours
    # Cookie cache timeout for individual requests in seconds
    COOKIE_CACHE_REQUEST_TIMEOUT = 60  # 60 seconds
    
    # YouTube cookie retry limits per user
    # Maximum number of YouTube cookie retry attempts per user per hour
    YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR = 8  # 8 attempts per hour per user
    # Time window for retry limit in seconds (1 hour)
    YOUTUBE_COOKIE_RETRY_WINDOW = 3600  # 1 hour
    
    #######################################################
    # Rate limiting configuration for URLs
    #######################################################
    # Maximum URLs per minute
    RATE_LIMIT_PER_MINUTE = 5
    # Maximum URLs per hour
    RATE_LIMIT_PER_HOUR = 60
    # Maximum URLs per day
    RATE_LIMIT_PER_DAY = 1000
    # Cooldown durations in seconds
    RATE_LIMIT_COOLDOWN_MINUTE = 300  # 5 minutes
    RATE_LIMIT_COOLDOWN_HOUR = 3600   # 1 hour
    RATE_LIMIT_COOLDOWN_DAY = 86400   # 1 day
    #######################################################
    # Command spam protection
    #######################################################
    # Maximum commands per minute
    COMMAND_LIMIT_PER_MINUTE = 20
    # Initial cooldown for command spam (in seconds)
    COMMAND_COOLDOWN_INITIAL = 60  # 1 minute
    # Cooldown multiplier for repeated violations (exponential backoff)
    COMMAND_COOLDOWN_MULTIPLIER = 2
    #######################################################
    # Group multipliers (applied in groups/channels) - except quality
    GROUP_MULTIPLIER = 2  # max file size
    GROUP_COUNT_MULTIPLIER = 10  # URLs per message, playlist / TikTok / image counts
    #######################################################
    # Multiple URLs in one message limits (for non-Always Ask mode)
    # Maximum number of URLs per message for regular users
    MAX_MULTI_URL_LIMIT = 10
    # For groups, the limit is MAX_MULTI_URL_LIMIT * GROUP_COUNT_MULTIPLIER (100)
    # Admins have no limit (0 means unlimited)
    #######################################################
    NSFW_STAR_COST = 1
    #######################################################
    # Subtitle burn-in (hard embed) star costs by quality
    # Only applies to MP4/AVC1 (hard burn via ffmpeg)
    # MKV/AV1/VP9 soft embed is free (no CPU cost)
    SUB_BURN_STAR_COSTS = {
        144: 1,
        240: 2,
        360: 3,
        480: 4,
        720: 5,
        1080: 10,
        1440: 15,
        2160: 20,
        4320: 40,
    }

    @staticmethod
    def get_sub_burn_star_cost(height: int) -> int:
        """Return star cost for subtitle hard-burn at given resolution height.
        Returns the cost for the closest quality <= height from SUB_BURN_STAR_COSTS.
        """
        if height <= 0:
            return 1
        best = 1
        for q, cost in LimitsConfig.SUB_BURN_STAR_COSTS.items():
            if q <= height:
                best = cost
        return best
    #######################################################
    # Anti-bot protection limits
    #######################################################
    # Включить/выключить защиту от ботов
    ANTI_BOT_PROTECTION_ENABLED = True
    # Защита от повторяющихся ссылок
    # Проверка 1: Максимальное количество одинаковых ссылок в течение периода
    ANTI_BOT_DUPLICATE_URL_LIMIT = 20 # 20 одинаковых ссылок
    # Период для проверки повторяющихся ссылок (в секундах)
    ANTI_BOT_DUPLICATE_URL_WINDOW = 3600  # 1 час
    
    # Проверка 2: Защита от отправки по таймеру (одинаковый интервал между сообщениями)
    # Период для проверки таймера (в секундах)
    ANTI_BOT_TIMER_INTERVAL_WINDOW = 3600  # 1 час
    # Погрешность для определения одинакового интервала (в секундах)
    ANTI_BOT_TIMER_INTERVAL_TOLERANCE = 3  # 3 секунды погрешности
    # Минимальное количество сообщений с одинаковым интервалом для блокировки
    ANTI_BOT_TIMER_INTERVAL_MIN_COUNT = 15  # минимум 15 сообщений с одинаковым интервалом
    # Минимальный интервал между сообщениями для проверки таймера (в секундах)
    # Используется для избежания ложных срабатываний на быстрый перебор команд
    ANTI_BOT_TIMER_INTERVAL_MIN_INTERVAL = 60  # 1 минута
    
    # Защита от повторяющихся команд
    # Максимальное количество одинаковых команд в течение периода
    ANTI_BOT_DUPLICATE_COMMAND_LIMIT = 50  # 50 одинаковых команд
    # Период для проверки повторяющихся команд (в секундах)
    ANTI_BOT_DUPLICATE_COMMAND_WINDOW = 300  # 5 минут
    
    # Защита от активности 24/7 (не спят) 
    # Окно для проверки активности (в секундах)
    ANTI_BOT_24H_WINDOW = 86400  # 24 часа (24 * 3600)
    # Частота активных часов в окне проверки
    # 24 = активность в каждый из 24 часов (каждый час минимум 1 активность)
    # 12 = активность в каждые 2 часа (12 из 24 часов, т.е. каждые 2 часа минимум 1 активность)
    # 48 = активность в каждый час минимум 2 раза (каждый час минимум 2 активности)
    ANTI_BOT_24H_ACTIVITY_FREQUENCY = 24  # частота активных часов
    
    # Дополнительные защиты от ботов
    # Защита от флуда (слишком быстрые сообщения)
    # Максимальное количество сообщений в секунду
    ANTI_BOT_FLOOD_MESSAGES_PER_SECOND = 5  # 5 сообщений в секунду
    # Период для проверки флуда (в секундах) - проверяем каждую секунду в течение этого периода
    ANTI_BOT_FLOOD_WINDOW = 10  # 10 секунд
    
    # Защита от повторяющихся одинаковых сообщений (любой текст)
    # Максимальное количество одинаковых сообщений в течение периода
    ANTI_BOT_DUPLICATE_MESSAGE_LIMIT = 50  # 50 одинаковых сообщений
    # Период для проверки повторяющихся сообщений (в секундах)
    ANTI_BOT_DUPLICATE_MESSAGE_WINDOW = 300  # 5 минут
    
    # Защита от подозрительных паттернов
    # Блокировать сообщения, состоящие только из цифр
    ANTI_BOT_BLOCK_NUMBERS_ONLY = True
    # Блокировать сообщения, состоящие только из спецсимволов
    ANTI_BOT_BLOCK_SPECIAL_ONLY = True
    # Минимальная длина сообщения для проверки паттернов
    ANTI_BOT_PATTERN_MIN_LENGTH = 10
    
    #######################################################
    # Proxy retry limits
    #######################################################
    # Максимальное количество прокси, перебираемых в рамках одной страны
    # при обработке одной задачи скачивания (один URL)
    MAX_PROXIES_PER_COUNTRY = 3
    # Максимальное суммарное количество прокси, перебираемых по всем странам
    # из ошибки YouTube для одной задачи скачивания
    MAX_PROXIES_PER_TASK = 12
    # AUTO_PROXY limits: try all proxies in random order for problematic domains
    AUTO_PROXY_MAX_TIME = 300      # 5 minutes total
    AUTO_PROXY_MAX_ATTEMPTS = 100  # max proxy attempts
    AUTO_PROXY_CACHE_TTL = 300     # cache working proxy for 5 minutes