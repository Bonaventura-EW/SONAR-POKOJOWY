#!/usr/bin/env python3
"""
Rodzaje promocji i odświeżeń ofert firmowych z API v1 OLX (od 2026-12-12).

Logika klasyfikacji przeniesiona z repo-brata SZPERACZ
(`scraper.classify_api_promotion` / `refresh_kind`), dopasowana do naszego
modelu danych: zamiast jednego „głównego" typu trzymamy LISTĘ aktywnych
produktów (oferta potrafi mieć jednocześnie wyróżnienie i stronę główną).

Źródło prawdy: `promotions_applied` z rekordu API — lista KUPIONYCH produktów
z czasem trwania, np. {"bundle_optimum": ["topad7", "pushup_automatic"]}.
  topadN     → wyróżnienie N dni (3/7/30)
  homepageN  → strona główna N dni
  pushup / pushup_automatic → PŁATNE ODŚWIEŻENIE, nie promocja widoczności
  ad_page_customized (flaga `premium_ad_page`) → płatny wygląd strony, NIE promocja

API NIE podaje daty startu ani końca promocji, tylko produkt. Dlatego historię
budujemy sami: odcinek {kind, from, to} startuje w dniu, w którym skan pierwszy
raz zobaczył produkt, i wydłuża się przy kolejnych skanach.
"""

import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

_TOPAD_RE = re.compile(r"^topad(\d+)$")
_HOMEPAGE_RE = re.compile(r"^homepage(\d+)$")
_PROMOTED_AD_RE = re.compile(r"^promoted_ad_(\d+)$")

# Kolejność ważności (wariant A: kolor pierścienia pinezki = pierwszy aktywny)
KIND_ORDER = ('homepage', 'topad30', 'topad7', 'topad3', 'topad', 'highlight', 'urgent')

# Przerwa (w dniach) między obserwacjami, po której ten sam produkt liczymy
# jako NOWY zakup. Profile skanujemy 3×/dobę; 2 dni tolerują nieudany skan.
CONTINUITY_GAP_DAYS = 2

REFRESH_KINDS = ('auto', 'paid', 'free')


def classify_api_promotion(ad: Dict) -> Dict:
    """Aktywne produkty promocyjne rekordu API.

    Zwraca {'kinds': [...], 'package': str|None, 'products': [...],
    'pushup_time': str|None}. `kinds` to klucze w formacie `topadN`,
    `homepageN`; awaryjnie (bez `promotions_applied`) `topadN` z
    `promotion.options` (promoted_ad_N), `topad`, `highlight`, `urgent`.
    """
    promotion = ad.get('promotion') or {}
    applied = ad.get('promotions_applied')
    products = set()
    package = None
    if isinstance(applied, dict):
        for key, vals in applied.items():
            products.update(v for v in (vals or []) if isinstance(v, str))
            if package is None and key.startswith('bundle_'):
                package = key[len('bundle_'):]
    days_from_options = None
    for opt in promotion.get('options') or []:
        opt = str(opt).lower()
        if package is None and opt.startswith('bundle_'):
            package = opt[len('bundle_'):]
        m = _PROMOTED_AD_RE.match(opt)
        if m:
            days_from_options = int(m.group(1))
        if opt == 'pushup':
            products.add('pushup')

    kinds = set()
    for p in products:
        m = _TOPAD_RE.match(p)
        if m:
            kinds.add(f'topad{int(m.group(1))}')
        m = _HOMEPAGE_RE.match(p)
        if m:
            kinds.add('homepage')
    if not any(k.startswith('topad') for k in kinds) and promotion.get('top_ad'):
        kinds.add(f'topad{days_from_options}' if days_from_options else 'topad')
    if not kinds and promotion.get('highlighted'):
        kinds.add('highlight')
    if not kinds and promotion.get('urgent'):
        kinds.add('urgent')

    return {
        'kinds': sort_kinds(kinds),
        'package': package,
        'products': sorted(products),
        'pushup_time': ad.get('pushup_time') or None,
        'last_refresh_time': ad.get('last_refresh_time') or None,
        'created_time': ad.get('created_time') or None,
    }


