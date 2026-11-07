"""Calibrate the Firestone adapter's rules against local HDT Power.log replays.

Measurements, one pass:
- option/target/sub-option error semantics (where INVALID really occurs);
- the adapter's selection inference (infer_action + select_option) against SendOption;
- how turns end against the player's TIMEOUT (a chosen END_TURN vs. the turn timer);
- the adapter's attack-target legality (attack_target_legal) against Power.log target errors;
- entities in play with no card and only zone/controller/id tags (is_bare_board_entity): what they are
  revealed as later, and whether any is an option source or target;
- per-card target requirements of plays (spells, battlecries, hero powers, locations), mined from
  Power.log target errors and checked leave-one-game-out; the card-text requirement rule
  (text_requirements) is judged against the same errors, card by card.
The HDT event stream is normalized into the same items the adapter builds from XML,
and state comes from the same GameStateTracker.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from src.card_db import CardDatabase
from .firestone_adapter import (MIN_REQUIREMENT_GAMES, SUPPORTED_REQUIREMENTS, TARGET_REQUIREMENTS, attack_target_legal,
                                card_text_requirements,
                                end_turn_timer, infer_action, is_attacker, is_bare_board_entity, play_requirements, play_target_legal,
                                seconds, select_option, target_features)
from .log_parser import parse_power_log_lines
from .replay_reader import DEFAULT_REPLAY_DIR, _iter_decoded_log_lines
from .state_tracker import GameStateTracker


def _close_packet(packet, counts):
    """Firestone writes NONE and INVALID as -1; record where INVALID actually occurs."""
    if packet is None:
        return
    if packet['end_turn'] == 'INVALID':
        counts['packets_end_turn_invalid'] += 1
        if packet['power_none']:
            counts['packets_end_turn_invalid_with_power_none'] += 1
    elif packet['end_turn'] == 'NONE':
        counts['packets_end_turn_none'] += 1


def _entity_id(ref):
    ref = ref or {}
    return ref.get('id') or (1 if ref.get('name') == 'GameEntity' else 0)


def _bare_board(event, tracker, bare, bare_seen, counts, db):
    """Count bare board entities per options packet, option references to them and their later reveals."""
    kind, data = event.event_type, event.data
    if kind == 'OPTIONS_START':
        players = {1} | {p.entity_id for p in tracker.players.values()}
        bare.clear()
        bare.update(e.entity_id for e in tracker.entities.values() if is_bare_board_entity(e) and e.entity_id not in players)
        bare_seen.update(bare)
        counts['hidden_board:observations'] += len(bare)
    elif kind in ('OPTION', 'OPTION_TARGET', 'OPTION_SUB_OPTION'):
        if _entity_id(data.get('main_entity') or data.get('entity')) in bare:
            counts['hidden_board:option_ref'] += 1
    elif kind in ('FULL_ENTITY', 'SHOW_ENTITY', 'CHANGE_ENTITY') and data.get('card_id'):
        eid = data.get('entity_id') or _entity_id(data.get('entity'))
        if eid in bare_seen:
            card = db.get_by_id(data['card_id'])
            counts['hidden_board:revealed:' + (card.card_type.name if card else 'unknown_card')] += bare_seen.pop(eid)


class _Items:
    """Collects post-SendOption events as adapter items: leading tags, then the first block."""

    def __init__(self):
        self.items, self.block, self.depth, self.done = [], None, 0, False

    def feed(self, event):
        if self.done:
            return
        kind, data = event.event_type, event.data
        if self.block is not None:
            if kind == 'BLOCK_START':
                self.depth += 1
            elif kind == 'BLOCK_END':
                if self.depth == 0:
                    self.items.append(self.block)
                    self.done = True
                else:
                    self.depth -= 1
            elif kind == 'TAG_CHANGE' and self.depth == 0:
                self.block[5].append((_entity_id(data.get('entity')), data.get('tag'), data.get('value')))
            return
        if kind == 'TAG_CHANGE':
            self.items.append(('tag', _entity_id(data.get('entity')), data.get('tag'), data.get('value')))
        elif kind == 'BLOCK_START':
            self.block = ('block', data.get('block_type'), _entity_id(data.get('entity')),
                          _entity_id(data.get('target')) or None, str(data.get('sub_option', -1)), [])
        else:
            self.items.append(('other', kind))
            self.done = True

    def result(self):
        return self.items + ([self.block] if self.block is not None and not self.done else [])


def _play_kind(ref, db):
    card = db.get_by_id(ref.get('cardId', ''))
    card_type = int(card.card_type) if card else 0
    zone = ref.get('zone')
    if zone == 'HAND' and card_type in (5, 7):
        return False, True
    if zone == 'HAND' and card_type in (4, 39):
        return True, True
    if zone == 'PLAY' and card_type in (10, 39):
        return False, True
    return False, False


def _score(pending, counts, db):
    options_xml, chosen, refs, collector, clock = pending
    counts['infer:packets'] += 1
    action, reason = infer_action(collector.result())
    if not reason and action['kind'] == 'END_TURN' and clock.get('timer') != 'before':
        reason = 'end_turn_timer_unverified'
    if reason:
        counts['infer:reason:' + reason] += 1
        return
    positioned = False
    if action['kind'] == 'PLAY':
        ref = next((refs[i] for i, o in enumerate(options_xml.findall('Option'))
                    if o.get('type') == '3' and int(o.get('entity')) == action['entity']), {})
        positioned, admitted = _play_kind(ref, db)
        if not admitted:
            counts['infer:reason:action_type_unverified'] += 1
            return
        label = ('PLAY_positioned' if positioned else 'PLAY') + ('_target' if action['target'] is not None else '')
    elif action['kind'] == 'ATTACK':
        ref = next((refs[i] for i, o in enumerate(options_xml.findall('Option'))
                    if o.get('type') == '3' and int(o.get('entity')) == action['entity']), {})
        card = db.get_by_id(ref.get('cardId', ''))
        if ref.get('zone') != 'PLAY' or not card or int(card.card_type) not in (3, 4):
            counts['infer:reason:action_type_unverified'] += 1
            return
        label = 'ATTACK'
    else:
        label = 'END_TURN'
    selection, reason = select_option(options_xml, action, positioned)
    if reason:
        counts['infer:reason:' + reason] += 1
        return
    group = 'targeted' if options_xml.find('.//Target') is not None else 'untargeted'
    expected = (chosen.get('selected_option'), chosen.get('selected_target') or None,
                chosen.get('selected_sub_option'), chosen.get('selected_position'))
    actual = (selection['option_id'], selection['target_id'], selection['sub_option_id'], selection['position'])
    key = f'infer:{group}:{label}'
    counts[key + (':match' if actual == expected else ':mismatch')] += 1
    for field, a, b in zip(('option', 'target', 'sub_option', 'position'), actual, expected):
        if a != b:
            counts[f'{key}:mismatch_{field}'] += 1


OPTION_PARTS = {'OPTION', 'OPTION_TARGET', 'OPTION_SUB_OPTION'}


def _score_targets(packet, tracker, counts, plays=None, game=None):
    """Judge the targets of every legal targeted option on the state the packet was printed against.

    packet: [(main entity id, option error, [(target id, target error, error param)], has_sub_options)].
    Attacks are compared with attack_target_legal; targeted plays are collected into `plays` as
    (card id, source card type, game, [(target error, error param, target features)]) for mining.
    """
    for main_id, error, targets, has_sub in packet:
        source = tracker.entities.get(main_id)
        if error != 'NONE' or has_sub or not targets or source is None:
            continue
        if not is_attacker(source):
            if plays is not None and source.card_id:
                plays.append((source.card_id, source.card_type, game,
                              [(terr, param, target_features(tracker.entities, source.controller,
                                                             tracker.entities.get(tid)))
                               for tid, terr, param in targets]))
            continue
        verdicts = [(attack_target_legal(tracker.entities, source, tracker.entities.get(tid)), terr)
                    for tid, terr, _ in targets]
        if any(v is None for v, _ in verdicts):
            counts['attack:options:undecidable'] += 1
            continue
        agree = [v == (terr == 'NONE') for v, terr in verdicts]
        counts['attack:options:' + ('agree' if all(agree) else 'disagree')] += 1
        for ok, (_, terr) in zip(agree, verdicts):
            counts[f'attack:target:{terr}:' + ('agree' if ok else 'disagree')] += 1


def _judge(requirements, targets):
    """'agree', 'disagree' or 'undecidable' for one option's [(target error, param, features)]."""
    verdicts = [(play_target_legal(requirements, f), err == 'NONE') for err, _, f in targets]
    if any(v is None for v, _ in verdicts):
        return 'undecidable'
    return 'agree' if all(v == actual for v, actual in verdicts) else 'disagree'


