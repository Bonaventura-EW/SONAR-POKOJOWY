#!/usr/bin/env python3
"""
Scorecard firm: kto czym handluje (mieszkania vs pokoje) i po ile.

Liczy agregat per śledzony profil firmowy za ostatnie N miesięcy:
liczbę ogłoszeń w obrocie per typ, mediany i widełki cen, stan czynny
dziś, przebieg miesięczny (sparkline) oraz tło rynkowe (mediana pokoju
na całym rynku, udział firm w podaży). Wynik ląduje w
`docs/profile_data.json` pod kluczem 'scorecard' i renderuje go sekcja
„Firmy: typy i ceny" na `market_analysis.html`.

Źródłem jest `data/offers.json` (nie `docs/data.json`), więc do liczb
wchodzą też oferty bez współrzędnych, które nie trafiają na mapę.
"""

from datetime import datetime, date, timedelta
from typing import Dict, List, Optional

# Ile pełnych miesięcy wstecz (plus bieżący) obejmuje okno scorecardu.
# 5 punktów to tyle, ile czyta się ze sparkline'a bez zgadywania.
WINDOW_MONTHS = 5

# Oferta bez `offer_type` pochodzi z listingu `stancje-pokoje` (kategoria
# OLX 11) albo z czasów przed tagowaniem profili — domyślnie to pokój.
# Mieszkanie rozpoznajemy tylko wtedy, gdy mówi o tym tytuł lub slug URL-a.
_FLAT_HINTS = ('mieszkan', 'apartament', 'kawalerk')
_ROOM_HINTS = ('pokoj', 'pokój', 'pokoi', 'stancj')


def resolve_offer_type(offer: dict) -> str:
    """'mieszkanie' albo 'pokoj' — z `offer_type`, a gdy go brak, z tytułu/slugu.

    `offer_type` ustawia scraper z kategorii OLX (11 = pokoje, 15 = mieszkania)
    i mają go tylko oferty znalezione przez API profilu. Reszta rekordów weszła
    listingiem pokoi, więc fallback domyślnie zwraca 'pokoj'.
    """
    raw = offer.get('offer_type')
    if raw in ('mieszkanie', 'pokoj'):
        return raw

    blob = f"{offer.get('title') or ''} {offer.get('id') or ''}".lower()
    for hint in _ROOM_HINTS:
        if hint in blob:
            return 'pokoj'
    for hint in _FLAT_HINTS:
        if hint in blob:
            return 'mieszkanie'
    return 'pokoj'


def _as_date(iso_string: Optional[str]) -> Optional[date]:
    """ISO datetime → date; None gdy pusty albo nieparsowalny."""
    if not iso_string:
        return None
    try:
        return datetime.fromisoformat(str(iso_string).replace('Z', '+00:00')).date()
    except (ValueError, TypeError):
        return None


def _price_at(offer: dict, when: date) -> Optional[int]:
    """Cena obowiązująca w dniu `when` — ostatni wpis z `history_full` do tej daty.

    Bez historii (albo gdy cała jest późniejsza niż `when`) schodzimy na
    `price.current`, bo i tak jest to jedyna znana kwota tej oferty.
    """
    price = offer.get('price') or {}
    best_date, best_price = None, None
    for entry in price.get('history_full') or []:
        entry_date = _as_date(entry.get('date'))
        if entry_date and entry_date <= when:
            if best_date is None or entry_date >= best_date:
                best_date, best_price = entry_date, entry.get('price')
    if best_price:
        return best_price
    current = price.get('current')
    return current or None


def _median(values: List[int]) -> Optional[int]:
    ordered = sorted(v for v in values if v)
    if not ordered:
        return None
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return round((ordered[mid - 1] + ordered[mid]) / 2)


def month_starts(today: date, months: int = WINDOW_MONTHS) -> List[date]:
    """Pierwsze dni kolejnych miesięcy okna, od najstarszego do bieżącego."""
    starts = []
    year, month = today.year, today.month
    for _ in range(months):
        starts.append(date(year, month, 1))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(starts))


def _month_end(start: date, today: date) -> date:
    nxt = date(start.year + (start.month == 12), (start.month % 12) + 1, 1)
    return min(nxt - timedelta(days=1), today)


def _type_stats(offers: List[dict], window_end: date) -> Dict:
    """Licznik + widełki cen dla jednej grupy ofert."""
    prices = []
    for offer in offers:
        last_seen = _as_date(offer.get('last_seen')) or window_end
        price = _price_at(offer, min(last_seen, window_end))
        if price:
            prices.append(price)
    return {
        'count': len(offers),
        'median': _median(prices),
        'min': min(prices) if prices else None,
        'max': max(prices) if prices else None,
    }


