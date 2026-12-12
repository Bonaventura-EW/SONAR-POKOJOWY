"""
OLX Scraper - pobiera wszystkie oferty pokoi w Lublinie
Obsługuje paginację (wszystkie strony), opóźnienia anti-block
WERSJA 2.0: Równoległe pobieranie szczegółów (ThreadPoolExecutor)
"""

import os
import requests
from curl_cffi import requests as cffi_requests
from bs4 import BeautifulSoup
import time
import random
import re
import json
import pytz
from datetime import datetime, timedelta
from typing import List, Dict, Optional
from urllib.parse import urljoin, urlparse, parse_qs
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

from address_parser_data import LUBLIN_DISTRICTS

# OLX potrafi zlokalizować ogłoszenie w dzielnicy Lublina jako osobnej
# "miejscowości" (np. city="Szerokie"). Filtr profili musi je przepuszczać,
# inaczej oferta znika ze scanu i jej cena nigdy się nie aktualizuje.
LUBLIN_CITY_NAMES = {'lublin'} | {d.lower() for d in LUBLIN_DISTRICTS}

# === DATA ODŚWIEŻENIA Z KARTY LISTINGU (2026-09-07) ===
# Karta ogłoszenia niesie w `data-testid="location-date"` albo datę wystawienia
# ("Lublin - 05 września 2026"), albo datę PODBICIA ("Odświeżono dnia 06
# września 2026" / "Odświeżono dzisiaj o 07:23"). To JEDYNE źródło bumpów dla
# ogłoszeń prywatnych — API v1 (`last_refresh_time`) odpytujemy wyłącznie przy
# skanie profili firmowych, więc do 07.09.2026 odświeżenia znało tylko 109 z 802
# aktywnych ofert. Strony listingu i tak pobieramy, więc to źródło kosztuje 0
# dodatkowych requestów (sonda: 70 ze 100 kart niosło datę odświeżenia).
PL_TZ = pytz.timezone('Europe/Warsaw')

PL_MONTHS = {
    'stycznia': 1, 'lutego': 2, 'marca': 3, 'kwietnia': 4, 'maja': 5, 'czerwca': 6,
    'lipca': 7, 'sierpnia': 8, 'września': 9, 'października': 10,
    'listopada': 11, 'grudnia': 12,
}

_CARD_REFRESH_TODAY = re.compile(r'odświeżono\s+(?:dzisiaj|dziś)\s+o\s+(\d{1,2}):(\d{2})', re.IGNORECASE)
_CARD_REFRESH_YESTERDAY = re.compile(r'odświeżono\s+wczoraj\s+o\s+(\d{1,2}):(\d{2})', re.IGNORECASE)
_CARD_REFRESH_DATE = re.compile(
    r'odświeżono\s+dnia\s+(\d{1,2})\s+([^\W\d_]+)\s+(\d{4})', re.IGNORECASE)


def parse_listing_refresh(text: str, now: datetime = None) -> str:
    """Data podbicia z tekstu karty listingu → ISO (strefa Europe/Warsaw).

    Zwraca '' dla kart BEZ odświeżenia (sama data wystawienia) — brak "Odświeżono"
    znaczy, że oferty nikt nie podbijał, a nie że nie znamy daty.

    Karta z poprzedniej doby podaje samą datę, bez godziny. Przyjmujemy wtedy
    KONIEC tamtej doby (23:59), bo taki wpis widzimy dopiero, gdy bump wypadł
    po ostatnim skanie dnia (skany: 8:00/15:00/21:00) — czyli realnie wieczorem.
    Przyjęcie północy gasiłoby oznaczenie „odświeżona w ostatnich 24h" jeszcze
    zanim minie doba od podbicia. Bump z godziną łapiemy dokładnie tego samego
    dnia, a `_track_refresh` nie nadpisuje daty w obrębie doby, więc dokładny
    znacznik nigdy nie zostanie zastąpiony tym przybliżeniem.
    """
    if not text:
        return ''
    now = now or datetime.now(PL_TZ)

    m = _CARD_REFRESH_TODAY.search(text)
    if m:
        return _iso_at(now, int(m.group(1)), int(m.group(2)))

    m = _CARD_REFRESH_YESTERDAY.search(text)
    if m:
        return _iso_at(now - timedelta(days=1), int(m.group(1)), int(m.group(2)))

    m = _CARD_REFRESH_DATE.search(text)
    if m:
        month = PL_MONTHS.get(m.group(2).lower())
        if not month:
            return ''
        try:
            day_naive = datetime(int(m.group(3)), month, int(m.group(1)), 23, 59)
        except ValueError:
            return ''
        return PL_TZ.localize(day_naive).isoformat()

    return ''


def _iso_at(day: datetime, hour: int, minute: int) -> str:
    """ISO dla godziny HH:MM w dniu `day` (strefa PL)."""
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return ''
    naive = datetime(day.year, day.month, day.day, hour, minute)
    return PL_TZ.localize(naive).isoformat()


# === IMPERSONACJA TLS (2026-08-11) ===
# WAF OLX (AWS CloudFront) tnie po TLS fingerprincie (JA3), nie po IP:
# pythonowy requests → 403 "Request blocked", fingerprint Chrome
# (curl_cffi chrome120/124/131 ORAZ prawdziwy headless Chromium) → connection
# reset, safari17_0 → 200 z tego samego datacenter IP. Dlatego wszystkie
# requesty do OLX idą przez curl_cffi z impersonacją Safari.
# NIE zmieniaj na chrome* — empirycznie blokowane (2026-08-11).
IMPERSONATE = 'safari17_0'

# Wyjątki sieciowe: curl_cffi ma własną hierarchię (NIE dziedziczy po
# requests.RequestException). Łap obie — część kodu (bs4/json helpers)
# nadal może rzucić requests.RequestException.
NETWORK_EXCEPTIONS = (requests.RequestException, cffi_requests.exceptions.RequestException)