def mine_requirements(plays, text_rule=None):
    """Per card: requirements = (code, param) failures over all its games; every option is re-judged with
    play_target_legal twice: in-sample, and leave-one-game-out (requirements mined from the card's other
    games only). Admitted: supported codes, no disagreement in either check, and enough games whose options
    agree in both. Leave-one-game-out rejects any requirement whose failures come from a single game.

    text_rule(card id) gives the card-text requirements (or None); every option is judged with them too,
    and a card whose target errors contradict its text (text_disagree) never gets text-derived targets."""
    by_card = defaultdict(list)
    for row in plays:
        by_card[row[0]].append(row)
    table = {}
    for card, rows in sorted(by_card.items()):
        code_games = defaultdict(set)
        for _, _, game, targets in rows:
            for err, param, _ in targets:
                if err != 'NONE':
                    code_games[(err, str(param))].add(game)
        mined = sorted(code_games)
        stats = {'in_sample': Counter(), 'logo': Counter(), 'text': Counter()}
        from_text = text_rule(card) if text_rule else None
        games = set()
        for _, source_type, game, targets in rows:
            if from_text is not None:
                stats['text'][_judge(play_requirements(sorted(from_text), source_type), targets)] += 1
            without_game = [code for code, seen in code_games.items() if seen - {game}]
            in_sample = _judge(play_requirements(mined, source_type), targets)
            logo = _judge(play_requirements(without_game, source_type), targets)
            stats['in_sample'][in_sample] += 1
            stats['logo'][logo] += 1
            if in_sample == logo == 'agree':
                games.add(game)
        unsupported = sorted({code for code, _ in mined if code not in SUPPORTED_REQUIREMENTS})
        entry = {'requirements': [list(r) for r in mined], 'source_types': sorted({r[1] for r in rows}),
                 'games': len(games), 'in_sample': dict(stats['in_sample']), 'logo': dict(stats['logo']),
                 'disagree': stats['in_sample']['disagree'], 'logo_disagree': stats['logo']['disagree'],
                 'text_requirements': None if from_text is None else [list(r) for r in sorted(from_text)],
                 'text': dict(stats['text']), 'text_disagree': stats['text']['disagree'],
                 'unsupported': unsupported}
        entry['admitted'] = (not unsupported and not entry['disagree'] and not entry['logo_disagree']
                             and len(games) >= MIN_REQUIREMENT_GAMES)
        table[card] = entry
    return table


