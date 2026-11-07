"""Why is a packet `target_requirements_unverified`? Firestone XML, all games, current HDT table.

Usage: python scratch/firestone_target_blockers.py <repo root> <out.json>
Wraps _selection_gate; for every packet it rejects with that reason, classifies each targeted
non-attacker option by its table entry, and records whether the chosen option is among them.
"""
import json, sys
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.card_db import CardDatabase
from src.parser import firestone_adapter as fa

table = json.loads(fa.TARGET_REQUIREMENTS.read_text(encoding='utf-8'))
db = CardDatabase(auto_load=True)
packets = Counter(); cards = defaultdict(Counter); card_games = defaultdict(set)
state = {'game': None}
orig = fa._selection_gate


def classify(entry, source):
    if entry is None:
        return 'absent'
    if source.card_type not in entry['source_types']:
        return 'source_type_mismatch'
    if entry['admitted']:
        return 'admitted'
    if entry['unsupported']:
        return 'unsupported:' + ','.join(entry['unsupported'])
    if entry['disagree']:
        return 'disagree'
    if entry['logo_disagree']:
        return 'logo_disagree'
    return 'too_little_evidence'


def gate(options, items, tracker, tainted, main_player_id=None, turn_clock=(None, None), requirements=None):
    selection, reason = orig(options, items, tracker, tainted, main_player_id, turn_clock, requirements)
    if reason != 'target_requirements_unverified':
        return selection, reason
    action, _ = fa.infer_action(items)
    blocking = set(); chosen_blocked = False
    for option in options.findall('Option'):
        if option.get('type') != '3' or option.get('error') != '-1' or not option.findall('Target'):
            continue
        source = tracker.entities.get(int(option.get('entity', '0')))
        if fa.is_attacker(source):
            continue
        if source is None or not source.card_id:
            cls, cid = 'no_card', '?'
        else:
            cid = source.card_id
            cls = classify(table.get(cid), source)
        if cls == 'admitted':
            continue
        blocking.add(cls)
        cards[cid][cls] += 1
        cards[cid]['type:%s' % (source.card_type if source else None)] += 1
        card_games[cid].add(state['game'])
        if action and action.get('entity') == int(option.get('entity', '0')):
            chosen_blocked = True
    packets['total'] += 1
    packets['chosen_blocked' if chosen_blocked else 'chosen_free'] += 1
    packets['classes:' + '+'.join(sorted(blocking))] += 1
    if len({c for c in blocking}) == 1:
        packets['single_class'] += 1
    return selection, reason


fa._selection_gate = gate
for path in sorted(fa.SOURCE.glob('*.xml.zip')):
    state['game'] = path.name
    try:
        for _ in fa.adapt(path, db, table):
            pass
    except Exception as exc:  # diagnostic only
        packets['replay_error:' + type(exc).__name__] += 1

out = {'packets': dict(packets.most_common()), 'cards': {}}
for cid, c in sorted(cards.items(), key=lambda kv: -sum(v for k, v in kv[1].items() if not k.startswith('type:'))):
    card = db.get_by_id(cid) if cid != '?' else None
    out['cards'][cid] = {'counts': dict(c), 'games': len(card_games[cid]),
                         'name': card.name_en if card else None, 'text': card.text_en if card else None,
                         'set': card.card_set if card else None, 'collectible': card.collectible if card else None}
Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(json.dumps(out['packets'], indent=1))
