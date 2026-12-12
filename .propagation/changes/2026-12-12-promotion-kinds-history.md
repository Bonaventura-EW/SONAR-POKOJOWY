---
id: 2026-12-12-promotion-kinds-history
repo: Bonaventura-EW/SONAR-POKOJOWY
family: sonar
date: 2026-12-12
category: feature
what: Rodzaje promocji ofert firmowych (wyróżnienie 3/7/30 dni, strona główna 7 dni) z HISTORIĄ odcinków w czasie oraz rodzaje odświeżeń (płatne/automatyczne/darmowe), pokazane jako plakietki z licznikiem dni, pierścień na pinezce, oś czasu 30 dni na karcie i dzienny wykres profilu.
why: API nie podaje daty startu ani końca promocji, tylko produkt — bez własnej historii nie da się powiedzieć, jak długo i jak często firma płaci za widoczność. SZPERACZ zapisuje bieżący typ; tu dochodzi oś czasu.
how: Klasyfikacja przeniesiona z SZPERACZA (`promotions_applied` → topadN/homepageN, `premium_ad_page` to nie promocja, `pushup_time` = data odświeżenia → płatne/auto). Różnica: lista WSZYSTKICH aktywnych produktów zamiast jednego typu, a `promo_history` [{kind, from, to}] wydłuża odcinek przy każdym skanie (przerwa > 2 dni = nowy zakup). „Zostało X dni" liczone od pierwszej obserwacji odcinka — szacunek, oznaczony w tooltipie.
surface: src/promotion_tracker.py, src/scraper.py (scrape_all_profiles → profile_promotions), src/main.py (_apply_profile_promotions), src/profile_generator.py, docs/profile_tracker.html
generality: family
propagate: maybe
commit: (uzupełnić po merge'u)
---

# Kontekst

Pomysł i klasyfikacja: SZPERACZ, `.propagation/changes/2026-12-12-category-api-promotion-kinds.md`.
Dla SZPERACZA wartościowa jest tylko warstwa historii (`promo_history`, `apply_promotion`,
`active_with_days_left`) i widoki B/C — klasyfikację już ma.

Pułapka: gdy skan profili zwróci 0 ofert (awaria API), NIE czyść `promo_active` — inaczej
jeden zły skan urywa wszystkie odcinki i kolejny skan otwiera je jako nowe zakupy.