def _requirement_counts(table):
    counts = Counter({'targets:cards': len(table),
                      'targets:cards_admitted': sum(e['admitted'] for e in table.values())})
    for entry in table.values():
        if entry['text_requirements'] is not None:
            counts['targets:text:cards'] += 1
            counts['targets:text:cards_contradicted'] += bool(entry['text_disagree'])
            for verdict, n in entry['text'].items():
                counts[f'targets:text:options:{verdict}'] += n
        status = 'admitted' if entry['admitted'] else 'rejected'
        for part in ('in_sample', 'logo'):
            for verdict, n in entry[part].items():
                counts[f'targets:options:{status}:{part}:{verdict}'] += n
        if entry['admitted']:
            continue
        if entry['unsupported']:
            counts['targets:cards_rejected:unsupported_code'] += 1
        elif entry['disagree'] or entry['logo_disagree']:
            counts['targets:cards_rejected:disagreement'] += 1
        else:
            counts['targets:cards_rejected:too_little_evidence'] += 1
    return counts


def _line_ts(raw_line):
    """Power.log line prefix 'D 23:51:37.0498946 GameState...' -> seconds of day."""
    parts = raw_line.split(maxsplit=2)
    return seconds(parts[1][:15]) if len(parts) > 1 else None


def _timeout(timeouts, current):
    """Active player's TIMEOUT. Early tags name the player by id, later ones by name."""
    if current in timeouts:
        return timeouts[current]
    by_id = {v for k, v in timeouts.items() if isinstance(k, int)}
    return by_id.pop() if len(by_id) == 1 else None


