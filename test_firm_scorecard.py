#!/usr/bin/env python3
"""
Testy scorecardu firm (`src/firm_scorecard.py`) — sekcja „Firmy: typy i ceny"
na market_analysis.html.

Pilnuje: rozpoznania typu oferty (z kategorii OLX i z fallbacku po tytule),
okna 5 miesięcy, median liczonych z ceny obowiązującej w oknie, przebiegu
miesięcznego, tła rynkowego i odporności na profil bez ofert.
"""

import sys
from datetime import date

sys.path.insert(0, 'src')

from firm_scorecard import (  # noqa: E402
    build_scorecard, month_starts, resolve_offer_type,
)

TODAY = date(2026, 11, 29)

PROFILES = {
    'alfa': {'name': 'Alfa', 'url': 'https://www.olx.pl/oferty/uzytkownik/alfa/'},
    'beta': {'name': 'Beta', 'url': 'https://www.olx.pl/oferty/uzytkownik/beta/'},
    'pusty': {'name': 'Pusty', 'url': 'https://www.olx.pl/oferty/uzytkownik/pusty/'},
}

passed = 0
failed = 0


def check(label, got, expected):
    global passed, failed
    if got == expected:
        passed += 1
        print(f"   ✅ {label}")
    else:
        failed += 1
        print(f"   ❌ {label}\n      oczekiwano: {expected!r}\n      otrzymano:  {got!r}")


def offer(oid, profile=None, otype=None, title='', price=None, history=None,
          first='2026-08-01T10:00:00+02:00', last='2026-11-20T10:00:00+01:00',
          active=False):
    return {
        'id': oid,
        'title': title,
        'profile_name': profile,
        'offer_type': otype,
        'active': active,
        'first_seen': first,
        'last_seen': last,
        'price': {'current': price, 'history_full': history or []},
    }


def row_of(scorecard, name):
    return next(r for r in scorecard['rows'] if r['name'] == name)


print("\n" + "=" * 70)
print("TEST 1: rozpoznanie typu oferty")
print("=" * 70)
check("offer_type z kategorii OLX 15 → mieszkanie",
      resolve_offer_type({'offer_type': 'mieszkanie', 'title': 'Pokój w centrum'}),
      'mieszkanie')
check("offer_type z kategorii OLX 11 → pokoj",
      resolve_offer_type({'offer_type': 'pokoj', 'title': 'Mieszkanie 3-pokojowe'}),
      'pokoj')
check("brak offer_type + tytuł o pokoju → pokoj",
      resolve_offer_type({'offer_type': None, 'title': 'Przytulny pokój po remoncie'}),
      'pokoj')
check("brak offer_type + 'pokój w mieszkaniu' → pokoj (nie mieszkanie)",
      resolve_offer_type({'offer_type': None,
                          'title': 'Pokój w 3-pokojowym mieszkaniu'}),
      'pokoj')
check("brak offer_type + tytuł o mieszkaniu → mieszkanie",
      resolve_offer_type({'offer_type': None,
                          'title': 'Nowoczesne mieszkanie z balkonem'}),
      'mieszkanie')
check("brak offer_type i tytułu, slug mówi o pokoju → pokoj",
      resolve_offer_type({'offer_type': None, 'title': '',
                          'id': 'wynajme-pokoj-lublin-ID123'}),
      'pokoj')
check("nic nie wiadomo → pokoj (baza to listing stancje-pokoje)",
      resolve_offer_type({'offer_type': None, 'title': '', 'id': 'ID999'}),
      'pokoj')
check("offer_type 'inne' nie przechodzi — rozstrzyga tytuł",
      resolve_offer_type({'offer_type': 'inne', 'title': 'Mieszkanie na Czechowie'}),
      'mieszkanie')

print("\n" + "=" * 70)
print("TEST 2: okno 5 miesięcy")
print("=" * 70)
check("miesiące okna liczone wstecz od dziś",
      [d.isoformat() for d in month_starts(TODAY)],
      ['2026-07-01', '2026-08-01', '2026-09-01', '2026-10-01', '2026-11-01'])
check("okno przechodzi przez przełom roku",
      [d.isoformat() for d in month_starts(date(2027, 2, 3))],
      ['2026-10-01', '2026-11-01', '2026-12-01', '2027-01-01', '2027-02-01'])

offers = [
    # Alfa: mieszkanie w oknie, pokój w oknie, pokój sprzed okna (odpada)
    offer('a1', 'Alfa', 'mieszkanie', price=2500,
          first='2026-07-10T10:00:00+02:00', last='2026-09-10T10:00:00+02:00'),
    offer('a2', 'Alfa', 'mieszkanie', price=1900,
          first='2026-08-01T10:00:00+02:00', last='2026-11-29T10:00:00+01:00',
          active=True),
    offer('a3', 'Alfa', 'pokoj', price=800,
          first='2026-09-01T10:00:00+02:00', last='2026-11-29T10:00:00+01:00',
          active=True),
    offer('a4', 'Alfa', 'pokoj', price=700,
          first='2026-02-01T10:00:00+01:00', last='2026-06-15T10:00:00+02:00'),
    # Beta: pokoje, jeden bez offer_type (fallback po tytule)
    offer('b1', 'Beta', 'pokoj', price=1000,
          first='2026-07-05T10:00:00+02:00', last='2026-10-05T10:00:00+02:00'),
    offer('b2', 'Beta', None, title='Przytulny pokój blisko UMCS', price=600,
          first='2026-10-01T10:00:00+02:00', last='2026-11-29T10:00:00+01:00',
          active=True),
    # Oferta prywatna (bez profilu) — liczy się tylko do tła rynkowego
    offer('p1', None, None, title='Pokój u właściciela', price=1200,
          first='2026-10-01T10:00:00+02:00', last='2026-11-29T10:00:00+01:00',
          active=True),
]
sc = build_scorecard(offers, PROFILES, today=TODAY)

