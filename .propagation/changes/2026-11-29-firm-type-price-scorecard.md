---
id: 2026-11-29-firm-type-price-scorecard
repo: Bonaventura-EW/SONAR-POKOJOWY
family: sonar
date: 2026-11-29
category: feature
what: Scorecard śledzonych profili firmowych — ile każda firma ma mieszkań, ile pokoi i po ile, w jednej tabeli z tłem rynkowym.
why: Podział oferty firmy na typy i jej poziom cenowy dało się odczytać tylko przez przeklikanie dziesięciu zakładek profili, a i tak bez porównania do rynku. Pytanie „ile X ma mieszkań a ile pokoi i jakie są widełki" wymagało ręcznego liczenia z data/offers.json.
how: Nowy moduł src/firm_scorecard.py liczy per profil per typ: ogłoszenia w obrocie w oknie 5 miesięcy, medianę i widełki cen (cena brana z price.history_full na koniec okna, nie z price.current), stan czynny dziś i przebieg miesięczny do sparkline'a. Dokłada tło rynkowe (mediana pokoju i udział firm liczone z WSZYSTKICH ofert, też prywatnych). profile_generator.py wkłada wynik do docs/profile_data.json pod 'scorecard', a market_analysis.html renderuje tabelę ze słupkami w komórkach i znacznikiem mediany rynku. Typ oferty bierze się z kategorii OLX (offer_type), a rekordy bez tego pola rozstrzyga tytuł z domyślną klasą „pokój" (baza to listing stancje-pokoje).
surface: src/firm_scorecard.py, src/profile_generator.py, docs/market_analysis.html, test_firm_scorecard.py
generality: family
propagate: maybe
commit:
---
Dla braci, którzy śledzą profile sprzedających i mają w ofertach więcej niż jedną
kategorię (pokoje/mieszkania/działki/domy): wzorzec jest przenośny jeden do jednego —
zmienia się tylko lista typów i źródło pola kategorii.

Dwie decyzje, które warto przenieść razem z kodem:

1. **Mediana z ceny obowiązującej w oknie, nie z ostatniej znanej.** Oferta, która
   zeszła z rynku we wrześniu, wchodzi do statystyki z ceną z września. Inaczej
   mediana „na dziś" miesza ceny z różnych epok rynku.
2. **Kolory typów przeszły walidację na daltonizm.** Repo'wa para z offer_tagger.TAGS
   (pokój #3b82f6, mieszkanie #8b5cf6) ma dla deuteranopii ΔE 1,3 przy progu 8 —
   na wykresie to jeden kolor. Pokoje poszły na amber #d1891c (ΔE 33,8), fiolet
   mieszkań został. Jeśli brat ma podobną parę niebieski/fioletowy w legendzie
   kategorii, ma ten sam problem i jeszcze o tym nie wie.

Tło rynkowe celowo liczy się z pełnej bazy, nie z samych ofert firmowych — bez tego
nie da się powiedzieć, czy firma jest droga, czy po prostu rynek jest drogi.
