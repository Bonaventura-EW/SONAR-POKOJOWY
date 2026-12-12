#!/usr/bin/env python3
"""Testy src/promotion_tracker.py — rodzaje promocji i odświeżeń z API v1 profili."""
import sys
sys.path.insert(0, 'src')
import promotion_tracker as pt


def check(name, got, want):
    ok = got == want
    print(f"{'✅' if ok else '❌'} {name}: {got!r}" + ('' if ok else f" (oczekiwano {want!r})"))
    return ok


def main():
    ok = True
    # 1. promotions_applied: topad7 + homepage7 + pushup_automatic w pakiecie
    info = pt.classify_api_promotion({
        'promotion': {'top_ad': True, 'options': ['bundle_optimum']},
        'promotions_applied': {'bundle_optimum': ['topad7', 'homepage7', 'pushup_automatic']},
        'pushup_time': '2026-12-10T08:00:00+01:00',
        'last_refresh_time': '2026-12-10T08:00:00+01:00',
        'created_time': '2026-12-01T10:00:00+01:00',
    })
    ok &= check('kinds pakietu', info['kinds'], ['homepage', 'topad7'])
    ok &= check('pakiet', info['package'], 'optimum')
    ok &= check('odświeżenie auto', pt.refresh_kind(info), ('2026-12-10', 'auto'))

    # 2. premium_ad_page to NIE promocja; samo pushup = płatne odświeżenie
    info2 = pt.classify_api_promotion({
        'promotion': {'premium_ad_page': True, 'b2c_ad_page': True, 'options': ['pushup']},
        'pushup_time': '2026-12-09T10:00:00+01:00',
        'last_refresh_time': '2026-12-09T10:00:00+01:00',
        'created_time': '2026-11-01T10:00:00+01:00',
    })
    ok &= check('premium_ad_page bez promocji', info2['kinds'], [])
    ok &= check('odświeżenie płatne', pt.refresh_kind(info2), ('2026-12-09', 'paid'))

    # 3. odświeżenie bez pushup_time tego dnia = darmowe; ≈created = brak
    ok &= check('odświeżenie darmowe', pt.refresh_kind({
        'last_refresh_time': '2026-12-05T10:00:00+01:00',
        'created_time': '2026-11-05T10:00:00+01:00', 'pushup_time': '2026-11-20T10:00:00+01:00'}),
        ('2026-12-05', 'free'))
    ok &= check('nieodświeżana', pt.refresh_kind({
        'last_refresh_time': '2026-12-05T10:20:00+01:00',
        'created_time': '2026-12-05T10:00:00+01:00'}), None)

    # 4. fallback promoted_ad_30 z options
    ok &= check('fallback options', pt.classify_api_promotion(
        {'promotion': {'top_ad': True, 'options': ['promoted_ad_30']}})['kinds'], ['topad30'])

    # 5. historia: ciągłość, przerwa > 2 dni = nowy zakup
    offer = {}
    pt.apply_promotion(offer, {'kinds': ['topad7']}, '2026-12-01')
    pt.apply_promotion(offer, {'kinds': ['topad7']}, '2026-12-03')
    pt.apply_promotion(offer, {'kinds': []}, '2026-12-04')
    pt.apply_promotion(offer, {'kinds': ['topad7']}, '2026-12-10')
    ok &= check('historia odcinków', offer['promo_history'], [
        {'kind': 'topad7', 'from': '2026-12-01', 'to': '2026-12-03'},
        {'kind': 'topad7', 'from': '2026-12-10', 'to': '2026-12-10'}])
    ok &= check('dni do końca', pt.active_with_days_left(offer, '2026-12-12'),
                [{'kind': 'topad7', 'since': '2026-12-10', 'days': 7, 'days_left': 5}])

    print('\n' + ('✅ Wszystkie testy OK' if ok else '❌ Są błędy'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
