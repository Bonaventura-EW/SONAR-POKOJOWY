---
id: 2026-12-25-db-corruption-guard-and-title-suffix
repo: Bonaventura-EW/SONAR-POKOJOWY
family: sonary
date: 2026-12-25
category: bugfix
what: Nieczytelny offers.json przerywa skan zamiast tworzyć pustą bazę, a dopisek miasta z og:title nie liczy się jako zmiana tytułu.
why: Uszkodzony plik kasował po cichu całą historię ofert (status completed); ok. 90% zapisanych zmian tytułu było przeskokiem między tytułem z listingu („X") a og:title („X Lublin").
how: _load_database rzuca DatabaseCorruptedError, __init__ loguje skan failed z DB_CORRUPTED, a api_generator robi z tego krytyczny alert. Porównanie tytułów trafiło do wspólnego title_utils.py (ścina powtórzone „Lublin" na końcu); skrypt cleanup_title_versions.py skleja stare fałszywe wpisy z backupem.
surface: src/main.py, src/scraper.py, src/api_generator.py, src/title_utils.py, scripts/cleanup_title_versions.py
generality: family
propagate: yes
commit: patrz PR z 2026-12-25
---

Sprawdź też u siebie, czy istnieje quick_scan.py: zeruje bazę i zapisuje tylko oferty
z 5 stron. U nas usunięty. Dopisek miasta w title_utils jest wpisany na sztywno (Lublin).
