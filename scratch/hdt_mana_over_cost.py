"""HDT: legal (error NONE) PLAY/HERO_POWER candidates whose tracked cost exceeds available mana, by entity flags.

Usage: python scratch/hdt_mana_over_cost.py <repo root> <out.json>
Hooks GameStateTracker._record_option_decision, so flags are read at the decision moment.
Flags: CARD_ALTERNATE_COST (2837), PREPARE (4354), Tradeable (CardDefs mechanic).
"""
import json, sys, zipfile
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.card_db import CardDatabase
from src.parser.log_parser import parse_power_log_lines
from src.parser.replay_reader import DEFAULT_REPLAY_DIR, _iter_decoded_log_lines
from src.parser.state_tracker import GameStateTracker

db = CardDatabase(auto_load=True)
c = defaultdict(Counter)
orig = GameStateTracker._record_option_decision


def flag(e, *names):
    return next((str(e.tags[n]) for n in names if e is not None and str(e.tags.get(n, '0')) not in ('0', '')), None)


def record(self, data):
    before = len(self.option_decisions)
    orig(self, data)
    if len(self.option_decisions) == before:
        return
    d = self.option_decisions[-1]
    mana = d.snapshot.friendly_mana
    for cand in d.candidates:
        if cand.action_type not in ('PLAY', 'HERO_POWER'):
            continue
        e = self.entities.get(cand.entity_id)
        alt = flag(e, 'CARD_ALTERNATE_COST', '2837')
        prep = flag(e, 'PREPARE', '4354')
        key = 'ALT=%s' % alt if alt else 'PREPARE' if prep else 'TRADEABLE' if cand.is_tradeable else 'none'
        c['over' if cand.mana_cost > mana else 'affordable'][key] += 1
        if cand.mana_cost > mana and key == 'none':
            c['over_none_cards'][cand.entity_card_id] += 1


GameStateTracker._record_option_decision = record
games = 0
for path in sorted(Path(DEFAULT_REPLAY_DIR).glob('*.hdtreplay')):
    try:
        with zipfile.ZipFile(path) as archive, archive.open('output_log.txt') as log:
            tracker = GameStateTracker(card_db=db)
            for event in parse_power_log_lines(_iter_decoded_log_lines(log)):
                tracker.process_event(event)
        games += 1
    except Exception as exc:
        c['errors'][type(exc).__name__] += 1
out = {'games': games, **{k: dict(v.most_common(30)) for k, v in c.items()}}
Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(json.dumps(out, ensure_ascii=False, indent=1))
