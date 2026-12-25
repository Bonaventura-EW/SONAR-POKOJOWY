"""Testy: uszkodzona baza przerywa skan + dopisek „Lublin" nie jest zmianą tytułu (2026-12-25)."""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'src'))

import api_generator  # noqa: E402
from main import DatabaseCorruptedError, SonarPokojowy  # noqa: E402
from scraper import OLXScraper  # noqa: E402
from title_utils import collapse_title_versions, titles_differ  # noqa: E402

failures = []


def check(name, ok):
    print(f"   {'✅' if ok else '❌'} {name}")
    if not ok:
        failures.append(name)


def test_corrupted_database():
    print("\n🧪 Uszkodzony offers.json przerywa skan")
    cwd = os.getcwd()
    tmp = Path(tempfile.mkdtemp())
    try:
        for d in ('src', 'data', 'docs/api'):
            (tmp / d).mkdir(parents=True)
        os.chdir(tmp / 'src')  # ścieżki w main.py są względne wobec src/
        db = tmp / 'data' / 'offers.json'
        cases = {
            'konflikt gita': b'<<<<<<< HEAD\n{"offers": []}',
            'uciety zapis': b'{"offers": [{"id": "a"',
            'pusty plik': b'',
            'zle UTF-8': b'{"offers": ["\xff"]}',
            'brak listy offers': b'{"last_scan": null}',
        }
        for name, content in cases.items():
            db.write_bytes(content)
            try:
                SonarPokojowy(data_file=str(db))
                raised = False
            except DatabaseCorruptedError:
                raised = True
            check(f"{name}: wyjątek, plik nietknięty", raised and db.read_bytes() == content)

        last = json.loads((tmp / 'data' / 'scan_history.json').read_text(encoding='utf-8'))[-1]
        check('scan_history: status failed + DB_CORRUPTED',
              last['status'] == 'failed' and last['errors'][0]['message'].startswith('DB_CORRUPTED'))

        api_generator.APIGenerator().generate_all()
        status = json.loads((tmp / 'docs' / 'api' / 'status.json').read_text(encoding='utf-8'))
        check('status.json: down + alert krytyczny',
              status['status']['current'] == 'down' and not status['status']['isHealthy']
              and any(a['type'] == 'database_corrupted' for a in status['alerts']))

        db.unlink()
        check('brak pliku = pusta baza (świeży start)',
              SonarPokojowy(data_file=str(db)).database['offers'] == [])
    finally:
        os.chdir(cwd)
        shutil.rmtree(tmp, ignore_errors=True)


def test_titles():
    print("\n🧪 Dopisek „Lublin\" nie jest zmianą tytułu")
    same = [('Pokój LSM', 'Pokój LSM Lublin'), ('Pokój Lublin', 'Pokój Lublin Lublin'),
            ('Pokój, ', 'Pokój, Lublin'), ('POKÓJ  lsm', 'Pokój LSM'), ('Lublin', 'Lublin'), ('', 'Pokój')]
    for a, b in same:
        check(f"to samo: {a!r} / {b!r}", not titles_differ(a, b) and not titles_differ(b, a))
    for a, b in [('Pokój LSM', 'Pokój Czechów'), ('Pokój w Lublinie', 'Pokój'),
                 ('Pokój ul. Zana 5', 'Pokój ul. Zana 6 Lublin')]:
        check(f"zmiana: {a!r} / {b!r}", titles_differ(a, b))
    check('scraper używa tej samej reguły',
          not OLXScraper._listing_title_changed({'title': 'A Lublin Lublin'}, {'title': 'A Lublin'}))

    v = [{'title': 'A Lublin', 'first_seen': '1', 'last_seen': '2'},
         {'title': 'A', 'first_seen': '3', 'last_seen': '4'},
         {'title': 'B Lublin', 'first_seen': '5', 'last_seen': '6'},
         {'title': 'B', 'first_seen': '7', 'last_seen': None}]
    out = collapse_title_versions(v)
    check('sklejanie wersji', out == [{'title': 'A', 'first_seen': '1', 'last_seen': '4'},
                                      {'title': 'B', 'first_seen': '5', 'last_seen': None}])
    check('idempotentne, wejście nietknięte', collapse_title_versions(out) == out and len(v) == 4)


def test_update_offer():
    print("\n🧪 _update_existing_offer: przeskok źródła tytułu vs realna edycja")
    source = json.loads((ROOT / 'data' / 'offers.json').read_text(encoding='utf-8'))['offers']
    offer = next(o for o in source if o.get('active') and o.get('title') and o.get('title_versions'))
    cwd = os.getcwd()
    tmp = Path(tempfile.mkdtemp())
    try:
        (tmp / 'src').mkdir()
        (tmp / 'data').mkdir()
        os.chdir(tmp / 'src')
        proc = SonarPokojowy(data_file=str(tmp / 'data' / 'offers.json'))

        def run(existing_title, new_title):
            existing = json.loads(json.dumps(offer))
            existing.update(title=existing_title, title_change_count=0, title_changed_at=None,
                            title_versions=[{'title': existing_title, 'first_seen': offer['first_seen'],
                                             'last_seen': None}])
            new = json.loads(json.dumps(existing))
            new['title'] = new_title
            proc._update_existing_offer(existing, new)
            return existing

        e = run('Pokój LSM', 'Pokój LSM Lublin')
        check('X → X Lublin: bez zmiany', e['title'] == 'Pokój LSM' and e['title_change_count'] == 0)
        e = run('Pokój LSM Lublin', 'Pokój LSM')
        check('X Lublin → X: czystszy zapis, bez zmiany',
              e['title'] == e['title_versions'][-1]['title'] == 'Pokój LSM'
              and e['title_change_count'] == 0 and len(e['title_versions']) == 1)
        e = run('Pokój LSM', 'Pokój Czechów Lublin')
        check('realna edycja liczona', e['title_change_count'] == 1 and len(e['title_versions']) == 2)
    finally:
        os.chdir(cwd)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    test_corrupted_database()
    test_titles()
    test_update_offer()
    if failures:
        print(f"\n❌ NIEPOWODZENIA ({len(failures)}): {', '.join(failures)}")
        sys.exit(1)
    print("\n✅ Wszystkie testy OK")