def sort_kinds(kinds) -> List[str]:
    def rank(k):
        return KIND_ORDER.index(k) if k in KIND_ORDER else len(KIND_ORDER)
    return sorted(kinds, key=lambda k: (rank(k), k))


def kind_days(kind: str) -> Optional[int]:
    """Czas trwania produktu w dniach (homepage = 7 — jedyny wariant OLX)."""
    if kind == 'homepage':
        return 7
    m = re.match(r'^topad(\d+)$', kind or '')
    return int(m.group(1)) if m else None


def refresh_kind(info: Dict) -> Optional[tuple]:
    """(data 'YYYY-MM-DD', rodzaj) ostatniego odświeżenia albo None.

      auto — automatyczne z pakietu (`pushup_automatic`)
      paid — jednorazowe płatne podbicie (`pushup_time` tego samego dnia)
      free — bez płatnego podbicia (np. przedłużenie po 30 dniach)
    `last_refresh_time` jest zawsze; dla nigdy nieodświeżanej oferty to
    ≈ czas utworzenia (< 1 h różnicy) → brak odświeżenia.
    """
    lr = info.get('last_refresh_time')
    if not lr:
        return None
    created = info.get('created_time')
    try:
        if created:
            d = abs((datetime.fromisoformat(lr) - datetime.fromisoformat(created)).total_seconds())
            if d < 3600:
                return None
    except (ValueError, TypeError):
        pass
    day = str(lr)[:10]
    pt = info.get('pushup_time')
    if pt and str(pt)[:10] == day:
        return day, ('auto' if 'pushup_automatic' in (info.get('products') or []) else 'paid')
    return day, 'free'


def apply_promotion(offer: Dict, info: Dict, today: str) -> None:
    """Zapisuje stan bieżący i historię promocji w rekordzie oferty.

    Pola: `promo_active` (lista kinds), `promo_package`, `promo_checked`,
    `promo_history` [{kind, from, to}], `refresh_kinds` {data: rodzaj}.
    """
    kinds = info.get('kinds') or []
    offer['promo_active'] = list(kinds)
    offer['promo_package'] = info.get('package')
    offer['promo_checked'] = today

    history = offer.setdefault('promo_history', [])
    today_d = date.fromisoformat(today)
    for kind in kinds:
        last = next((s for s in reversed(history) if s.get('kind') == kind), None)
        if last:
            gap = (today_d - date.fromisoformat(last['to'])).days
            if gap <= CONTINUITY_GAP_DAYS:
                if last['to'] < today:
                    last['to'] = today
                continue
        history.append({'kind': kind, 'from': today, 'to': today})

    rk = refresh_kind(info)
    if rk:
        day, kind = rk
        kinds_map = offer.setdefault('refresh_kinds', {})
        kinds_map.setdefault(day, kind)


def clear_promotion(offer: Dict, today: str) -> None:
    """Oferta firmowa nieobecna w skanie profilu — nic nie jest aktywne."""
    if offer.get('promo_active'):
        offer['promo_active'] = []
        offer['promo_checked'] = today


def active_with_days_left(offer: Dict, today: str) -> List[Dict]:
    """Aktywne produkty z szacowaną liczbą pozostałych dni (od pierwszej
    obserwacji bieżącego odcinka). Szacunek: API nie podaje startu."""
    out = []
    today_d = date.fromisoformat(today)
    hist = offer.get('promo_history') or []
    for kind in offer.get('promo_active') or []:
        seg = next((s for s in reversed(hist) if s.get('kind') == kind), None)
        since = seg['from'] if seg else today
        days = kind_days(kind)
        left = None
        if days:
            end = date.fromisoformat(since) + timedelta(days=days)
            left = max(0, (end - today_d).days)
        out.append({'kind': kind, 'since': since, 'days': days, 'days_left': left})
    return out