class OLXScraper:
    BASE_URL = "https://www.olx.pl/nieruchomosci/stancje-pokoje/lublin/"
    
    # UA MUSI być spójny z impersonacją TLS (IMPERSONATE = safari17_0).
    # Nagłówek Chrome + TLS Safari = niespójność, którą WAF może wyłapać.
    HEADERS = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'pl,en-US;q=0.7,en;q=0.3',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1'
    }

    @staticmethod
    def make_olx_session() -> 'cffi_requests.Session':
        """
        Jedno źródło prawdy dla sesji HTTP do OLX — curl_cffi z impersonacją
        TLS Safari (patrz komentarz przy IMPERSONATE). Używane przez scraper,
        weryfikację nieaktywnych (main.py) i favorites_tracker.

        verify: w GitHub Actions ruch idzie bezpośrednio (default True);
        CURL_CA_BUNDLE/REQUESTS_CA_BUNDLE pozwala podać własne CA
        (np. środowiska za MITM-proxy).
        """
        ca = os.environ.get('CURL_CA_BUNDLE') or os.environ.get('REQUESTS_CA_BUNDLE')
        session = cffi_requests.Session(impersonate=IMPERSONATE, verify=ca if ca else True)
        session.headers.update(OLXScraper.HEADERS)
        return session

    def __init__(self, delay_range: tuple = (2, 4), max_workers: int = 5, existing_offers: dict = None):
        """
        Args:
            delay_range: Zakres opóźnień między requestami (min, max) w sekundach
                         UWAGA: to delay PER-THREAD, nie globalny. Każdy wątek niezależnie
                         odczekuje swój delay między swoimi requestami.
            max_workers: Liczba równoległych wątków dla pobierania szczegółów
            existing_offers: Słownik istniejących ofert {id: {'price': X, ...}} do inteligentnego pomijania
        """
        self.delay_min, self.delay_max = delay_range
        self.max_workers = max_workers
        self.session = self.make_olx_session()
        
        # Per-thread rate limiter (KAŻDY WĄTEK MA SWÓJ LICZNIK)
        # Wcześniej globalny self._lock + self._last_request_time powodował, że
        # 5 wątków czekało sekwencyjnie w kolejce na delay - efektywnie 1 wątek.
        # Teraz każdy wątek czeka tylko na SWÓJ ostatni request, więc 10 wątków
        # robi 10× więcej requestów/s niż 1 wątek (ograniczone tylko siecią/serwerem).
        self._thread_local = threading.local()
        # Globalny "soft cap" jako zabezpieczenie przed CF - max QPS dla CAŁEGO scrapera
        self._global_lock = threading.Lock()
        self._global_last_request = 0
        self._global_min_interval = 0.05  # 20 req/s górny limit (CF zwykle limituje przy 30+)
        
        # Inteligentne pomijanie - istniejące oferty
        self.existing_offers = existing_offers or {}

        # Sygnał "paginacja urwana" — ustawiany gdy pętla stron kończy się
        # PRZEDWCZEŚNIE (pusta strona / błąd pobrania) zamiast naturalnym
        # końcem listingu. OLX przy soft-blocku zwraca HTTP 200 z pustą listą,
        # więc bez tej flagi częściowy scrape wygląda jak "rynek się skurczył".
        self.pagination_truncated = False
        self.pages_scraped = 0
        
        # Statystyki pomijania
        self.stats = {
            'skipped_same_price': 0,
            'fetched_new': 0,
            'fetched_price_changed': 0,
            'fetched_stale_address': 0
        }

        # Detekcja płatnych wyróżnień (patrz _is_promoted_href). Liczniki są
        # narastające dla całego scrape'u — `attributed` = ile kafelków niosło
        # w ogóle parametr `search_reason`. attributed == 0 przy niepustym
        # listingu znaczy, że OLX zmienił format atrybucji i metryka
        # promowanych po cichu spadłaby do zera.
        self.promoted_stats = {'promoted': 0, 'attributed': 0, 'cards': 0}
    
    @staticmethod
    def _listing_title_changed(existing: dict, offer: dict) -> bool:
        """Czy tytuł ogłoszenia zmienił się od ostatniego scanu?

        FIX 2026-08-18 (audyt markerów, klasa E): przy niezmienionej cenie scraper
        pomijał pobranie szczegółów, więc oferta z PRZEPISANYM tytułem (wynajmujący
        podmienia mieszkanie w tym samym ogłoszeniu) dostawała nowy tytuł z listingu,
        ale adres zostawał ze starego mieszkania — marker wisiał kilka km od prawdy
        (ID1bybLl: tytuł "Wyżynna", marker "Krasińskiego"; ID1bv47Y: tytuł
        "Leszyteckiego 5", marker "Jana Sawy").

        Porównanie odporne na szum OLX: wielkość liter, wielokrotne spacje oraz
        doklejone na końcu "Lublin" (og:title ze strony oferty ma miasto, tytuł
        z listingu nie — bez tego KAŻDA oferta byłaby pobierana co scan).
        """
        def norm(t):
            t = ' '.join((t or '').lower().split())
            return re.sub(r'[\s,–-]*lublin$', '', t).strip()

        old, new = norm(existing.get('title')), norm(offer.get('title'))
        return bool(old) and bool(new) and old != new

    # ROTACYJNE ODŚWIEŻANIE OPISÓW — ile ofert na skan i od jakiego wieku odczytu.
    # Koszt ZMIERZONY na produkcji (07.09.2026): +47 s na skan przy budżecie 40,
    # czyli ~1,2 s na ofertę — każdy wątek odczekuje swoje 2–4 s między requestami,
    # więc 10 wątków nie skraca tego 10×. Cały skan: 95 → 150 s.
    # Kolejka posuwa się o ~31 pozycji na skan (część awansowanych i tak jest
    # pobierana z innego powodu), więc ~500 nieprecyzyjnych ofert to ~16 skanów
    # ≈ 5 dni przy cronie 3×/dobę. Podnosząc budżet licz się z liniowym kosztem
    # i z ryzykiem soft-blocku OLX-a.
    STALE_REFRESH_BUDGET = 40
    STALE_REFRESH_MIN_AGE_DAYS = 3

    def _promote_stale_imprecise(self, offers_to_skip: List[Dict],
                                 offers_to_fetch: List[Dict]) -> List[Dict]:
        """Przenosi najstarsze oferty z NIEPRECYZYJNYM markerem ze 'skip' do 'fetch'.

        Inteligentne skanowanie pomija ofertę, gdy cena i tytuł się nie zmieniły —
        i tak było dobrze, dopóki nie okazało się, że wynajmujący dopisują adres
        PO wystawieniu ogłoszenia (ID1bxU2z, zgłoszenie Mateusza 07.09.2026:
        "w bloku przy ul. P. Wołodyjowskiego" → "przy ul. Pana Wołodyjowskiego 7";
        ani cena, ani tytuł się nie ruszyły). Taka edycja była dla nas niewidzialna,
        więc marker zostawał kwadratem na środku ulicy do końca życia oferty.

        Bierzemy TYLKO oferty z markerem street_only/district — te z numerem nie mają
        czego zyskać, a listing i tak wychwyci u nich zmianę ceny albo tytułu.
        Kolejność: od najdawniej czytanych, limit STALE_REFRESH_BUDGET na skan.

        Returns: nowa lista offers_to_skip (bez awansowanych ofert).
        """
        if not offers_to_skip:
            return offers_to_skip

        now = datetime.now(PL_TZ)
        candidates = []
        for idx, item in enumerate(offers_to_skip):
            existing = item.get('existing') or {}
            precision = (existing.get('address') or {}).get('precision')
            if precision not in ('street_only', 'district'):
                continue
            raw_ts = existing.get('details_fetched_at')
            try:
                age_days = (now - datetime.fromisoformat(raw_ts)).total_seconds() / 86400
            except (TypeError, ValueError):
                # Brak/zepsuty znacznik (rekordy sprzed wprowadzenia pola) = najstarsze.
                age_days = float('inf')
            if age_days < self.STALE_REFRESH_MIN_AGE_DAYS:
                continue
            # idx w kluczu sortowania: stabilna kolejność przy remisie wieku
            candidates.append((-age_days, idx, item))

        if not candidates:
            return offers_to_skip

        candidates.sort(key=lambda c: (c[0], c[1]))
        promoted_idx = set()
        for _, idx, item in candidates[:self.STALE_REFRESH_BUDGET]:
            promoted_idx.add(idx)
            offer, existing = item['offer'], item['existing']
            # SIATKA BEZPIECZEŃSTWA: adres z bazy jedzie z ofertą jako cache.
            # Świeży parsing i tak wygrywa, gdy jest dokładniejszy (o to chodzi
            # w całej rotacji), ale gdy wynajmujący USUNIE adres z opisu, oferta
            # bez cache poleciałaby w 'no_address' i zniknęła z mapy jako
            # nieaktywna — mimo że nadal wisi na listingu.
            if existing.get('address'):
                offer['cached_address'] = existing['address']
            _coords = (existing.get('address') or {}).get('coords') or existing.get('coordinates')
            if _coords:
                offer['cached_coordinates'] = _coords
            offers_to_fetch.append({'offer': offer, 'reason': 'stale_address'})

        self.stats['fetched_stale_address'] = len(promoted_idx)
        self.stats['skipped_same_price'] -= len(promoted_idx)
        return [item for idx, item in enumerate(offers_to_skip) if idx not in promoted_idx]

    def _extract_price_number(self, price_raw: str) -> Optional[int]:
        """
        Wyciąga samą liczbę z tekstu ceny.
        '850 zł' → 850
        'od 850 zł' → 850
        '1 200 zł' → 1200
        """
        if not price_raw:
            return None
        
        # Usuń "od", "do", "zł", "PLN" i białe znaki
        cleaned = re.sub(r'[^\d\s]', '', price_raw)
        # Połącz cyfry (usuń spacje z "1 200")
        cleaned = cleaned.replace(' ', '').strip()
        
        if cleaned.isdigit():
            return int(cleaned)
        return None
    
    def _random_delay(self):
        """
        Per-thread rate limiter z globalnym soft cap.
        
        Logika:
        1. Każdy wątek czeka SWÓJ delay (delay_min..delay_max) między swoimi requestami.
           Wątek A i wątek B mogą wystrzelić requesty równocześnie - to celowe.
        2. Globalny soft cap (20 QPS) chroni przed wystrzeleniem zbyt wielu requestów
           naraz gdyby wszystkie wątki zsynchronizowały się przypadkiem.
        """
        # === KROK 1: Per-thread delay ===
        last_req = getattr(self._thread_local, 'last_request_time', 0)
        now = time.time()
        time_since_last = now - last_req
        
        if time_since_last < self.delay_min:
            sleep_time = self.delay_min - time_since_last
            # Dodaj losowy jitter w zakresie [delay_min, delay_max]
            jitter = random.uniform(0, self.delay_max - self.delay_min)
            time.sleep(sleep_time + jitter)
        else:
            # Już minął delay_min - dodaj tylko jitter (jeśli jest)
            jitter = random.uniform(0, self.delay_max - self.delay_min)
            if jitter > 0:
                time.sleep(jitter)
        
        # === KROK 2: Globalny soft cap (max 20 QPS dla całego scrapera) ===
        with self._global_lock:
            now = time.time()
            global_since_last = now - self._global_last_request
            if global_since_last < self._global_min_interval:
                time.sleep(self._global_min_interval - global_since_last)
            self._global_last_request = time.time()
        
        self._thread_local.last_request_time = time.time()
    
    def _fetch_page(self, url: str) -> Optional[BeautifulSoup]:
        """
        Pobiera stronę i zwraca BeautifulSoup object.
        Wykrywa Cloudflare/rate-limit i automatycznie spowalnia scraper.
        """
        try:
            response = self.session.get(url, timeout=15)
            
            # === WYKRYWANIE BLOKADY CLOUDFLARE / CLOUDFRONT / RATE LIMIT ===
            # 403/429/503 = serwer nas hamuje. OLX stoi za DWOMA warstwami:
            #   - Cloudflare ("just a moment", cf-ray) — challenge/rate-limit
            #   - AWS CloudFront ("Request blocked", Server: CloudFront) — WAF/blok IP
            # Bez rozpoznania CloudFront _fetch_page traktował jego 403 jak zwykły
            # błąd sieci (raise_for_status), więc scraper nie robił cooldownu ani
            # auto-spowolnienia i nie logował poprawnie że został zablokowany.
            if response.status_code in (403, 429, 503):
                content_lower = response.text[:2000].lower() if response.text else ''
                headers_lower = str(response.headers).lower()
                server_lower = response.headers.get('Server', '').lower()

                is_cloudflare = ('cloudflare' in content_lower or 'cf-ray' in headers_lower
                                 or 'just a moment' in content_lower or 'attention required' in content_lower)
                is_cloudfront = ('cloudfront' in server_lower or 'cloudfront' in headers_lower
                                 or 'request blocked' in content_lower
                                 or 'the request could not be satisfied' in content_lower)
                is_blocked = is_cloudflare or is_cloudfront

                if is_blocked or response.status_code == 429:
                    edge = 'CloudFront/WAF' if is_cloudfront else ('Cloudflare' if is_cloudflare else 'rate-limit')
                    with self._global_lock:
                        # Podwój globalny min_interval (auto-spowolnienie)
                        old_interval = self._global_min_interval
                        self._global_min_interval = min(old_interval * 2, 2.0)
                        print(f"\n🛑 Wykryto blokadę {edge} ({response.status_code}) - spowalniam: "
                              f"{old_interval:.2f}s → {self._global_min_interval:.2f}s globalny interval")
                    # Cooldown 30s
                    time.sleep(30)
                    return None
            
            response.raise_for_status()
            return BeautifulSoup(response.text, 'lxml')
        except NETWORK_EXCEPTIONS as e:
            print(f"❌ Błąd pobierania {url}: {e}")
            return None
    
    @staticmethod
    def _is_promoted_href(url: str) -> bool:
        """Czy kafelek listingu to PŁATNIE PROMOWANE ogłoszenie?

        OLX doszywa do href-a karty parametr atrybucji kliknięcia
        `search_reason=search|promoted` (organiczne: `search|organic`).
        To najpewniejszy sygnał wyróżnienia, jaki mamy w HTML listingu —
        generuje go serwer OLX, nie zależy od klas CSS ani `data-testid`,
        które OLX przemebluje co kilka miesięcy.
        """
        if '?' not in (url or ''):
            return False
        try:
            reasons = parse_qs(urlparse(url).query).get('search_reason', [])
        except ValueError:
            return False
        return any('promoted' in r.lower() for r in reasons)

    @staticmethod
    def _has_promoted_badge(container) -> bool:
        """Zapasowy detektor wyróżnienia — plakietka na karcie ogłoszenia.

        Używany TYLKO gdy href nie niesie `search_reason` (np. OLX zmieni
        format atrybucji). Celowo wąski: sam `data-testid`, bez szukania
        tekstu „Wyróżnione" w treści karty — tytuł ogłoszenia potrafi
        zawierać takie słowo i robiłby fałszywe trafienia.
        """
        if container is None:
            return False
        return bool(container.find(attrs={'data-testid': 'adCard-featured'}))

    @staticmethod
    def _extract_card_refresh(container) -> str:
        """Data podbicia z karty listingu (`data-testid="location-date"`) → ISO.

        Zwraca '' gdy karta nie mówi o odświeżeniu (sama data wystawienia).
        Element bywa poza kontenerem z tytułem i ceną (OLX przemebluje layout),
        więc jak go nie ma — szukamy jeszcze w dwóch rodzicach wyżej.
        """
        if container is None:
            return ''
        node = container
        for _ in range(3):
            if node is None:
                break
            el = node.find(attrs={'data-testid': 'location-date'})
            if el:
                return parse_listing_refresh(el.get_text(' ', strip=True))
            node = node.find_parent()
        return ''

    def _extract_offers_from_page(self, soup: BeautifulSoup) -> List[Dict]:
        """
        Wyciąga wszystkie oferty z pojedynczej strony.
        
        Returns:
            Lista Dict z kluczami: url, title, description_snippet, price_raw, promoted
        """
        offers = []
        by_url = {}  # clean_url → oferta (deduplikacja + podbicie flagi promowania)
        parse_failures = 0  # Wyjątki przy parsowaniu — sygnał zmiany struktury HTML OLX

        # Nowa strategia: znajdź wszystkie linki do /d/oferta/ i wyciągnij dane z kontekstu
        all_links = soup.find_all('a', href=lambda x: x and '/d/oferta/' in str(x))

        for link_tag in all_links:
            try:
                # URL ogłoszenia
                url = link_tag.get('href', '')
                if not url.startswith('http'):
                    url = urljoin(self.BASE_URL, url)
                
                # Deduplikacja - normalizuj URL (bez query params)
                clean_url = url.split('?')[0]

                # Płatne wyróżnienie — z parametru atrybucji w href karty
                promoted = self._is_promoted_href(url)
                self.promoted_stats['cards'] += 1
                if 'search_reason=' in url:
                    self.promoted_stats['attributed'] += 1

                if clean_url in by_url:
                    # Ta sama oferta drugi raz na stronie (blok promowanych NAD
                    # listingiem + wystąpienie organiczne). Jedno promowane
                    # wystąpienie wystarczy, żeby uznać ofertę za wyróżnioną.
                    if promoted and not by_url[clean_url]['promoted']:
                        by_url[clean_url]['promoted'] = True
                        self.promoted_stats['promoted'] += 1
                    continue

                # Znajdź kontener ogłoszenia - idź w górę maksymalnie 6 poziomów
                container = None
                title_tag = None
                price_tag = None
                current = link_tag
                
                for _ in range(6):
                    current = current.find_parent()
                    if not current:
                        break
                    
                    # Sprawdź czy ten poziom ma tytuł i cenę
                    title_tag = current.find('h6') or current.find('h4') or current.find('h3')
                    price_tag = current.find('p', {'data-testid': 'ad-price'})
                    
                    if title_tag and price_tag:
                        container = current
                        break
                
                if not container or not title_tag or not price_tag:
                    continue
                
                # Wyciągnij dane
                title = title_tag.get_text(strip=True)
                price_raw = price_tag.get_text(strip=True)
                
                # Minimum validation - tytuł musi mieć >5 znaków
                if len(title) < 5:
                    continue
                
                # Fallback plakietki tylko gdy href nie niesie atrybucji
                if not promoted and 'search_reason=' not in url:
                    promoted = self._has_promoted_badge(container)

                offer = {
                    'url': url,
                    'title': title,
                    'description_snippet': "",
                    'price_raw': price_raw,
                    'promoted': promoted,
                    # Data podbicia z karty — jedyne źródło bumpów dla ogłoszeń
                    # prywatnych. Dla ofert firmowych nadpisze ją dokładniejszy
                    # `last_refresh_time` z API v1 (main.py, scalanie profili).
                    'api_last_refresh': self._extract_card_refresh(container),
                }
                offers.append(offer)
                by_url[clean_url] = offer
                if promoted:
                    self.promoted_stats['promoted'] += 1

            except (AttributeError, TypeError, KeyError) as e:
                parse_failures += 1
                print(f"⚠️ Błąd parsowania ogłoszenia: {e}")
                continue

        # >10% linków na stronie padło na wyjątku = prawdopodobnie OLX zmienił
        # strukturę HTML — głośny sygnał w logach zamiast cichej utraty ofert
        if all_links and parse_failures > 0.1 * len(all_links):
            print(f"🚨 UWAGA: {parse_failures}/{len(all_links)} ogłoszeń nie sparsowało się "
                  f"— możliwa zmiana struktury HTML OLX!")

        return offers
    
    def _get_next_page_url(self, soup: BeautifulSoup, current_page: int,
                           base_url: str = None) -> Optional[str]:
        """
        Znajduje URL następnej strony.
        
        Args:
            base_url: opcjonalny base URL (domyślnie self.BASE_URL) - używany dla profili
            
        Returns:
            URL następnej strony lub None jeśli to ostatnia
        """
        _base = base_url or self.BASE_URL
        
        # PRIORYTET 1: Szukamy linku "pagination-forward" (oficjalny przycisk OLX)
        next_link = soup.find('a', {'data-testid': 'pagination-forward'})
        
        if next_link and next_link.get('href'):
            return urljoin(_base, next_link['href'])
        
        # PRIORYTET 2 (FALLBACK): Szukamy linku z ?page=N+1 w HTML.
        # Jeśli OLX zmieni atrybut data-testid, ten fallback ratuje paginację.
        # Nie robimy requesta - tylko parsujemy HTML co już mamy.
        next_page_num = current_page + 1
        next_page_links = soup.find_all(
            'a',
            href=lambda x: x and f'page={next_page_num}' in str(x)
        )
        if next_page_links:
            href = next_page_links[0].get('href', '')
            if href:
                return urljoin(_base, href)
        
        # Brak następnej strony
        return None
    
    def scrape_all_pages(self, max_pages: int = 20) -> List[Dict]:
        """
        Scrapuje wszystkie strony z ofertami (z limitem max_pages).
        NOWE: Równoległe pobieranie szczegółów ofert.
        
        Args:
            max_pages: Maksymalna liczba stron do przejrzenia (zabezpieczenie)
            
        Returns:
            Lista wszystkich ofert ze wszystkich stron
        """
        all_offers = []
        current_url = self.BASE_URL
        page_num = 1
        self.pagination_truncated = False
        self.pages_scraped = 0

        print(f"🔍 Rozpoczynam scraping OLX Lublin - Pokoje...")
        print(f"⚡ Tryb równoległy: {self.max_workers} wątków\n")
        
        # FAZA 1: Pobierz wszystkie podstawowe oferty ze stron listingowych
        while current_url and page_num <= max_pages:
            print(f"📄 Strona {page_num}: {current_url}")

            # RETRY paginacji (2026-08-11): pojedynczy przejściowy reset/blok
            # połączenia (curl_cffi bywa resetowany, _fetch_page robi cooldown
            # i zwraca None) NIE może uciąć całego listingu. Bez retry jeden
            # feler na stronie 3 dawał scrape 97/295 ofert zamiast ~900 →
            # masowa fałszywa deaktywacja. Ponawiamy TĘ SAMĄ stronę do 4× z
            # rosnącym backoffem; dopiero trwała porażka = urwana paginacja.
            soup = None
            for attempt in range(4):
                soup = self._fetch_page(current_url)
                if soup:
                    break
                if attempt < 3:
                    backoff = 5 * (attempt + 1)  # 5s, 10s, 15s
                    print(f"   ↻ Strona {page_num} nieudana (próba {attempt + 1}/4) — ponawiam za {backoff}s")
                    time.sleep(backoff)
            if not soup:
                print(f"⚠️ Nie udało się pobrać strony {page_num} po 4 próbach")
                self.pagination_truncated = True
                break

            # Wyciągamy oferty z tej strony
            offers = self._extract_offers_from_page(soup)
            print(f"   Znaleziono {len(offers)} ofert")

            if not offers:
                print("   ⚠️ Brak ofert na stronie - paginacja urwana (możliwy soft-block OLX)")
                self.pagination_truncated = True
                break

            self.pages_scraped = page_num
            all_offers.extend(offers)
            
            # Sprawdzamy czy jest następna strona
            next_url = self._get_next_page_url(soup, page_num)
            
            if not next_url:
                print(f"✅ Osiągnięto ostatnią stronę")
                break
            
            current_url = next_url
            page_num += 1
            
            # Opóźnienie przed następną stroną
            if page_num <= max_pages:
                self._random_delay()
        
        print(f"\n✅ Faza 1: Pobrano {len(all_offers)} podstawowych ofert z {page_num} stron")
        
        # FAZA 2: Inteligentne pobieranie szczegółów (pomijamy oferty ze stałą ceną)
        if all_offers:
            # Rozdziel oferty na: do pobrania vs do pominięcia
            offers_to_fetch = []
            offers_to_skip = []
            
            for offer in all_offers:
                offer_id = offer['url'].split('/')[-1].split('.')[0]
                listing_price = self._extract_price_number(offer['price_raw'])
                
                # Sprawdź czy oferta istnieje w bazie
                if offer_id in self.existing_offers:
                    existing = self.existing_offers[offer_id]
                    existing_price = existing.get('price')
                    
                    # Porównaj ceny (tylko cyfry). Zmiana TYTUŁU też wymusza pobranie —
                    # patrz _listing_title_changed (FIX 2026-08-18).
                    if listing_price and existing_price and listing_price == existing_price \
                            and not self._listing_title_changed(existing, offer):
                        # Ta sama cena i ten sam tytuł → pomiń pobieranie szczegółów
                        offers_to_skip.append({
                            'offer': offer,
                            'existing': existing,
                            'reason': 'same_price'
                        })
                        self.stats['skipped_same_price'] += 1
                    else:
                        # Cena się zmieniła → pobierz szczegóły
                        offers_to_fetch.append({
                            'offer': offer,
                            'old_price': existing_price,
                            'new_price': listing_price,
                            'reason': 'price_changed'
                        })
                        self.stats['fetched_price_changed'] += 1
                else:
                    # Nowa oferta → pobierz szczegóły
                    offers_to_fetch.append({
                        'offer': offer,
                        'reason': 'new'
                    })
                    self.stats['fetched_new'] += 1

            # Rotacyjne odświeżenie opisów ofert z nieprecyzyjnym markerem — bez tego
            # dopisany po czasie numer budynku nigdy do nas nie dociera.
            offers_to_skip = self._promote_stale_imprecise(offers_to_skip, offers_to_fetch)

            print(f"\n📊 Inteligentne pobieranie:")
            print(f"   ⏭️  Pominięto (ta sama cena): {len(offers_to_skip)}")
            print(f"   🆕 Nowe oferty do pobrania: {self.stats['fetched_new']}")
            print(f"   💰 Zmieniona cena: {self.stats['fetched_price_changed']}")
            print(f"   🎯 Odświeżenie opisu (nieprecyzyjny adres): "
                  f"{self.stats['fetched_stale_address']}")
            
            # Uzupełnij oferty pominięte danymi z istniejącej bazy
            for item in offers_to_skip:
                offer = item['offer']
                existing = item['existing']
                offer['description'] = existing.get('description', offer['title'])
                offer['official_price'] = existing.get('price')
                offer['official_price_raw'] = f"{existing.get('price')} zł (cache)"
                offer['price_source'] = 'cache'
                offer['skipped'] = True  # Flaga że pominięto pobieranie
                
                # Dodaj adres i współrzędne z cache (dla reaktywacji nieaktywnych ofert)
                if existing.get('address'):
                    offer['cached_address'] = existing.get('address')
                # Współrzędne: PRIORYTET 1 = address.coords (canonical),
                # FALLBACK = top-level 'coordinates' (legacy, do usunięcia z bazy).
                _coords = (existing.get('address', {}) or {}).get('coords') or existing.get('coordinates')
                if _coords:
                    offer['cached_coordinates'] = _coords
                # Oznacz czy oferta była nieaktywna (do potencjalnej reaktywacji)
                offer['was_inactive'] = not existing.get('was_active', True)
            
            # Pobierz szczegóły tylko dla ofert które tego wymagają
            if offers_to_fetch:
                print(f"\n⚡ Faza 2: Pobieranie szczegółów dla {len(offers_to_fetch)} ofert ({self.max_workers} wątków)...")
                start_time = time.time()
                
                with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                    # Submit tylko oferty do pobrania
                    future_to_item = {
                        executor.submit(self._fetch_single_offer_details, item['offer']): item 
                        for item in offers_to_fetch
                    }
                    
                    # Zbierz wyniki
                    completed = 0
                    total = len(offers_to_fetch)
                    
                    for future in as_completed(future_to_item):
                        completed += 1
                        item = future_to_item[future]
                        try:
                            updated_offer = future.result()
                            # Dodaj info o poprzedniej cenie jeśli się zmieniła
                            if item.get('reason') == 'price_changed':
                                updated_offer['previous_price'] = item.get('old_price')
                            
                            # Zaktualizuj w all_offers
                            for i, o in enumerate(all_offers):
                                if o['url'] == updated_offer['url']:
                                    all_offers[i] = updated_offer
                                    break
                            
                            progress = (completed / total) * 100
                            print(f"\r   Postęp: [{completed}/{total}] {progress:.1f}%", end='', flush=True)
                        except (*NETWORK_EXCEPTIONS, AttributeError, TypeError) as e:
                            print(f"\n   ⚠️ Błąd pobierania: {e}")
                
                elapsed = time.time() - start_time
                print(f"\n✅ Szczegóły pobrane w {elapsed:.1f}s (średnio {elapsed/len(offers_to_fetch):.2f}s/oferta)")
            else:
                print(f"\n✅ Wszystkie oferty pominięte (brak zmian cen)")
        
        print(f"\n✅ Scraping zakończony: {len(all_offers)} ofert z {page_num} stron")
        print(f"   📈 Zaoszczędzono {self.stats['skipped_same_price']} requestów!")

        ps = self.promoted_stats
        promoted_now = sum(1 for o in all_offers if o.get('promoted'))
        print(f"   ⭐ Promowane (płatne wyróżnienie): {promoted_now} ofert")
        if ps['cards'] and not ps['attributed']:
            print("   🚨 UWAGA: żaden kafelek nie miał parametru search_reason "
                  "— OLX zmienił atrybucję, detekcja promowanych może nie działać!")
        return all_offers

    # ------------------------------------------------------------------
    # POZYCJE LISTINGU — na której stronie wyników jest oferta (dla ulubionych)
    # ------------------------------------------------------------------

    def _fetch_listing_page_offers(self, url: str) -> List[Dict]:
        """Pobiera JEDNĄ stronę listingu i zwraca surowe oferty (bez
        pobierania szczegółów). Używane przez fetch_listing_positions
        w trybie równoległym."""
        self._random_delay()
        soup = self._fetch_page(url)
        if not soup:
            return []
        return self._extract_offers_from_page(soup)

    def fetch_listing_positions(self, sort: str = 'created_at:desc',
                                max_pages: int = 50) -> Dict[str, int]:
        """Mapa short_id → numer strony listingu OLX w zadanym sorcie.

        Osobne, RÓWNOLEGŁE przejście SAMEGO listingu (bez pobierania
        szczegółów ofert — ~5s zamiast ~45s sekwencyjnie). Sort domyślny
        'created_at:desc' (od najnowszych) daje pozycję ORGANICZNĄ, bez
        zaburzenia płatnymi wyróżnieniami — możliwie najbliższą realnej
        kolejności oferty w wynikach. Strona 1 leci sekwencyjnie (z niej
        liczba stron z paginatora), strony 2..N równolegle przez
        ThreadPoolExecutor. Wynik zasila favorites_tracker ("na której
        stronie jest ulubiona oferta w dniu odczytu")."""
        order = 'search%5Border%5D=' + sort.replace(':', '%3A')
        base = f"{self.BASE_URL}?{order}"
        positions: Dict[str, int] = {}

        def _short_id(u: str) -> Optional[str]:
            m = re.search(r'-ID(\w+)\.html', u or '')
            return m.group(1) if m else None

        def _absorb(offers: List[Dict], page: int):
            for o in offers:
                sid = _short_id(o.get('url', ''))
                # najniższa (najwyższa pozycja) strona wygrywa — strony
                # z równoległych wątków przychodzą w dowolnej kolejności
                if sid and page < positions.get(sid, 10 ** 9):
                    positions[sid] = page

        print(f"\n📄 Pozycje listingu (sort={sort}) — równoległe przejście...")

        # Strona 1 sekwencyjnie: z paginatora czytamy liczbę stron
        self._random_delay()
        soup1 = self._fetch_page(base)
        if not soup1:
            print("   ⚠️ Strona 1 niedostępna — mapa pozycji pusta")
            return positions
        _absorb(self._extract_offers_from_page(soup1), 1)

        last_page = 1
        for a in soup1.find_all('a', href=lambda x: x and 'page=' in str(x)):
            m = re.search(r'page=(\d+)', a.get('href', ''))
            if m:
                last_page = max(last_page, int(m.group(1)))
        last_page = min(last_page, max_pages)

        # Strony 2..N równolegle (znamy wzorzec URL ?page=N, order zachowany)
        if last_page >= 2:
            page_urls = {n: f"{base}&page={n}" for n in range(2, last_page + 1)}
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                future_to_page = {
                    executor.submit(self._fetch_listing_page_offers, url): n
                    for n, url in page_urls.items()
                }
                for future in as_completed(future_to_page):
                    n = future_to_page[future]
                    try:
                        _absorb(future.result(), n)
                    except (*NETWORK_EXCEPTIONS, AttributeError, TypeError) as e:
                        print(f"   ⚠️ Strona {n}: {e}")

        print(f"   ✅ {len(positions)} ofert zmapowanych z {last_page} stron")
        return positions

    # ------------------------------------------------------------------
    # PROFILE SCRAPING — via OLX API v1 (user_id parameter)
    # ------------------------------------------------------------------

    def _fetch_profile_offers_api(self, user_id: int, profile_key: str,
                                   profile_name: str, profile_url: str,
                                   max_pages: int = 10) -> List[Dict]:
        """
        Pobiera oferty profilu firmowego przez OLX API v1 (/api/v1/offers/?user_id=X).
        Zwraca listę surowych ofert w tym samym formacie co _extract_offers_from_page.
        """
        all_offers: List[Dict] = []
        offset = 0
        limit = 50
        page_num = 1

        print(f"\n👤 Profil \'{profile_name}\' (id={user_id}): API v1")

        while page_num <= max_pages:
            url = (f"https://www.olx.pl/api/v1/offers/?offset={offset}"
                   f"&limit={limit}&user_id={user_id}")
            try:
                resp = self.session.get(url, timeout=15)
                if resp.status_code != 200:
                    print(f"   ⚠️ API status {resp.status_code} na stronie {page_num}")
                    break

                data = resp.json()
                api_offers = data.get('data', [])
                total = data.get('metadata', {}).get('total_elements', 0)

                if not api_offers:
                    if page_num == 1:
                        print(f"   ℹ️ Profil nie ma aktywnych ogłoszeń")
                    else:
                        print(f"   ✅ Koniec wyników na stronie {page_num}")
                    break

                print(f"   📄 Strona {page_num}: {len(api_offers)} ofert (łącznie w API: {total})")

                for api_offer in api_offers:
                    # Konwertuj format API do formatu scrapera
                    offer_url = api_offer.get('url', '')
                    if not offer_url:
                        continue

                    params = api_offer.get('params', [])
                    price_value = None
                    for p in params:
                        if p.get('key') == 'price':
                            price_value = p.get('value', {}).get('value')
                            break

                    if not price_value:
                        price_obj = api_offer.get('price', {})
                        price_value = price_obj.get('value') if price_obj else None

                    price_raw = f"{price_value} zł" if price_value else "Zapytaj o cenę"

                    cat_id = api_offer.get('category', {}).get('id')
                    if cat_id == 11:
                        offer_type = 'pokoj'
                    elif cat_id == 15:
                        offer_type = 'mieszkanie'
                    else:
                        offer_type = 'inne'

                    city_name = (api_offer.get('location', {}) or {}).get('city', {}).get('name', '')
                    
                    # Filtr: tylko Lublin + jego dzielnice-"miejscowości" OLX
                    # (profil może mieć oferty z całej Polski)
                    if city_name and city_name.lower() not in LUBLIN_CITY_NAMES:
                        continue

                    offer = {
                        'title': api_offer.get('title', ''),
                        'url': offer_url,
                        'price_raw': price_raw,
                        'profile_key': profile_key,
                        'profile_name': profile_name,
                        'offer_type': offer_type,
                        'city': city_name,
                        'api_last_refresh': api_offer.get('last_refresh_time') or api_offer.get('pushup_time'),
                        'api_created': api_offer.get('created_time'),
                        '_api_data': api_offer,
                    }
                    all_offers.append(offer)

                offset += limit
                page_num += 1

                # Sprawdź czy nie przekraczamy dostępnej liczby
                if offset >= total:
                    print(f"   ✅ Pobrano wszystkie {total} ofert")
                    break

                self._random_delay()

            except (*NETWORK_EXCEPTIONS, ValueError, KeyError) as e:
                print(f"   ⚠️ Błąd API strona {page_num}: {e}")
                break

        print(f"   ✅ \'{profile_name}\': {len(all_offers)} ofert z {page_num - 1} stron")
        return all_offers

    def _drop_removed_profile_offers(self, offers: List[Dict]) -> List[Dict]:
        """Odsiewa z wyników API profilu oferty, których strona daje 404/410.

        API v1 profilu (/api/v1/offers/?user_id=X) potrafi oddawać ogłoszenia
        już zdjęte z OLX (27.11.2026: 63 zamiast ~27, wszystkie 34 reaktywacje
        tego skanu = strony 410/404, np. ID1bw9sZ profilu MAT). Bez tego filtra
        martwa oferta wraca przez _update_existing_offer jako „reaktywowana"
        i świeci na mapie. Sprawdzamy HEAD-em (0 B) KAŻDĄ ofertę z profili —
        także aktywne w bazie, bo raz wpuszczona martwa oferta jest już
        `active` i inaczej trzymałaby się na mapie, dopóki API ją oddaje.
        Błąd sieci / inny kod = zostawiamy (nie wyrzucamy żywej oferty).
        """
        to_check = list(offers)
        if not to_check:
            return offers

        def _is_removed(offer):
            try:
                r = self.session.head(offer['url'].split('?')[0], timeout=15,
                                      allow_redirects=False)
                return r.status_code in (404, 410)
            except NETWORK_EXCEPTIONS:
                return False

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            removed_flags = list(executor.map(_is_removed, to_check))
        removed = {o['url'] for o, gone in zip(to_check, removed_flags) if gone}
        print(f"   🔎 Weryfikacja HEAD ofert z profili: {len(to_check)}, "
              f"zdjęte z OLX (404/410) odrzucone: {len(removed)}")
        return [o for o in offers if o['url'] not in removed]

    @staticmethod
    def _dump_promotion_probe(offers: List[Dict]) -> None:
        """
        SONDA (tymczasowa): zapisuje surową sekcję `promotion` z API v1 profili
        do data/promotion_probe.json. Cel: ustalić, czy API rozróżnia typy
        promocji (wyróżnienie 3/7/30 dni, strona główna 7 dni) i ich czas
        trwania, zanim zaprojektujemy zapis historii. Z kontenerów chmurowych
        API oddaje 403, więc dane da się zebrać tylko w skanie na runnerze.
        Do usunięcia po decyzji o formacie. Nigdy nie przerywa skanu.
        """
        try:
            from shared_utils import write_json_atomic, DATA_DIR
            records, keys = [], set()
            for o in offers:
                api = o.get('_api_data') or {}
                keys.update(api.keys())
                records.append({
                    'url': o['url'].split('?')[0],
                    'profile': o.get('profile_key'),
                    'promotion': api.get('promotion'),
                    'pushup_time': api.get('pushup_time'),
                    'last_refresh_time': api.get('last_refresh_time'),
                    'valid_to_time': api.get('valid_to_time'),
                    'created_time': api.get('created_time'),
                })
            write_json_atomic(DATA_DIR / 'promotion_probe.json', {
                'generated': datetime.now(pytz.timezone('Europe/Warsaw')).isoformat(),
                'api_top_level_keys': sorted(keys),
                'offers': records,
            })
            print(f"   🔎 Sonda promocji: {len(records)} ofert → data/promotion_probe.json")
        except Exception as e:  # sonda nie może zepsuć skanu
            print(f"   ⚠️ Sonda promocji nie zapisana: {e}")

    def scrape_all_profiles(self, profiles_config: dict,
                            max_pages_per_profile: int = 10) -> List[Dict]:
        """
        Scrapuje wszystkie profile firmowe przez OLX API v1.
        Zwraca listę ofert z tagiem profile_key/profile_name.
        """
        all_raw: List[Dict] = []
        seen_urls: set = set()
        profile_keys = list(profiles_config.keys())

        print(f"\n🏢 Scraping {len(profiles_config)} profili firmowych przez API v1...")

        for key, cfg in profiles_config.items():
            user_id = cfg.get('user_id')
            if not user_id:
                print(f"   ⚠️ Brak user_id dla profilu {key} — pomijam")
                continue

            profile_offers = self._fetch_profile_offers_api(
                user_id=user_id,
                profile_key=key,
                profile_name=cfg['name'],
                profile_url=cfg['url'],
                max_pages=max_pages_per_profile
            )

            for offer in profile_offers:
                clean = offer['url'].split('?')[0]
                if clean not in seen_urls:
                    seen_urls.add(clean)
                    all_raw.append(offer)

            if key != profile_keys[-1]:
                self._random_delay()

        print(f"\n📊 Profile Faza 1: {len(all_raw)} unikalnych ofert ze wszystkich profili")

        all_raw = self._drop_removed_profile_offers(all_raw)
        self._dump_promotion_probe(all_raw)

        if not all_raw:
            return []

        # Faza 2: fetch szczegółów dla ofert bez pełnych danych
        # Oferty z API mają tylko podstawowe dane — potrzebujemy adresu
        offers_to_fetch = []
        offers_to_skip = []

        for offer in all_raw:
            offer_id = offer['url'].split('/')[-1].split('.')[0]
            api_data = offer.pop('_api_data', {})
            # Przekaż datę odświeżenia z API jeśli nie została już dodana
            if not offer.get('api_last_refresh'):
                offer['api_last_refresh'] = api_data.get('last_refresh_time') or api_data.get('pushup_time')
            if not offer.get('api_created'):
                offer['api_created'] = api_data.get('created_time')

            # Wyciągnij adres z danych API jeśli dostępny
            loc = api_data.get('map', {}) or {}
            if loc.get('lat') and loc.get('lon'):
                offer['cached_coordinates'] = {'lat': loc['lat'], 'lon': loc['lon']}

            location = api_data.get('location', {}) or {}
            city = location.get('city', {}) or {}
            district = location.get('district', {}) or {}
            city_name = city.get('name', '')
            district_name = district.get('name', '')
            if city_name:
                # FIX 2026-08-01: lokalizacja z OLX API to poziom dzielnicy/miejscowości
                # (np. city="Szerokie"), NIE dokładny adres. Zapisuj ją jako dict z
                # precision='district', inaczej goły string dostaje w _process_offer
                # domyślne precision='exact' (rank 2) i zgrubna etykieta OLX bije realną
                # ulicę sparsowaną z tytułu (ID1aTdJS: "ul. Biedronki" przegrywało z
                # "Szerokie" → marker ~2 km obok, na przybliżonym punkcie OLX zamiast
                # na geokodowanej ul. Biedronki w Czubach).
                offer['cached_address'] = {
                    'full': f"{district_name + ', ' if district_name else ''}{city_name}",
                    'street': None,
                    'number': None,
                    'precision': 'district',
                }

            # Sprawdź cache - próbuj pełny ID, potem krótki (IDxxxxx)
            # OLX zmienia slug URL gdy tytuł ogłoszenia jest edytowany
            listing_price = self._extract_price_number(offer['price_raw'])
            short_key = f'_short_{offer_id.split("-ID")[-1]}' if '-ID' in offer_id else None
            existing = (self.existing_offers.get(offer_id)
                        or (self.existing_offers.get(short_key) if short_key else None))
            if existing:
                existing_price = existing.get('price')
                if listing_price and existing_price and listing_price == existing_price \
                        and not self._listing_title_changed(existing, offer):
                    offers_to_skip.append({'offer': offer, 'existing': existing})
                else:
                    offers_to_fetch.append({'offer': offer})
            else:
                offers_to_fetch.append({'offer': offer})

        print(f"   ⏭️  Pominięto (ta sama cena): {len(offers_to_skip)}")
        print(f"   🆕 Do pobrania szczegółów: {len(offers_to_fetch)}")

        # Uzupełnij skip-owane z cache
        for item in offers_to_skip:
            offer = item['offer']
            existing = item['existing']
            offer['description'] = existing.get('description', offer['title'])
            offer['official_price'] = existing.get('price')
            offer['official_price_raw'] = f"{existing.get('price')} zł (cache)"
            offer['price_source'] = 'cache'
            offer['skipped'] = True
            if existing.get('address') and 'cached_address' not in offer:
                offer['cached_address'] = existing.get('address')
            # Współrzędne: PRIORYTET 1 = address.coords, FALLBACK = legacy top-level
            _coords = (existing.get('address', {}) or {}).get('coords') or existing.get('coordinates')
            if _coords:
                offer['cached_coordinates'] = _coords
            # WAŻNE: zachowaj profile_name i offer_type z aktualnego scanu
            # (existing może mieć profile_name=None jeśli wcześniej nie był w profilu)
            if not offer.get('profile_name') and existing.get('profile_name'):
                offer['profile_name'] = existing['profile_name']

        # Pobierz szczegóły dla nowych
        if offers_to_fetch:
            print(f"   ⚡ Pobieranie szczegółów dla {len(offers_to_fetch)} ofert "
                  f"({self.max_workers} wątków)...")

            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                future_to_item = {
                    executor.submit(self._fetch_single_offer_details, item['offer']): item
                    for item in offers_to_fetch
                }
                completed = 0
                total_fetch = len(offers_to_fetch)
                for future in as_completed(future_to_item):
                    completed += 1
                    try:
                        updated_offer = future.result()
                        for i, o in enumerate(all_raw):
                            if o['url'] == updated_offer['url']:
                                all_raw[i] = updated_offer
                                break
                        if completed % 10 == 0 or completed == total_fetch:
                            print(f"\r   Postęp: [{completed}/{total_fetch}] "
                                  f"{completed/total_fetch*100:.0f}%", end='', flush=True)
                    except (*NETWORK_EXCEPTIONS, AttributeError, TypeError) as e:
                        print(f"\n   ⚠️ Błąd: {e}")

            print(f"\n   ✅ Szczegóły profili pobrane")

        print(f"\n✅ Profile Faza 2: {len(all_raw)} ofert gotowych do przetworzenia")
        return all_raw
    
    def fetch_offer_details(self, url: str) -> Optional[Dict]:
        """
        Pobiera pełne szczegóły ogłoszenia (pełny opis + oficjalna cena).
        
        STRATEGIA EKSTRAKCJI CENY (według priorytetu):
        1. JSON-LD schema.org (najbardziej niezawodne - OLX oficjalne dane)
        2. Fallback: HTML <h3> z ceną
        
        Args:
            url: URL ogłoszenia
            
        Returns:
            Dict z pełnym opisem, oficjalną ceną i innymi danymi
        """
        self._random_delay()
        soup = self._fetch_page(url)
        if not soup:
            return None
        
        try:
            # NOWE: Pobierz tytuł z og:title (bardziej niezawodne niż h1)
            title_from_page = ""
            og_title = soup.find('meta', property='og:title')
            if og_title:
                title_from_page = og_title.get('content', '').replace(' • OLX.pl', '').strip()
            
            # Pełny opis
            desc_div = soup.find('div', {'data-cy': 'ad_description'})
            if not desc_div:
                desc_div = soup.find('div', class_=lambda x: x and 'description' in str(x).lower())
            
            description = desc_div.get_text(strip=True) if desc_div else ""
            
            # Usuń prefix "Opis" który OLX dodaje
            if description.startswith('Opis'):
                description = description[4:]
            
            # Połącz tytuł z opisem dla lepszego parsowania adresu
            if title_from_page:
                description = title_from_page + ' ' + description
            
            # === PRIORYTET 1: JSON-LD (najbardziej niezawodne) ===
            official_price = None
            official_price_raw = None
            
            json_ld_script = soup.find('script', {'type': 'application/ld+json'})
            if json_ld_script:
                try:
                    json_data = json.loads(json_ld_script.string)
                    # Schema.org Product -> offers -> price
                    if json_data.get('@type') == 'Product' and 'offers' in json_data:
                        price = json_data['offers'].get('price')
                        if price and isinstance(price, (int, float)):
                            official_price = int(price)
                            official_price_raw = f"{official_price} zł (JSON-LD)"
                            
                            # Walidacja - sensowny zakres dla pokoi w Lublinie
                            if 200 <= official_price <= 5000:
                                # Sukces - mamy niezawodną cenę z JSON-LD
                                return {
                                    'description': description,
                                    'title': title_from_page,   # czysty og:title (do śledzenia zmian tytułu)
                                    'official_price': official_price,
                                    'official_price_raw': official_price_raw,
                                    'price_source': 'json-ld'
                                }
                            else:
                                # Cena poza zakresem - odrzuć i użyj fallback
                                official_price = None
                                official_price_raw = None
                except (json.JSONDecodeError, KeyError, TypeError):
                    # JSON-LD nie zadziałało - przejdź do fallback
                    pass
            
            # === FALLBACK: HTML <h3> z ceną ===
            # Tylko jeśli JSON-LD nie zadziałało
            if not official_price:
                for h3 in soup.find_all('h3'):
                    text = h3.get_text(strip=True)
                    # Sprawdź czy zawiera cenę (cyfry + zł)
                    if 'zł' in text.lower() and any(char.isdigit() for char in text):
                        official_price_raw = text
                        # Wyciągnij liczbę - obsługa separatorów tysięcy
                        match = re.search(r'(\d[\d\s]*)', text)
                        if match:
                            price_str = match.group(1).replace(' ', '').replace('\xa0', '')
                            try:
                                price_candidate = int(price_str)
                                # Walidacja
                                if 200 <= price_candidate <= 5000:
                                    official_price = price_candidate
                                    break
                            except ValueError:
                                pass
            
            return {
                'description': description,
                'title': title_from_page,   # czysty og:title (do śledzenia zmian tytułu)
                'official_price': official_price,
                'official_price_raw': official_price_raw,
                'price_source': 'html-fallback' if official_price else None
            }
            
        except (AttributeError, TypeError, KeyError, json.JSONDecodeError) as e:
            print(f"⚠️ Błąd parsowania szczegółów ogłoszenia {url}: {e}")
            return None
    
    def _fetch_single_offer_details(self, offer: Dict) -> Dict:
        """
        Wrapper do równoległego pobierania szczegółów pojedynczej oferty.
        Zwraca ofertę z dodanymi szczegółami.
        """
        details = self.fetch_offer_details(offer['url'])
        if details:
            offer['description'] = details['description']
            # Czysty og:title (osobno od offer['title'] z listingu, którego NIE ruszamy —
            # służy do parsowania adresu). og_title → śledzenie zmian tytułu w main.py.
            if details.get('title'):
                offer['og_title'] = details['title']
            if details.get('official_price'):
                offer['official_price'] = details['official_price']
                offer['official_price_raw'] = details['official_price_raw']
                offer['price_source'] = details['price_source']  # FIX: kopiuj price_source!
        else:
            # Fallback - użyj tytułu jako opisu
            offer['description'] = offer['title']
        
        return offer


# Testy jednostkowe
if __name__ == "__main__":
    scraper = OLXScraper(delay_range=(0.5, 1), max_workers=5)  # Szybsze dla testów
    
    print("🧪 Test scrapera równoległego - pierwsze 2 strony:\n")
    offers = scraper.scrape_all_pages(max_pages=2)
    
    print(f"\n📊 Podsumowanie:")
    print(f"   Łącznie ofert: {len(offers)}")
    
    if offers:
        print(f"\n📝 Przykładowa oferta:")
        sample = offers[0]
        print(f"   Tytuł: {sample['title'][:60]}...")
        print(f"   URL: {sample['url']}")
        print(f"   Cena: {sample.get('official_price', sample['price_raw'])}")
        print(f"   Opis (pierwsze 100 znaków): {sample.get('description', '')[:100]}...")
