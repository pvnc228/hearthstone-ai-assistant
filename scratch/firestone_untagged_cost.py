"""Does an absent COST tag on a revealed card mean live cost 0? Firestone XML, all games.

Usage: python scratch/firestone_untagged_cost.py <repo root>  (stage 3e, docs/FIRESTONE_ADAPTER_2026-11-05.md)
reveal:* compares the COST tag of FullEntity/ShowEntity/ChangeEntity with the CardDefs cost;
play:* compares the mana spent in a PLAY block (NUM_RESOURCES_SPENT_THIS_GAME, tag 418) with the tracked cost.
"""
import json, sys, zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.card_db import CardDatabase
db = CardDatabase(auto_load=True)
SRC = Path(sys.argv[1]) / 'data/raw/sabberstone-firestone'
c = Counter(); ex = {}

def dbcost(cid):
    card = db.get_by_id(cid)
    return None if card is None else card.cost

for path in sorted(SRC.glob('*.xml.zip')):
    with zipfile.ZipFile(path) as z:
        game = ET.fromstring(z.read('replay.xml')).find('Game')
    players = {p.get('playerID'): p.get('id') for p in game.findall('Player')}
    ent = {}   # eid -> dict(card, cost, ctrl)
    spent = {}  # player entity id -> 418 value
    def reveal(el, kind):
        eid = el.get('id') or el.get('entity'); cid = el.get('cardID') or ''
        tags = {t.get('tag'): t.get('value') for t in el.findall('Tag')}
        e = ent.setdefault(eid, {'card': '', 'cost': None, 'ctrl': None})
        e['card'] = cid
        e['cost'] = int(tags['48']) if '48' in tags else None
        if '50' in tags: e['ctrl'] = tags['50']
        if cid:
            d = dbcost(cid)
            dk = 'dbunknown' if d is None else ('db0' if d == 0 else 'dbpos')
            if '48' in tags:
                k = f'reveal:{kind}:present:{dk}:' + ('eqdb' if d is not None and int(tags['48']) == d else 'nedb')
                if tags['48'] == '0': c[f'reveal:{kind}:explicit_zero'] += 1
            else:
                k = f'reveal:{kind}:absent:{dk}'
                ex.setdefault(k, (path.name, eid, cid))
            c[k] += 1
    def walk(el, play=None):
        for ch in el:
            if ch.tag in ('FullEntity', 'ShowEntity', 'ChangeEntity'):
                reveal(ch, ch.tag)
            elif ch.tag == 'HideEntity':
                e = ent.setdefault(ch.get('entity'), {'card': '', 'cost': None, 'ctrl': None}); e['card'] = ''; e['cost'] = None
            elif ch.tag == 'TagChange':
                eid, tag, val = ch.get('entity'), ch.get('tag'), ch.get('value')
                e = ent.setdefault(eid, {'card': '', 'cost': None, 'ctrl': None})
                if tag == '48': e['cost'] = int(val)
                elif tag == '50': e['ctrl'] = val
                elif tag == '418':
                    old = spent.get(eid, 0); spent[eid] = int(val)
                    if play is not None and play['pent'] == eid and play['delta'] is None:
                        play['delta'] = int(val) - old
            elif ch.tag == 'Block':
                if ch.get('type') == '7' and ch.get('entity', '').isdigit():
                    e = ent.get(ch.get('entity'), {})
                    pl = {'pent': players.get(e.get('ctrl')), 'delta': None}
                    cost = e.get('cost'); cid = e.get('card', '')
                    walk(ch, pl)
                    d = pl['delta'] if pl['delta'] is not None else 0
                    if not cid: k = 'play:hidden'
                    elif cost is None:
                        dc = dbcost(cid)
                        k = 'play:absent:' + ('db0' if dc == 0 else 'dbpos' if dc else 'dbunknown') + (':spent0' if d == 0 else ':spentpos')
                        if d: ex.setdefault(k, (path.name, ch.get('entity'), cid, d))
                    else:
                        k = 'play:present:' + ('spent_eq_cost' if d == cost else 'spent_ne_cost')
                        if d != cost: ex.setdefault(k, (path.name, ch.get('entity'), cid, cost, d))
                    c[k] += 1
                else:
                    walk(ch, play)
    walk(game)
    c['games'] += 1
print(json.dumps({'counts': dict(sorted(c.items())), 'examples': ex}, ensure_ascii=False, indent=1))
