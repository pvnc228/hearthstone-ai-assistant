"""Break the larger Firestone quarantine reasons down by cause. Diagnostic only, no code changes.

Usage: python scratch/firestone_quarantine_breakdown.py <repo root> <out.json>
Wraps _selection_gate and validate_option_decision; for suboption_unverified,
attack_target_undecidable, tradeable_option_semantics_unproven and candidate_mana_cost_mismatch
it records which entity/state causes the rejection.
"""
import json, sys
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.card_db import CardDatabase
from src.parser import firestone_adapter as fa

table = json.loads(fa.TARGET_REQUIREMENTS.read_text(encoding='utf-8'))
db = CardDatabase(auto_load=True)
stats = defaultdict(Counter)
cards = defaultdict(Counter)
state = {'tracker': None, 'action': None}
orig_gate, orig_validate = fa._selection_gate, fa.validate_option_decision


def desc(e):
    return None if e is None else {'card_id': e.card_id, 'type': e.card_type, 'zone': e.zone}


def gate(options, items, tracker, tainted, main_player_id=None, turn_clock=(None, None), requirements=None):
    selection, reason = orig_gate(options, items, tracker, tainted, main_player_id, turn_clock, requirements)
    state['tracker'] = tracker
    action, areason = fa.infer_action(items)
    state['action'] = action
    if reason == 'suboption_unverified':
        s = stats['suboption']
        if areason == 'suboption_unverified':
            s['chosen_play_block_has_suboption'] += 1
        else:
            s['options_contain_suboption'] += 1
        kinds = set()
        chosen_is_sub = False
        for option in options.findall('Option'):
            subs = option.findall('SubOption')
            if not subs:
                continue
            src = tracker.entities.get(int(option.get('entity', '0')))
            key = '%s:%s:err%s' % (src.zone if src else None, src.card_type if src else None, option.get('error'))
            kinds.add(key)
            cards['suboption:' + key][src.card_id if src else '?'] += 1
            if any(sub.findall('Target') for sub in subs):
                s['option_with_targeted_suboption'] += 1
            if option.get('error') != '-1':
                s['suboption_option_not_playable'] += 1
            if action and action.get('entity') == int(option.get('entity', '0')):
                chosen_is_sub = True
        s['kinds:' + '+'.join(sorted(kinds))] += 1
        s['chosen_is_suboption_source' if chosen_is_sub else 'chosen_elsewhere:' + (action or {}).get('kind', str(areason))] += 1
        if kinds and all(k.endswith('err0') or not k.endswith('err-1') for k in kinds):
            s['all_suboption_options_unplayable'] += 1
    elif reason == 'attack_target_undecidable':
        s = stats['attack_undecidable']
        causes = set()
        for option in options.findall('Option'):
            src = tracker.entities.get(int(option.get('entity', '0')))
            if option.get('type') != '3' or option.get('error') != '-1' or not fa.is_attacker(src):
                continue
            for t in option.findall('Target'):
                tgt = tracker.entities.get(int(t.get('entity')))
                if fa.attack_target_legal(tracker.entities, src, tgt) is None:
                    c = ('missing' if tgt is None else 'no_card_id:%s:%s' % (tgt.zone, tgt.card_type) if not tgt.card_id
                         else 'location' if tgt.card_type == 39 else 'other')
                    causes.add(c)
                    if c == 'location':
                        cards['attack_location_attacker'][src.card_id] += 1
                        cards['attack_location_target'][tgt.card_id] += 1
        s['causes:' + '+'.join(sorted(causes))] += 1
    return selection, reason


def validate(decision):
    v = orig_validate(decision)
    tracker = state['tracker']
    if v.reason == 'tradeable_option_semantics_unproven':
        s = stats['tradeable']
        s['total'] += 1
        trade = [c for c in decision.candidates if c.is_tradeable]
        chosen = [c for c in decision.candidates if c.option_id == decision.selected_option]
        s['chosen_tradeable' if any(c.is_tradeable for c in chosen) else 'chosen_not_tradeable'] += 1
        for c in {c.entity_card_id for c in trade}:
            cards['tradeable'][c] += 1
    elif v.reason == 'candidate_mana_cost_mismatch':
        s = stats['mana']
        s['total'] += 1
        mana = decision.snapshot.friendly_mana
        p = tracker.players[tracker.active_player_id]
        pe = tracker.entities.get(p.entity_id)
        bad = [c for c in decision.candidates if c.mana_cost > mana]
        for c in bad:
            e = tracker.entities.get(c.entity_id)
            tagged = e is not None and 'COST' in e.tags
            card = db.get_by_id(c.entity_card_id)
            s['bad:%s:%s:cost_tag=%s' % (c.action_type, c.entity_card_type, tagged)] += 1
            s['gap:%d' % min(c.mana_cost - mana, 5)] += 1
            cards['mana:' + c.action_type][c.entity_card_id] += 1
            if len(stats['mana_examples']) < 40:
                stats['mana_examples'][json.dumps({
                    'card': c.entity_card_id, 'name': card.name_en if card else None, 'cost': c.mana_cost,
                    'defs_cost': card.cost if card else None, 'mana': mana,
                    'res': p.resources, 'used': p.resources_used, 'temp': p.temp_resources,
                    'player_tags': {k: v for k, v in (pe.tags if pe else {}).items()
                                    if any(x in str(k) for x in ('RESOURCE', 'OVERLOAD', 'MANA', 'CORPSE', '1'))},
                    'entity_tags': {k: v for k, v in (e.tags if e else {}).items() if k not in ('ZONE', 'CONTROLLER')},
                    'text': (card.text_en or '')[:120] if card else None}, ensure_ascii=False)] += 1
    return v


fa._selection_gate = gate
fa.validate_option_decision = validate
for path in sorted(fa.SOURCE.glob('*.xml.zip')):
    try:
        for _ in fa.adapt(path, db, table):
            pass
    except Exception as exc:  # diagnostic only
        stats['errors']['replay_error:' + type(exc).__name__] += 1

out = {k: dict(v.most_common()) for k, v in stats.items()}
out['cards'] = {k: dict(v.most_common(25)) for k, v in cards.items()}
Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(json.dumps({k: v for k, v in out.items() if k not in ('cards', 'mana_examples')}, indent=1))