check("oferta zakończona przed oknem nie wchodzi do liczników",
      row_of(sc, 'Alfa')['window']['pokoj']['count'], 1)
check("mieszkania Alfy w oknie", row_of(sc, 'Alfa')['window']['mieszkanie']['count'], 2)
check("oferta bez offer_type trafia do pokoi Bety",
      row_of(sc, 'Beta')['window']['pokoj']['count'], 2)
check("profil bez ofert nie wywraca budowania",
      row_of(sc, 'Pusty')['total_window'], 0)
check("profil bez ofert nie ma median",
      row_of(sc, 'Pusty')['window']['pokoj']['median'], None)

print("\n" + "=" * 70)
print("TEST 3: ceny — mediana, widełki, cena z historii")
print("=" * 70)
check("mediana mieszkań Alfy (2500, 1900)",
      row_of(sc, 'Alfa')['window']['mieszkanie']['median'], 2200)
check("widełki mieszkań Alfy",
      (row_of(sc, 'Alfa')['window']['mieszkanie']['min'],
       row_of(sc, 'Alfa')['window']['mieszkanie']['max']), (1900, 2500))
check("mediana pokoi Bety (1000, 600)",
      row_of(sc, 'Beta')['window']['pokoj']['median'], 800)

# Cena bierze się z history_full obowiązującej w oknie, nie z price.current,
# gdy oferta zeszła z rynku przed końcem okna.
historia = build_scorecard([
    offer('h1', 'Alfa', 'pokoj', price=1500, history=[
        {'price': 1200, 'date': '2026-07-02T10:00:00+02:00'},
        {'price': 900, 'date': '2026-08-20T10:00:00+02:00'},
        {'price': 1500, 'date': '2026-12-20T10:00:00+01:00'},  # po oknie
    ], first='2026-07-02T10:00:00+02:00', last='2026-09-30T10:00:00+02:00'),
], PROFILES, today=TODAY)
check("cena z ostatniego wpisu historii w oknie (nie z price.current)",
      row_of(historia, 'Alfa')['window']['pokoj']['median'], 900)

brak_historii = build_scorecard([
    offer('h2', 'Alfa', 'pokoj', price=1111, history=[]),
], PROFILES, today=TODAY)
check("brak historii → fallback na price.current",
      row_of(brak_historii, 'Alfa')['window']['pokoj']['median'], 1111)

print("\n" + "=" * 70)
print("TEST 4: przebieg miesięczny (sparkline)")
print("=" * 70)
check("sparkline ma tyle punktów, ile miesięcy okna",
      len(row_of(sc, 'Alfa')['spark']['pokoj']), 5)
check("pokój Alfy od września widoczny w 3 ostatnich miesiącach",
      row_of(sc, 'Alfa')['spark']['pokoj'], [0, 0, 1, 1, 1])
check("mieszkania Alfy: lipiec 1, sierpień–wrzesień 2, potem 1",
      row_of(sc, 'Alfa')['spark']['mieszkanie'], [1, 2, 2, 1, 1])
check("etykiety miesięcy zgodne z oknem",
      sc['month_labels'], ['07.2026', '08.2026', '09.2026', '10.2026', '11.2026'])

print("\n" + "=" * 70)
print("TEST 5: tło rynkowe i sortowanie")
print("=" * 70)
check("czynne pokoje liczone z całego rynku, też prywatne",
      sc['market']['active_rooms'], 3)
check("czynne pokoje firmowe", sc['market']['firm_rooms_active'], 2)
check("udział firm w podaży pokoi", sc['market']['firm_rooms_share'], 66.7)
check("mediana pokoju na rynku (800, 600, 1200)", sc['market']['median_room'], 800)
check("mieszkania firmowe w oknie", sc['market']['firm_flats_window'], 2)
check("firma z największą liczbą mieszkań", sc['market']['top_flat_profile'], 'Alfa')
check("udział tej firmy w mieszkaniach firmowych", sc['market']['top_flat_share'], 100)
check("wiersze posortowane malejąco po podaży w oknie",
      [r['name'] for r in sc['rows']], ['Alfa', 'Beta', 'Pusty'])
check("maksima do skalowania słupków",
      (sc['max']['pokoj_count'], sc['max']['median_pokoj']), (2, 800))

pusty_rynek = build_scorecard([], PROFILES, today=TODAY)
check("pusta baza nie wywraca generatora",
      (pusty_rynek['market']['active_rooms'], pusty_rynek['market']['median_room'],
       pusty_rynek['market']['firm_rooms_share']), (0, None, None))

print("\n" + "=" * 70)
print(f"WYNIK: {passed} zaliczonych, {failed} niezaliczonych")
print("=" * 70)
sys.exit(1 if failed else 0)
