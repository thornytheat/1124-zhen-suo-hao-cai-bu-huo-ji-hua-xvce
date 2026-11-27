"""诊室余量抵扣对账。

逐品项核验补货缺口能对账到诊室余量、库房现货和在途：
缺口 = max(0, 需求 + 安全库存 - 现货 - 在途 - 抵扣)，且抵扣不超过诊室余量、
不顶库房底仓、关键耗材不抵扣。
"""
from __future__ import annotations

from math import ceil


def reconcile_surplus(records, surplus):
    items = []
    for row in records:
        key = row['store'],row['sku']
        reading = surplus.get(key)
        warehouse = row['on_hand']+row['inbound']
        buffer_floor = max(0,row['buffer']-warehouse) if row['validated'] else None
        identity = None if row['shortage'] is None else \
            row['shortage']==max(0,ceil(row['forecast'])+row['buffer']-warehouse-row['deducted'])
        items.append({
            'store':row['store'],'sku':row['sku'],'critical':row['critical'],
            'room_day':reading['day'] if reading else None,'room_units':row['room_units'],
            'room_cover_days':row['room_cover_days'],'deducted':row['deducted'],
            'on_hand':row['on_hand'],'inbound':row['inbound'],'buffer':row['buffer'],
            'buffer_floor':buffer_floor,'shortage':row['shortage'],
            'identity_ok':identity is not False,
            'deduction_within_surplus':0<=row['deducted']<=row['room_units'],
            'critical_unoffset':not row['critical'] or row['deducted']==0,
            'buffer_protected':buffer_floor is None or row['shortage']>=buffer_floor,
        })
    checks = ('identity_ok','deduction_within_surplus','critical_unoffset','buffer_protected')
    totals = {key:sum(item[key] for item in items) for key in ('room_units','deducted','on_hand','inbound')}
    return {'items':items,'totals':totals,
            'balanced':all(all(item[check] for check in checks) for item in items)}
