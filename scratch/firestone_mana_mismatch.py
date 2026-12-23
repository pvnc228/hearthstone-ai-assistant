"""Which tags explain `candidate_mana_cost_mismatch` (candidate COST > available mana on a legal option)?

Usage: python scratch/firestone_mana_mismatch.py <repo root> <out.json>
Tag ids from HDT HearthDb.dll 1.59.8: 2837 CARD_ALTERNATE_COST, 4354 PREPARE, 4450 IS_USING_PREPARE_OPTION,
4727 PREPARED, 4459 PREPARE_REVEALED, 481 CARD_COSTS_HEALTH, 2811 CARD_COSTS_ARMOR.
"""
import json, sys
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.card_db import CardDatabase
from src.parser import firestone_adapter as fa

TAGS = {'2837': 'ALT', '4354': 'PREPARE', '4450': 'USING_PREPARE', '4727': 'PREPARED', '4459': 'PREPARE_REVEALED',
        '481': 'COSTS_HEALTH', '2811': 'COSTS_ARMOR'}
table = json.loads(fa.TARGET_REQUIREMENTS.read_text(encoding='utf-8'))
db = CardDatabase(auto_load=True)
c = defaultdict(Counter)
state = {}
orig_gate, orig_validate = fa._selection_gate, fa.validate_option_decision


def gate(options, items, tracker, *a, **k):
    state['tracker'] = tracker
    return orig_gate(options, items, tracker, *a, **k)


def flags(e):
    return {name: e.tags[t] for t, name in TAGS.items() if e is not None and str(e.tags.get(t, '0')) not in ('0', '')}


def validate(decision):
    v = orig_validate(decision)
    tr = state['tracker']
    mana = decision.snapshot.friendly_mana
    pe = tr.entities.get(tr.players[tr.active_player_id].entity_id)
    pflags = flags(pe)
    # every PLAY/HERO_POWER candidate of every decision: does the alternate-cost tag ever sit on an affordable card?
    for cand in decision.candidates:
        if cand.action_type not in ('PLAY', 'HERO_POWER'):
            continue
        e = tr.entities.get(cand.entity_id)
        f = flags(e)
        over = cand.mana_cost > mana
        key = '+'.join('%s=%s' % kv for kv in sorted(f.items())) or 'none'
        c['over' if over else 'affordable'][key] += 1
        if over:
            c['over_player_flags'][('+'.join(sorted(pflags)) or 'none')] += 1
            c['over_cards:' + key][cand.entity_card_id] += 1
    if v.reason == 'candidate_mana_cost_mismatch':
        bad = [cand for cand in decision.candidates if cand.mana_cost > mana]
        explained = all(flags(tr.entities.get(cand.entity_id)).get('ALT') for cand in bad)
        c['packets']['explained_by_ALT' if explained else 'not_explained'] += 1
    return v


fa._selection_gate, fa.validate_option_decision = gate, validate
for path in sorted(fa.SOURCE.glob('*.xml.zip')):
    try:
        for _ in fa.adapt(path, db, table):
            pass
    except Exception as exc:
        c['errors'][type(exc).__name__] += 1
out = {k: dict(v.most_common(30)) for k, v in c.items()}
Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(json.dumps(out, ensure_ascii=False, indent=1))