def _turn_step(event, state, pending, counts):
    """Classify how each turn with an Options packet ended, against the player's TIMEOUT.

    Classes: send_end_turn (END_TURN option sent), send_other (another option was the last send),
    no_send (the packet was never answered). Only send_end_turn is a chosen END_TURN.
    """
    data = event.data
    ref = data.get('entity') or {}
    key = ref.get('name') or ref.get('id')
    if data.get('tag') == 'TIMEOUT':
        try:
            state['timeouts'][key] = int(data.get('value'))
        except (TypeError, ValueError):
            state['timeouts'].pop(key, None)
    elif data.get('tag') == 'CURRENT_PLAYER' and str(data.get('value')) == '1':
        state['current'] = key
    elif data.get('tag') == 'STEP' and _entity_id(ref) == 1:
        if data.get('value') == 'MAIN_ACTION':
            state['start'], state['packet'] = _line_ts(event.raw_line), None
        elif data.get('value') == 'MAIN_END':
            verdict, _ = end_turn_timer(state['start'], _line_ts(event.raw_line),
                                        _timeout(state['timeouts'], state['current']))
            if state['packet'] == 'open':
                counts[f'end_turn_timer:no_send:{verdict}'] += 1
            elif state['packet'] == 'sent' and pending is not None:
                options_xml, chosen = pending[0], pending[1]
                types = {o.get('index'): o.get('type') for o in options_xml.findall('Option')}
                cls = 'send_end_turn' if types.get(str(chosen.get('selected_option'))) == '2' else 'send_other'
                counts[f'end_turn_timer:{cls}:{verdict}'] += 1
                pending[4]['timer'] = verdict
            state['packet'] = None