def build_scorecard(offers: List[dict], profiles: Dict[str, dict],
                    today: Optional[date] = None) -> Dict:
    """Buduje blok 'scorecard' dla profile_data.json.

    offers    — lista ofert z data/offers.json (wszystkie, nie tylko firmowe)
    profiles  — TRACKED_PROFILES: klucz → {'name', 'url', ...}
    today     — data odniesienia (do testów); domyślnie dziś
    """
    today = today or date.today()
    starts = month_starts(today)
    window_start, window_end = starts[0], today

    name_to_key = {cfg.get('name'): key for key, cfg in profiles.items()}

    # Jeden przebieg po bazie: typ, daty i przypisanie do profilu liczymy raz.
    prepared = []
    for offer in offers:
        prepared.append({
            'raw': offer,
            'type': resolve_offer_type(offer),
            'first': _as_date(offer.get('first_seen')),
            'last': _as_date(offer.get('last_seen')),
            'active': bool(offer.get('active')),
            'key': _profile_key(offer, profiles, name_to_key),
        })

    rows = []
    for key, cfg in profiles.items():
        mine = [p for p in prepared if p['key'] == key]
        in_window = [p for p in mine
                     if p['first'] and p['last']
                     and p['first'] <= window_end and p['last'] >= window_start]

        row = {
            'key': key,
            'name': cfg.get('name', key),
            'url': cfg.get('url', ''),
            'window': {},
            'active': {},
            'spark': {},
        }
        for offer_type in ('mieszkanie', 'pokoj'):
            group = [p for p in in_window if p['type'] == offer_type]
            row['window'][offer_type] = _type_stats(
                [p['raw'] for p in group], window_end)
            row['active'][offer_type] = sum(
                1 for p in mine if p['active'] and p['type'] == offer_type)
            row['spark'][offer_type] = [
                sum(1 for p in group
                    if p['first'] <= _month_end(start, today) and p['last'] >= start)
                for start in starts
            ]
        row['total_window'] = (row['window']['mieszkanie']['count']
                               + row['window']['pokoj']['count'])
        row['total_active'] = row['active']['mieszkanie'] + row['active']['pokoj']
        rows.append(row)

    # Najpierw firmy z największą podażą w oknie — tabela ma się czytać od góry.
    rows.sort(key=lambda r: (-r['total_window'], r['name'].lower()))

    active_rooms = [p for p in prepared if p['active'] and p['type'] == 'pokoj']
    firm_rooms_active = sum(1 for p in active_rooms if p['key'])
    market_median_room = _median(
        [_price_at(p['raw'], today) for p in active_rooms])

    flats_window = sum(r['window']['mieszkanie']['count'] for r in rows)
    top_flat = max(rows, key=lambda r: r['window']['mieszkanie']['count'])

    return {
        'window_months': WINDOW_MONTHS,
        'window_from': window_start.strftime('%d.%m.%Y'),
        'window_to': window_end.strftime('%d.%m.%Y'),
        'month_labels': [s.strftime('%m.%Y') for s in starts],
        'market': {
            'active_rooms': len(active_rooms),
            'firm_rooms_active': firm_rooms_active,
            'firm_rooms_share': (round(100 * firm_rooms_active / len(active_rooms), 1)
                                 if active_rooms else None),
            'median_room': market_median_room,
            'firm_flats_window': flats_window,
            'top_flat_profile': top_flat['name'] if top_flat['window']['mieszkanie']['count'] else None,
            'top_flat_share': (round(100 * top_flat['window']['mieszkanie']['count'] / flats_window)
                               if flats_window else None),
        },
        'max': {
            'mieszkanie_count': max([r['window']['mieszkanie']['count'] for r in rows] or [0]),
            'pokoj_count': max([r['window']['pokoj']['count'] for r in rows] or [0]),
            'median_mieszkanie': max([r['window']['mieszkanie']['median'] or 0 for r in rows] or [0]),
            'median_pokoj': max([r['window']['pokoj']['median'] or 0 for r in rows] or [0]),
        },
        'rows': rows,
    }


def _profile_key(offer: dict, profiles: Dict[str, dict],
                 name_to_key: Dict[str, str]) -> Optional[str]:
    """`profile_name` bywa kluczem albo nazwą wyświetlaną — sprowadź do klucza."""
    raw = offer.get('profile_name')
    if not raw:
        return None
    if raw in profiles:
        return raw
    return name_to_key.get(raw)
