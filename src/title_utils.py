"""
Porównywanie tytułów ogłoszeń OLX — jedno źródło prawdy dla scrapera i main.py.

Ta sama oferta ma u nas dwa źródła tytułu: listing podaje „X", a og:title strony
oferty „X Lublin" (OLX dokleja miasto). Do 25.12.2026 ignorował to tylko scraper,
a main.py zapisywał każdy przeskok między źródłami jako zmianę tytułu — ok. 90%
wpisów w title_versions było fałszywych.
"""

import re

_CITY_SUFFIX = re.compile(r'(?:[\s,–-]+lublin)+$')


def normalize_title(title: str) -> str:
    """Postać do porównań: bez wielkości liter, zbędnych spacji i „Lublin" na końcu.

    Dopisek bywa podwojony („… Lublin Lublin"), gdy wynajmujący sam kończy tytuł
    nazwą miasta — ścinamy wszystkie powtórzenia, żeby oba źródła dały to samo.
    """
    text = ' '.join((title or '').lower().split())
    return _CITY_SUFFIX.sub('', text).rstrip(' ,–-') or text


def titles_differ(old: str, new: str) -> bool:
    """Czy to realna zmiana tytułu? Brak któregoś z tytułów = nie wiadomo = nie."""
    o, n = normalize_title(old), normalize_title(new)
    return bool(o) and bool(n) and o != n


def cleaner_title(a: str, b: str) -> str:
    """Z dwóch zapisów TEGO SAMEGO tytułu — ten bez dopisku OLX (krótszy)."""
    return b if b and len(b) < len(a) else a


def collapse_title_versions(versions: list) -> list:
    """Skleja sąsiednie wersje różniące się tylko dopiskiem miasta.

    Zostają same realne zmiany; okres sklejonej wersji to pierwszy `first_seen`
    i ostatni `last_seen`. Nie modyfikuje wejścia.
    """
    result = []
    for version in versions or []:
        if result and not titles_differ(result[-1].get('title'), version.get('title')):
            last = result[-1]
            last['title'] = cleaner_title(last.get('title') or '', version.get('title') or '')
            last['last_seen'] = version.get('last_seen')
        else:
            result.append(dict(version))
    return result
