import json
from math import ceil

import pytest

from clinicstock.carton_budget.service import evaluate
from clinicstock.pipeline import read_warehouse, room_surplus, run


def request(sku='W1', **changes):
    return dict(sku=sku, store='门诊', pack=10, case_cost=850, on_hand=14, inbound=0, forecast=65, buffer=9,
                validated=True, critical=False, cold_capacity=100, min_term_days=4) | changes


def test_room_surplus_offsets_demand_side_gap():
    row = evaluate([request(room_units=20)], money=10000)['records'][0]
    assert row['room_units'] == 20
    assert row['deducted'] == 20
    assert row['shortage'] == 65 + 9 - 14 - 20
    assert row['room_cover_days'] == round(7 * 20 / 65, 1)


def test_warehouse_buffer_floor_is_never_offset():
    row = evaluate([request(on_hand=2, forecast=0, buffer=9, room_units=50)], money=10000)['records'][0]
    assert row['deducted'] == 0
    assert row['shortage'] == 7
    assert row['room_cover_days'] is None


def test_surplus_offsets_only_demand_part_when_warehouse_below_buffer():
    row = evaluate([request(on_hand=2, forecast=65, buffer=9, room_units=20)], money=10000)['records'][0]
    assert row['deducted'] == 20
    assert row['shortage'] == 7 + 45
    assert row['shortage'] >= 7


def test_critical_supply_never_offsets_room_surplus():
    row = evaluate([request(critical=True, room_units=50)], money=10000)['records'][0]
    assert row['critical'] and row['deducted'] == 0
    assert row['shortage'] == 60


def test_surplus_beyond_gap_deducts_only_up_to_gap():
    row = evaluate([request(room_units=500)], money=10000)['records'][0]
    assert row['deducted'] == 60
    assert row['shortage'] == 0
    assert row['requested_cases'] == 0


def test_room_units_defaults_to_zero_and_validates_range():
    assert evaluate([request()], money=10000)['records'][0]['room_units'] == 0
    for bad in (-1, 100001, 'x', 1.5, None):
        result = evaluate([request(room_units=bad)], money=10000)
        assert result['accepted_count'] == 0
        assert result['errors'][0]['field'] == 'carton_budget.room_units'


def test_same_budget_rerun_keeps_identical_case_counts():
    items = [request(room_units=20), request('W2', critical=True, room_units=30), request('W3', room_units=7)]
    first = evaluate(items, money=2600)['records']
    assert first == evaluate(items, money=2600)['records']
    replayed = evaluate(list(reversed(items)), money=2600)['records']
    assert [(row['sku'], row['allocated_cases']) for row in replayed] == \
           [(row['sku'], row['allocated_cases']) for row in first]


def test_closed_outage_and_return_day_surplus_not_counted():
    sessions = [
        {'store': '东区诊室', 'sku': 'A', 'day': 10, 'reason': 'COMPLETE_DAY', 'closing_units': 33},
        {'store': '东区诊室', 'sku': 'A', 'day': 11, 'reason': 'CLOSED_SESSION', 'closing_units': 70},
        {'store': '东区诊室', 'sku': 'A', 'day': 12, 'reason': 'RETURN_HEAVY_DAY', 'closing_units': 70},
        {'store': '东区诊室', 'sku': 'A', 'day': 13, 'reason': 'EXPOSURE_ADJUSTED', 'closing_units': 70},
        {'store': '东区诊室', 'sku': 'A', 'day': 14, 'reason': 'SEVERE_CENSORING', 'closing_units': 70},
        {'store': '东区诊室', 'sku': 'A', 'day': 15, 'reason': 'OUTAGE_LONGER_THAN_SESSION', 'closing_units': 70},
    ]
    surplus = room_surplus(sessions)
    assert surplus['东区诊室', 'A']['day'] == 10
    assert surplus['东区诊室', 'A']['closing_units'] == 33


def test_most_recent_complete_day_wins():
    sessions = [
        {'store': 'S', 'sku': 'A', 'day': 5, 'reason': 'COMPLETE_DAY', 'closing_units': 40},
        {'store': 'S', 'sku': 'A', 'day': 9, 'reason': 'COMPLETE_DAY', 'closing_units': 25},
    ]
    assert room_surplus(sessions)['S', 'A']['closing_units'] == 25


def test_rerun_same_capacity_keeps_identical_case_counts():
    first = run(48)
    second = run(48)
    assert [row['cases'] for row in first['rows']] == [row['cases'] for row in second['rows']]
    assert first['metrics'] == second['metrics']
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == \
           json.dumps(second, sort_keys=True, ensure_ascii=False)


def test_surplus_ledger_reconciles_room_stock_and_inbound():
    plan = run(48)
    ledger = plan['reconciliation']['surplus_ledger']
    assert ledger['balanced']
    records = {(row['store'], row['sku']): row for row in plan['stages'][4]['records']}
    stockroom = {(item['store'], item['sku']): item for item in read_warehouse()['stock']}
    assert ledger['totals']['room_units'] == sum(row['room_units'] for row in records.values())
    assert ledger['totals']['deducted'] == sum(row['deducted'] for row in records.values())
    for item in ledger['items']:
        key = item['store'], item['sku']
        order = records[key]
        assert item['on_hand'] == stockroom[key]['on_hand']
        assert item['inbound'] == stockroom[key]['inbound']
        assert 0 <= item['deducted'] <= item['room_units']
        if item['critical']:
            assert item['deducted'] == 0
        if item['shortage'] is not None:
            assert item['shortage'] == max(0, ceil(order['forecast']) + order['buffer']
                                           - order['on_hand'] - order['inbound'] - order['deducted'])
            assert item['shortage'] >= item['buffer_floor']


def test_critical_items_keep_full_gap_despite_room_surplus():
    plan = run(48)
    records = {(row['store'], row['sku']): row for row in plan['stages'][4]['records']}
    swab = records['北区处置室', 'SWAB-05']
    assert swab['critical'] and swab['room_units'] == 57
    assert swab['deducted'] == 0
    assert swab['shortage'] == ceil(swab['forecast']) + swab['buffer'] - swab['on_hand'] - swab['inbound']


def test_buffer_restock_gap_not_offset_by_room_surplus():
    plan = run(48)
    records = {(row['store'], row['sku']): row for row in plan['stages'][4]['records']}
    dress = records['北区处置室', 'DRESS-08']
    assert dress['forecast'] == 0 and dress['room_units'] == 70
    assert dress['deducted'] == 0
    assert dress['shortage'] == dress['buffer'] - dress['on_hand'] - dress['inbound']


def test_surplus_reading_comes_from_most_recent_complete_day():
    plan = run(48)
    records = {(row['store'], row['sku']): row for row in plan['stages'][4]['records']}
    gauze = records['北区处置室', 'GAUZE-14']
    assert gauze['room_units'] == 28
    ledger = {(item['store'], item['sku']): item
              for item in plan['reconciliation']['surplus_ledger']['items']}
    assert ledger['北区处置室', 'GAUZE-14']['room_day'] == 12
    assert plan['metrics']['诊室抵扣'] == sum(row['deducted'] for row in records.values())