def calibrate(directory: Path, requirements_output: Path | None = None):
    counts = Counter()
    db = CardDatabase(auto_load=True)
    paths = sorted(directory.glob('*.hdtreplay'))
    plays = []
    for path in paths:
        try:
            with zipfile.ZipFile(path) as archive, archive.open('output_log.txt') as log:
                options = None
                refs = []
                current = None
                pending = None
                packet = None
                turn = {'start': None, 'packet': None, 'timeouts': {}, 'current': None}
                tracker = GameStateTracker(card_db=db)
                attacks = None
                bare, bare_seen = set(), Counter()   # bare entities of the open packet; observations awaiting a reveal
                for event in parse_power_log_lines(_iter_decoded_log_lines(log)):
                    data = event.data
                    # Attack legality is judged on the state the packet was printed against.
                    if attacks is not None and event.event_type not in OPTION_PARTS:
                        _score_targets(attacks, tracker, counts, plays, path.name)
                        attacks = None
                    tracker.process_event(event)
                    _bare_board(event, tracker, bare, bare_seen, counts, db)
                    if event.event_type == 'OPTIONS_START':
                        attacks = []
                    elif event.event_type == 'OPTION' and attacks is not None:
                        attacks.append(((data.get('main_entity') or {}).get('id'), data.get('error'), [], False))
                    elif event.event_type == 'OPTION_SUB_OPTION' and attacks:
                        attacks[-1] = attacks[-1][:3] + (True,)
                    elif event.event_type == 'OPTION_TARGET' and attacks and not attacks[-1][3]:
                        attacks[-1][2].append(((data.get('entity') or {}).get('id'), data.get('error'),
                                               data.get('error_param')))
                    if event.event_type == 'TAG_CHANGE':
                        _turn_step(event, turn, pending, counts)
                    elif event.event_type == 'OPTIONS_START':
                        turn['packet'] = 'open'
                    elif event.event_type == 'SEND_OPTION':
                        turn['packet'] = 'sent'
                    if event.event_type == 'OPTIONS_START':
                        _close_packet(packet, counts)
                        packet = {'end_turn': None, 'power_none': 0}
                        if pending is not None:
                            _score(pending, counts, db)
                            pending = None
                    elif event.event_type == 'OPTION' and packet is not None:
                        error = data.get('error')
                        kind = 'END_TURN' if data.get('option_type') == 'END_TURN' else 'POWER'
                        bucket = error if error in ('NONE', 'INVALID') else 'REQ'
                        counts[f'error:option:{kind}:{bucket}'] += 1
                        if kind == 'END_TURN':
                            packet['end_turn'] = error
                        elif error == 'NONE':
                            packet['power_none'] += 1
                        if kind == 'POWER' and error == 'INVALID':
                            counts['error:option:POWER:INVALID:' + path.name] += 1
                    elif event.event_type in ('OPTION_TARGET', 'OPTION_SUB_OPTION'):
                        error = data.get('error')
                        kind = 'target' if event.event_type == 'OPTION_TARGET' else 'sub_option'
                        counts[f'error:{kind}:' + (error if error in ('NONE', 'INVALID') else 'REQ')] += 1
                    if pending is not None and event.event_type != 'OPTIONS_START':
                        pending[3].feed(event)

                    # Mirror of the Firestone XML Options packet (errors collapsed to -1 as Firestone does).
                    if event.event_type == 'OPTIONS_START':
                        options = ET.Element('Options', {'id': str(data.get('options_id', 0))})
                        current = None
                        refs = []
                    elif event.event_type == 'OPTION' and options is not None:
                        error = data.get('error')
                        refs.append(data.get('main_entity', {}))
                        current = ET.SubElement(options, 'Option', {
                            'index': str(data['option_id']),
                            'type': '2' if data.get('option_type') == 'END_TURN' else '3',
                            'entity': str(data.get('main_entity', {}).get('id') or 0),
                            'error': '-1' if error in ('NONE', 'INVALID') else '1'})
                    elif event.event_type in ('OPTION_TARGET', 'OPTION_SUB_OPTION') and current is not None:
                        tag = 'Target' if event.event_type == 'OPTION_TARGET' else 'SubOption'
                        ET.SubElement(current, tag, {'index': '0', 'entity': str(data.get('entity', {}).get('id') or 0)})
                    elif event.event_type == 'SEND_OPTION' and options is not None:
                        pending = (options, data, refs, _Items(), {'timer': None})
                        options = None
                if pending is not None:
                    _score(pending, counts, db)
                _close_packet(packet, counts)
                counts['hidden_board:never_revealed'] += sum(bare_seen.values())
                counts['games_read'] += 1
        except (OSError, KeyError, zipfile.BadZipFile, UnicodeError):
            counts['games_failed'] += 1
    table = mine_requirements(plays, lambda card: card_text_requirements(db, card))
    counts.update(_requirement_counts(table))
    if requirements_output is not None:
        raw = (json.dumps(table, indent=1, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
        requirements_output.write_bytes(raw)
        counts['targets:requirements_sha256'] = hashlib.sha256(raw).hexdigest()
    return dict(sorted(counts.items()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=DEFAULT_REPLAY_DIR)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--requirements', type=Path, default=TARGET_REQUIREMENTS)
    args = parser.parse_args()
    report = calibrate(args.directory, args.requirements)
    text = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf-8')
    print(text)
