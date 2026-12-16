# Domains Configuration

class DomainsConfig(object):
    #######################################################
    # Restricted content site lists
    #######################################################
    BLACK_LIST = [
        # DRM / платные стриминги
        'netflix.com',
        'primevideo.com',
        'disneyplus.com',
        'apple.com',
        'hbomax.com',
        'hulu.com',
        'paramountplus.com',
        'peacocktv.com',
        'ivi.ru',
        'okko.tv',
        'amediateka.ru',
        'start.ru',
        'megogo.net',
        'megogo.ru',

        # Мессенджеры / закрытые соцсети
        'whatsapp.com',
        'web.whatsapp.com',
        'telegram.org',
        't.me',
        'viber.com',
        'wechat.com',
        'line.me',

        # Банки и госуслуги
        'sberbank.ru',
        'online.sberbank.ru',
        'tinkoff.ru',
        'alfabank.ru',
        'gosuslugi.ru',
        'raiffeisen.ru',
        'pochtabank.ru',

        # Динамические/платформенные (не медиа)
        'canva.com',
        'figma.com',
        'miro.com',
        'prezi.com',

        # Маркетплейсы
        'wildberries.ru',
        'ozon.ru',
        #'yandex.ru',
        'market.yandex.ru',
        'lamoda.ru',
        'dns-shop.ru',
        'citilink.ru',

        # Новостники/медиа с закрытым CDN
        'rbc.ru',
        'tass.ru',
        'iz.ru',
        'ria.ru',

        # NSFW private/закрытый контент
        'onlyfans.com',
        'fansly.com',
        'fanvue.com',
        #'manyvids.com',
        #'boosty.to',

        # Нерелевантный контент
        'stackoverflow.com',
        'stackexchange.com',
        'github.com',
        'wikipedia.org',
        'habr.com',
        'hh.ru',
        'avito.ru',
        'youla.ru',
        'drive2.ru'
    ]

    # Raw CDN / media-segment domains that are not downloadable video pages.
    # Users sometimes paste these from DevTools (HLS playlists, range fragments,
    # thumbnails). They are temporary, expire within hours, and cannot be
    # processed by ffmpeg as a single video (issue #388).
    CDN_REJECT_DOMAINS = [
        'vimeocdn.com',        # Vimeo CDN: vod-adaptive-ak., skyfire., i.
        'akamaized.net',       # generic Akamai HLS/DASH CDN
        'fastly.net',          # generic Fastly CDN
        'cloudfront.net',      # generic CloudFront CDN
        'googlevideo.com',     # YouTube media server (raw fragments)
        'ytimg.com',           # YouTube thumbnails
    ]
    # Domains confirmed unsupported by BOTH yt-dlp (generic extractor fails on
    # the non-standard player/anti-bot page) and gallery-dl (no extractor).
    # Every attempt burns a full extraction roundtrip only to echo a raw error
    # at the user (issue #523: videos.noonedu.com, 10-13 cases/day for 4+ days).
    # The guard in url_extractor answers with a short human-readable message
    # instead. Remove a domain if a future yt-dlp/gallery-dl release supports it.
    KNOWN_UNSUPPORTED_DOMAINS = [
        'noonedu.com',        # issue #523: Persian educational video site
    ]
    #BLACK_LIST = ["pornhub", "phncdn.com", "xvideos", "xhcdn.com", "xhamster"]
    # Paths to domain and keyword lists
    PORN_DOMAINS_FILE = "TXT/porn_domains.txt"
    PORN_KEYWORDS_FILE = "TXT/porn_keywords.txt"
    SUPPORTED_SITES_FILE = "TXT/supported_sites.txt"
    #CLEAN_QUERY = "normalized_sites.txt"
    
    # Script for updating porn lists
    UPDATE_PORN_SCRIPT_PATH = "./script.sh"
    
    # --- Whitelist of keywords that are not considered porn ---
    WHITE_KEYWORDS = [
        'dilf_minseok',
        'a55',
        'Hassas',
        'assasinate', 'assasinated', 'assassinate', 'assassinated', 'assassination'
    ]
    YTDLP_ONLY_DOMAINS = [
        # Video platforms that should only use yt-dlp (no gallery-dl fallback)
        'youtube.com', 'youtu.be', 'm.youtube.com', 'www.youtube.com',
        'music.youtube.com', 'gaming.youtube.com'
    ]
    GALLERYDL_ONLY_DOMAINS = [
        # Imageboards / archives / art communities largely covered by gallery-dl
        '2ch.su', '35photo.pro', 'behoimi.org', '4archive.org', '8chan.moe',
        'comics.8muses.com', 'agn.ph', 'arca.live', 'architizer.com', 'aryion.com',
        'catbox.moe', 'civitai.com', 'danke-fuers-lesen.de', 'desktopography.net',
        'e-hentai.org', 'exhentai.org', 'everia.club', 'fapello.com', 'furry34.com',
        'gelbooru.com', 'girlswithmuscle.com', 'itaku.ee', 'kemono.cr', 'kemono.party',
        'coomer.party', 'leakgallery.com', 'myportfolio.com', 'nekohouse.su',
        'nhentai.net', 'photovogue.com', 'pixeltabel.com', 'weasyl.com', 'wikifeet.com',
        'xasiat.com', 'wallhaven.cc'
    ]

    GALLERYDL_ONLY_PATH = [
        # Imageboards / archives / art communities largely covered by gallery-dl
        'vk.com/wall-',
        'vk.com/album-',
        'instagram.com/p/',
    ]

    GALLERYDL_FALLBACK_DOMAINS = [
        # Domains where --simulate/--get-urls are known to fail or timeout;
        # Instagram was here but caused 0/0 downloads - now we try _get_instagram_media_count
    ]

    # --- Whitelist of domains that are not considered porn ---
    WHITELIST = [
        'www.linkedin.com',
        'linkedin.com',
        'boozallen.com',
        'www.boozallen.com',
        'm.ok.ru',
        'ok.ru',
        'shazam.com',
        'rutube.ru',
        'soundcloud.com',
        'a-tushar-82q-fef07c6bf20a.herokuapp.com', 'file-to-link-632f24ac9728.herokuapp.com',
        'bilibili.com', 'dailymotion.com', 'sky.com', 'xbox.com', 'youtube.com', 'youtu.be', '1tv.ru', 'x.ai',
        'twitch.tv', 'vimeo.com', 'facebook.com', 'tiktok.com', 'instagram.com', 'fb.com', 'ig.me',
        'ahm7tech.vercel.app', 'vz-db5b8c20-711.b-cdn.net', 'b-cdn.net'
        # Other secure domains can be added
    ]


    # --- Greylist of domains excluded only from domain list check but still checked for keywords ---
    GREYLIST = [
        'snapchat.com',
        'reddit.com',
        'vkvideo.ru', 'vkontakte.ru', 'vk.com',
        'twitter.com', 'x.com', 't.co'
        #'twimg.com', 'video.twimg.com'
        # Add domains here that should be excluded from porn_domains.txt check
        # but still checked against porn_keywords.txt
    ]

    NO_COOKIE_DOMAINS = [
        'dailymotion.com'
        # Other secure domains can be added
    ]
    
    NO_PROXY_DOMAINS = [
        #'pornhub.com', 'pornhub.org',
        #'cn.pornhub.com', 'de.pornhub.org',
        #'es.pornhub.com', 'fr.pornhub.com',
        #'it.pornhub.com', 'rt.pornhub.com', 'rt.pornhub.org',
    ]

    # Domains that must NOT be routed through the per-task Cloudflare WARP
    # tunnel — downloaded directly with the server's own IP. Use for sites
    # that serve anti-bot "challenge" pages to Cloudflare WARP egress IPs
    # (VK: vk.com/challenge.html). Subdomains are matched automatically
    # (m.vk.com, sun9-56.userapi.com, ...).
    NO_WARP_DOMAINS = [
        'vk.com', 'vk.ru', 'vkontakte.ru',
        'userapi.com', 'vk-cdn.net', 'mycdn.me',
        'vkvideo.ru', 'vkvideo.com',
    ]
    
    AUTO_PROXY_DOMAINS = [
        #'pornhub.com', 'pornhub.org',
        #'cn.pornhub.com', 'de.pornhub.org',
        #'es.pornhub.com', 'fr.pornhub.com',
        #'it.pornhub.com', 'rt.pornhub.com', 'rt.pornhub.org',
    ]
    
    PROXY_1_DOMAINS = [
        #'pornhub.com', 'pornhub.org'
        # Other secure domains can be added
    ]
    
    PROXY_2_DOMAINS = [
        #'instagram.com', 'ig.me'
        # Other secure domains can be added
    ]
    
    PROXY_ALL_NSFW = False
    
    # Domains that don't work well with match_filter (messages.STREAM_messages.STREAM_DURATION_MSG.format(duration=duration)_MSG.format(messages.STREAM_DURATION_MSG.format(duration=duration)=messages.STREAM_DURATION_MSG.format(duration=duration))/live detection issues)
    NO_FILTER_DOMAINS = [
        'bashlinker.alenwalak.workers.dev',
        'cdn.indexer.eu.org',
        'a-tushar-82q-fef07c6bf20a.herokuapp.com',
        'file-to-link-632f24ac9728.herokuapp.com'
        # Add other domains that have issues with messages.STREAM_messages.STREAM_DURATION_MSG.format(duration=duration)_MSG.format(messages.STREAM_DURATION_MSG.format(duration=duration)=messages.STREAM_DURATION_MSG.format(duration=duration))/live detection
    ]

    # TikTok Domain List
    TIKTOK_DOMAINS = [
        'tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com',
        'www.tiktok.com', 'm.tiktok.com', 'tiktokv.com',
        'www.tiktokv.com', 'tiktok.ru', 'www.tiktok.ru'
    ]
    # Added CLEAN_QUERY array for domains where query and fragment can be safely cleared
    CLEAN_QUERY = [
        #'vk.com', 'vkvideo.ru', 'vkontakte.ru',
        'tiktok.com', 'vimeo.com', 'twitch.tv',
        'instagram.com', 'ig.me', 'dailymotion.com',
        'twitter.com', 'x.com',
        'ok.ru', 'mail.ru', 'my.mail.ru',
        'rutube.ru', 'youku.com', 'bilibili.com',
        'tv.kakao.com', 'tudou.com', 'coub.com',
        'fb.watch', '9gag.com', 'streamable.com',
        'veoh.com', 'archive.org', 'ted.com',
        'mediasetplay.mediaset.it', 'ndr.de', 'zdf.de', 'arte.tv',
        'video.yandex.ru', 'video.sibnet.ru', 'pladform.ru', 'pikabu.ru',
        'redtube.com', 'youporn.com', 'xhamster.com',
        'spankbang.com', 'xnxx.com', 'xvideos.com',
        'bitchute.com', 'rumble.com', 'peertube.tv',
        'aparat.com', 'nicovideo.jp',
        'disk.yandex.net', 'streaming.disk.yandex.net',
        # Add here other domains where query and fragment are not needed for video uniqueness
    ]

    # Piped frontend domain for opening YouTube links as a WebApp
    PIPED_DOMAIN = "poketube.fun"
    #######################################################