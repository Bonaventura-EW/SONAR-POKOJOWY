"""
Czyści fałszywe zmiany tytułu z data/offers.json (2026-12-25).

Skleja sąsiednie wpisy title_versions różniące się tylko dopiskiem „Lublin"
z og:title i przelicza title_change_count / title_changed_at. Idempotentny.
Zmieniane pola trafiają wcześniej do data/backups/title_versions.backup_<ts>.json.gz.

Użycie:  python scripts/cleanup_title_versions.py [--apply]   (bez --apply: podgląd)
Potem:   cd src && python map_generator.py
"""

import argparse
import gzip
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))

from shared_utils import DATA_DIR, OFFERS_FILE, TZ, write_json_atomic  # noqa: E402
from title_utils import collapse_title_versions  # noqa: E402

FIELDS = ('title', 'title_versions', 'title_change_count', 'title_changed_at')


def clean_offer(offer: dict) -> bool:
    """Poprawia rekord w miejscu. Zwraca True, gdy coś się zmieniło."""
    versions = offer.get('title_versions') or []
    clean = collapse_title_versions(versions)
    if clean == versions:
        return False
    offer['title_versions'] = clean
    offer['title'] = clean[-1]['title']
    offer['title_change_count'] = len(clean) - 1
    offer['title_changed_at'] = clean[-1]['first_seen'] if len(clean) > 1 else None
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true', help='zapisz zmiany (domyślnie podgląd)')
    args = parser.parse_args()

    with open(OFFERS_FILE, 'r', encoding='utf-8') as f:
        database = json.load(f)

    backup = {}
    before = after = 0
    for offer in database['offers']:
        original = {k: offer[k] for k in FIELDS if k in offer}
        before += offer.get('title_change_count', 0)
        if clean_offer(offer):
            backup[offer['id']] = original
        after += offer.get('title_change_count', 0)

    print(f"Oferty do poprawy: {len(backup)} z {len(database['offers'])}")
    print(f"Zmiany tytułu: {before} → {after}")
    if not args.apply or not backup:
        return

    stamp = datetime.now(TZ).strftime('%Y%m%d_%H%M%S')
    path = DATA_DIR / 'backups' / f'title_versions.backup_{stamp}.json.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        json.dump(backup, f, ensure_ascii=False)
    write_json_atomic(OFFERS_FILE, database)
    print(f"Zapisano. Backup: {path.name}")


if __name__ == '__main__':
    main()
