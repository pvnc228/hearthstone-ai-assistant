"""Conservative Firestone XML adaptation; uncertain selections stay quarantined.

Firestone's converter maps NONE and INVALID to -1 and drops target errors.
HDT calibration (firestone_calibrate) measures where INVALID really occurs;
POWER options with -1 are admitted as legal only while that calibration shows
zero POWER INVALID. Packets with any target stay quarantined (errors lost).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from uuid import uuid4

from src.card_db import CardDatabase
from .hsreplay_xml_parser import parse_hsreplay_xml_events, ZONE_MAP, _normalize_tag_name_and_val, _to_entity_id
from .log_parser import PowerEvent
from .next_action_dataset import _candidate_dict, _gold_dict, _state_dict, validate_option_decision
from .state_tracker import GameStateTracker

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'data/raw/sabberstone-firestone'
OUTPUT = ROOT / 'data/processed/firestone_v2'
CALIBRATION = OUTPUT / 'calibration_hdt.json'
ADMITTED_ACTION_TYPES = {'END_TURN', 'PLAY', 'HERO_POWER', 'LOCATION'}


BLOCK_KINDS = {'1': 'ATTACK', '3': 'POWER', '5': 'TRIGGER', '6': 'DEATHS', '7': 'PLAY', '8': 'FATIGUE', '13': 'DECK_ACTION'}
# Tags the client emits between a choice and its action; seen in both Firestone XML and HDT logs.
NOISE_TAGS = {'1196'}
TARGET_TAGS = {'267', 'CARD_TARGET'}


def xml_items(elements, names=None):
    """Normalize what follows an Options packet: leading tag changes, then the first block.

    Items: ('tag', entity, tag, value), ('block', kind, entity, target, sub_option, direct_child_tags),
    ('other', element_tag). Shared with firestone_calibrate so both sides use one rule.
    """
    items = []
    for element in elements:
        if element.tag == 'Options':
            break
        if element.tag == 'TagChange':
            tag, value = _normalize_tag_name_and_val(element.get('tag'), element.get('value'))
            items.append(('tag', _to_entity_id(element.get('entity'), names) or 0, tag, value))
            continue
        if element.tag == 'Block':
            tags = []
            for child in element:
                if child.tag == 'TagChange':
                    tag, value = _normalize_tag_name_and_val(child.get('tag'), child.get('value'))
                    tags.append((_to_entity_id(child.get('entity'), names) or 0, tag, value))
            items.append(('block', BLOCK_KINDS.get(element.get('type'), element.get('type')),
                          _to_entity_id(element.get('entity'), names) or 0,
                          _to_entity_id(element.get('target'), names) or None,
                          element.get('subOption', '-1'), tags))
        else:
            items.append(('other', element.tag))
        break
    return items


def infer_action(items):
    """Infer the chosen action from normalized items; no legality is implied."""
    for item in items:
        if item[0] == 'tag' and item[2] in NOISE_TAGS:
            continue
        if item[0] == 'tag' and item[2] == 'STEP' and item[3] == 'MAIN_END' and item[1] == 1:
            return {'kind': 'END_TURN'}, ''
        if item[0] == 'tag' and item[2] in TARGET_TAGS:
            return None, 'targeted_action_unverified'
        if item[0] == 'block':
            _, kind, entity, target, sub_option, tags = item
            if kind != 'PLAY':
                return None, 'action_block_unverified:' + str(kind)
            if str(sub_option) not in ('-1', ''):
                return None, 'suboption_unverified'
            position = next((int(v) for e, t, v in tags
                             if e == entity and t == 'ZONE_POSITION' and str(v).isdigit() and int(v) > 0), 0)
            return {'kind': 'PLAY', 'entity': entity, 'target': target, 'zone_position': position}, ''
        return None, 'unexpected_event_before_action'
    return None, 'no_action_found'


def select_option(options, action, positioned):
    """Map an inferred action to one option id. This alone does not establish legality."""
    if options.find('.//SubOption') is not None:
        return None, 'suboption_unverified'
    try:
        if action['kind'] == 'END_TURN':
            ends = [o for o in options.findall('Option') if o.get('type') == '2']
            if len(ends) != 1:
                return None, 'end_turn_unverified'
            return {'option_id': int(ends[0].attrib['index']), 'target_id': None, 'sub_option_id': -1, 'position': 0}, ''
        position = action['zone_position'] if positioned else 0
        if positioned and not position:
            return None, 'position_unverified'
        entity, target = action['entity'], action['target']
        matches = []
        for option in options.findall('Option'):
            if option.get('type') != '3' or option.get('error') != '-1' or int(option.get('entity', '0')) != entity:
                continue
            targets = [int(t.get('entity', '0')) for t in option.findall('Target')]
            if (target is None and not targets) or (target is not None and targets.count(target) == 1):
                matches.append(int(option.attrib['index']))
        if len(matches) != 1:
            return None, 'ambiguous_selection' if matches else 'selection_not_found'
        return {'option_id': matches[0], 'target_id': target, 'sub_option_id': -1, 'position': position}, ''
    except (ValueError, KeyError):
        return None, 'malformed_selection'


def _play_kind(actor):
    """(positioned, admitted) for a PLAY block actor, from tracked zone and card type."""
    if actor.zone == 'HAND' and actor.card_type in (5, 7):   # spell, weapon
        return False, True
    if actor.zone == 'HAND' and actor.card_type in (4, 39):  # minion, location: board slot chosen
        return True, True
    if actor.zone == 'PLAY' and actor.card_type in (10, 39):  # hero power, location activation
        return False, True
    return False, False


def _selection_gate(options, items, tracker, tainted, main_player_id=None):
    if tainted:
        return None, 'unsupported_prior_entity_event'
    action, reason = infer_action(items)
    if reason:
        return None, reason
    if options.find('.//SubOption') is not None:
        return None, 'suboption_unverified'
    ends = [o for o in options.findall('Option') if o.get('type') == '2']
    possible = [o for o in options.findall('Option') if o.get('type') == '3' and o.get('error') == '-1']
    if len(ends) != 1 or ends[0].get('entity') != '0' or ends[0].get('error') != '-1':
        return None, 'end_turn_unverified'
    if options.findall('.//Target'):
        return None, 'target_errors_missing'
    if any(o.get('type') not in ('2', '3') or o.get('error') is None for o in options.findall('Option')):
        return None, 'unknown_option_semantics'
    if len({o.get('index') for o in options.findall('Option')}) != len(options.findall('Option')):
        return None, 'duplicate_option_index'
    if tracker.current_turn < 1 or tracker.active_player_id not in tracker.players:
        return None, 'active_player_unknown'
    if main_player_id not in (1, 2) or tracker.active_player_id != main_player_id:
        return None, 'main_player_unverified_or_inactive'
    p = tracker.players[tracker.active_player_id]
    player_entity = tracker.entities.get(p.entity_id)
    if not player_entity or player_entity.get_tag('CURRENT_PLAYER') != 1 or 'RESOURCES' not in player_entity.tags:
        return None, 'active_player_or_mana_unverified'
    for option in possible:
        owner = tracker.entities.get(int(option.get('entity', '0')))
        if not owner or owner.controller != tracker.active_player_id:
            return None, 'owner_mismatch'
    player_ids = {1} | {pl.entity_id for pl in tracker.players.values()}
    for ent in tracker.entities.values():
        # Hidden enchantments are harmless (their effects live in the host's tags);
        # opponent secrets are hidden by design and only counted.
        if ent.zone not in ('PLAY', 'SECRET') or ent.card_id or ent.entity_id in player_ids or ent.card_type == 6:
            continue
        if ent.zone == 'SECRET' and ent.controller != tracker.active_player_id:
            continue
        return None, 'hidden_board_entity'
    if action['kind'] == 'PLAY':
        actor = tracker.entities.get(action['entity'])
        if actor is None:
            return None, 'selection_not_found'
        positioned, admitted = _play_kind(actor)
        if not admitted:
            return None, 'action_type_unverified'
        if not actor.card_id or 'COST' not in actor.tags:
            return None, 'card_or_dynamic_cost_unverified'
    else:
        positioned = False
    selection, reason = select_option(options, action, positioned)
    if reason:
        return None, reason
    for ent in tracker.entities.values():
        if ent.controller == tracker.active_player_id and ent.zone == 'HAND' and (not ent.card_id or 'COST' not in ent.tags):
            return None, 'hand_visibility_or_cost_unverified'
    for player in tracker.players.values():
        hero = tracker.entities.get(player.hero_entity_id or 0)
        if not hero or not hero.card_id or 'HEALTH' not in hero.tags:
            return None, 'hero_state_unverified'
        powers = [e for e in tracker.entities.values()
                  if e.controller == player.player_id and e.zone == 'PLAY' and e.card_type == 10]
        if len(powers) != 1 or not powers[0].card_id or 'COST' not in powers[0].tags:
            return None, 'hero_power_unverified'
        player.hero_power_entity_id = powers[0].entity_id
    return selection, ''


def _decision(options, selection, tracker):
    tracker.friendly_player_id = tracker.active_player_id
    tracker.process_event(PowerEvent('OPTIONS_START', {'options_id': int(options.attrib['id'])}))
    for o in options.findall('Option'):
        tracker.process_event(PowerEvent('OPTION', {
            'option_id': int(o.attrib['index']),
            'option_type': 'END_TURN' if o.get('type') == '2' else 'POWER',
            'main_entity': {'id': int(o.get('entity', '0'))},
            'error': 'NONE' if o.get('error') == '-1' else 'REJECTED',
        }))
    tracker._record_option_decision({
        'selected_option': selection['option_id'], 'selected_sub_option': -1,
        'selected_target': selection['target_id'] or 0, 'selected_position': selection['position'],
    })
    return tracker.option_decisions.pop() if tracker.option_decisions else None


def _process_node(element, tracker, names):
    """Process nested events in order; return True only for state we cannot rebuild.

    Hidden entities are checked at decision time (_selection_gate), so a single
    hide no longer discards the rest of the game.
    """
    if element.tag == 'HideEntity':
        try:
            entity_id = int(element.attrib['entity'])
            zone = ZONE_MAP[int(element.attrib['zone'])]
        except (KeyError, ValueError):
            return True
        entity = tracker.entities.get(entity_id)
        if entity is None:
            return True
        entity.card_id = ''
        entity.name = ''
        entity.tags['ZONE'] = zone
        if zone not in ('PLAY', 'SECRET'):  # board card type is public; hand/deck type is not
            entity.tags.pop('CARDTYPE', None)
        entity.tags.pop('COST', None)
        return False
    if element.tag == 'ResetGame':
        return True
    if element.tag == 'Block':
        entity_id = _to_entity_id(element.get('entity'), names) or 0
        target_id = _to_entity_id(element.get('target'), names) or 0
        kind = {'1': 'ATTACK', '3': 'POWER', '5': 'TRIGGER', '6': 'DEATHS', '7': 'PLAY', '8': 'FATIGUE'}.get(element.get('type'), element.get('type'))
        tracker.process_event(PowerEvent('BLOCK_START', {'block_type': kind, 'entity': {'id': entity_id}, 'target': {'id': target_id}}))
        tainted = False
        for child in element:
            tainted = _process_node(child, tracker, names) or tainted
        tracker.process_event(PowerEvent('BLOCK_END', {}))
        return tainted
    wrapper = ET.Element('wrapper')
    wrapper.append(element)
    for event in parse_hsreplay_xml_events(wrapper, names):
        tracker.process_event(event)
    return False


def adapt(path, card_db):
    """Yield accepted schema-v2 records or small quarantine records for one game."""
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read('replay.xml'))
        metadata = json.loads(archive.read('meta.json'))
    game = root.find('Game')
    if game is None:
        raise ValueError('missing Game')
    main_players = [p.get('playerID') for p in game.findall('Player')
                    if p.get('isMainPlayer', '').lower() == 'true']
    main_player_id = int(main_players[0]) if len(main_players) == 1 and main_players[0] in ('1', '2') else None
    tracker = GameStateTracker(card_db=card_db)
    names = {'GameEntity': 1}
    children = list(game)
    tainted = False
    game_id = 'firestone:' + path.name.removesuffix('.xml.zip')
    sequence = 0
    for index, element in enumerate(children):
        if element.tag == 'Options':
            sequence += 1
            record = {'schema_version': 2, 'game_id': game_id,
                      'decision_id': f'{game_id}:option:{sequence:04d}',
                      'replay_file': path.name, 'options_id': element.get('id'),
                      'provenance': {'source': 'firestone', 'selection': 'post_options_inference_hdt_calibrated',
                                     'creation_date': metadata.get('creationDate'),
                                     'game_format': metadata.get('gameFormat'),
                                     'build_number': metadata.get('buildNumber')}}
            try:
                items = xml_items(children[index + 1:], names)
                selection, reason = _selection_gate(element, items, tracker, tainted, main_player_id)
                if not reason:
                    decision = _decision(element, selection, tracker)
                    if decision is None:
                        reason = 'snapshot_unavailable'
                    else:
                        validation = validate_option_decision(decision)
                        possible = {int(o.attrib['index']) for o in element.findall('Option')
                                    if o.get('type') == '3' and o.get('error') == '-1'}
                        if not validation.accepted:
                            reason = validation.reason
                        elif len(decision.candidates) < 2:
                            reason = 'no_alternative'  # END_TURN was the only option: no choice to learn
                        elif any(c.action_type not in ADMITTED_ACTION_TYPES for c in decision.candidates):
                            reason = 'candidate_action_type_unverified'
                        elif {c.option_id for c in decision.candidates if c.action_type != 'END_TURN'} != possible:
                            reason = 'candidate_option_set_mismatch'
                        else:
                            chosen = next(c for c in decision.candidates if c.candidate_id == validation.chosen_candidate_id)
                            candidates = [_candidate_dict(c) for c in decision.candidates]
                            for candidate in candidates:
                                candidate['legality'] = ('firestone_end_turn' if candidate['type'] == 'END_TURN'
                                                         else 'firestone_minus1_hdt_calibrated')
                            record.update({'turn_number': decision.snapshot.turn_number,
                                           'state': _state_dict(decision), 'candidates': candidates,
                                           'gold_action': _gold_dict(decision, chosen),
                                           'chosen_candidate_id': validation.chosen_candidate_id})
                if reason:
                    record['reason'] = reason
                yield record
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                record['reason'] = 'malformed_decision:' + type(exc).__name__
                yield record
        else:
            tainted = _process_node(element, tracker, names) or tainted


def audit_candidates(dataset, source):
    """Re-read serialized records and source XML before publishing a candidate corpus."""
    errors = Counter()
    seen = set()
    with dataset.open(encoding='utf-8') as stream:
        for line in stream:
            try:
                r = json.loads(line)
                if r['decision_id'] in seen:
                    errors['duplicate_decision_id'] += 1
                seen.add(r['decision_id'])
                candidates = r['candidates']
                chosen = [c for c in candidates if c['id'] == r['chosen_candidate_id']]
                ends = [c for c in candidates if c['type'] == 'END_TURN']
                if len(candidates) < 2 or len(chosen) != 1 or len(ends) != 1:
                    errors['candidate_count'] += 1
                    continue
                action = chosen[0]
                if not {c['type'] for c in candidates} <= ADMITTED_ACTION_TYPES:
                    errors['candidate_types'] += 1
                positioned = action['type'] == 'PLAY' and action.get('card_type') in (4, 39)
                if (action['target_id'] is not None or (action['position'] >= 1) != positioned
                        or (action['type'] != 'END_TURN' and action['controller_id'] != r['state']['active_player_id'])):
                    errors['action_identity'] += 1
                if any(action.get(k) != r['gold_action'].get(k) for k in ('option_id', 'sub_option_id', 'target_id', 'position', 'type')):
                    errors['gold_mismatch'] += 1
                if any(c['mana_cost'] > r['state']['mana'] or c['is_tradeable'] for c in candidates):
                    errors['mana_or_tradeable'] += 1
                with zipfile.ZipFile(source / r['replay_file']) as archive:
                    game = ET.fromstring(archive.read('replay.xml')).find('Game')
                children = list(game)
                ordinal = int(r['decision_id'].rsplit(':', 1)[1])
                locations = [i for i, e in enumerate(children) if e.tag == 'Options']
                i = locations[ordinal - 1]
                inferred, reason = infer_action(xml_items(children[i + 1:]))
                selection = None
                if not reason:
                    selection, reason = select_option(children[i], inferred, positioned)
                possible = {int(o.get('index')): o.get('entity') for o in children[i].findall('Option')
                            if o.get('type') == '3' and o.get('error') == '-1'}
                ends = [o for o in children[i].findall('Option') if o.get('type') == '2']
                if (reason or selection['option_id'] != action['option_id'] or selection['position'] != action['position']
                    or len(ends) != 1 or children[i].find('.//Target') is not None
                    or set(possible) != {c['option_id'] for c in candidates if c['type'] != 'END_TURN'}
                    or (action['type'] != 'END_TURN' and possible.get(action['option_id']) != str(action['entity_id']))):
                    errors['source_selection_mismatch'] += 1
                main = [int(p.get('playerID')) for p in game.findall('Player') if p.get('isMainPlayer', '').lower() == 'true']
                if main != [r['state']['active_player_id']]:
                    errors['source_perspective_mismatch'] += 1
            except (ValueError, KeyError, TypeError, IndexError, OSError, ET.ParseError, zipfile.BadZipFile):
                errors['invalid_record'] += 1
    return dict(errors)


def require_calibration(path):
    """Multi-alternative admission rests on HDT evidence that POWER options are never INVALID."""
    counts = json.loads(Path(path).read_text(encoding='utf-8'))
    none = counts.get('error:option:POWER:NONE', 0)
    invalid = counts.get('error:option:POWER:INVALID', 0)
    if not none or invalid:
        raise RuntimeError(f'HDT calibration does not support -1 == NONE for POWER options: NONE={none} INVALID={invalid}')
    # The admitted (untargeted) selection rules must each be observed and never contradict SendOption.
    inference = {label: (counts.get(f'infer:untargeted:{label}:match', 0), counts.get(f'infer:untargeted:{label}:mismatch', 0))
                 for label in ('END_TURN', 'PLAY', 'PLAY_positioned')}
    if any(not match or mismatch for match, mismatch in inference.values()):
        raise RuntimeError(f'HDT calibration does not support selection inference: {inference}')
    return {'games_read': counts.get('games_read'), 'power_none': none, 'power_invalid': invalid,
            'end_turn_invalid': counts.get('error:option:END_TURN:INVALID', 0),
            'untargeted_inference_match_mismatch': inference,
            'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def _build(source, output, calibration=CALIBRATION):
    """Write a separate candidate corpus; never overwrite the frozen HDT split."""
    calibration_summary = require_calibration(calibration)
    output.mkdir(parents=True, exist_ok=True)
    db = CardDatabase(auto_load=True)
    paths = sorted(source.glob('*.xml.zip'))
    source_manifest = source / 'manifest.json'
    if source_manifest.exists():
        manifest = json.loads(source_manifest.read_text(encoding='utf-8'))
        recorded = {item['file']: item['sha256'] for item in manifest['files']}
        if set(recorded) != {p.name for p in paths}:
            raise ValueError('Source files do not match manifest')
        for path in paths:
            if hashlib.sha256(path.read_bytes()).hexdigest() != recorded[path.name]:
                raise ValueError(f'Source checksum mismatch: {path.name}')
    reasons = Counter()
    accepted = games_accepted = failures = 0
    token = uuid4().hex
    out_path = output / ('candidate_schema_v2.' + token + '.tmp')
    quarantine_path = output / ('quarantine.' + token + '.tmp')
    with out_path.open('w', encoding='utf-8', newline='\n') as out, quarantine_path.open('w', encoding='utf-8', newline='\n') as quarantine:
        for path in paths:
            game_count = 0
            try:
                for record in adapt(path, db):
                    reason = record.get('reason')
                    if reason:
                        reasons[reason] += 1
                        quarantine.write(json.dumps(record, ensure_ascii=False) + '\n')
                    else:
                        out.write(json.dumps(record, ensure_ascii=False) + '\n')
                        accepted += 1
                        game_count += 1
            except (ValueError, KeyError, OSError, ET.ParseError, zipfile.BadZipFile) as exc:
                failures += 1
                reasons['replay_error:' + type(exc).__name__] += 1
                quarantine.write(json.dumps({'replay_file': path.name, 'reason': 'replay_error:' + type(exc).__name__}) + '\n')
            games_accepted += bool(game_count)
    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()
    audit = audit_candidates(out_path, source)
    if audit:
        raise RuntimeError(f'Candidate audit failed; refusing publication: {audit}')
    report = {'source_games': len(paths), 'source_manifest_sha256': digest(source_manifest) if source_manifest.exists() else None,
              'games_with_candidates': games_accepted, 'candidate_audit_errors': audit,
              'candidate_records': accepted, 'quarantined_packets': sum(reasons.values()),
              'quarantine_reasons': dict(reasons.most_common()), 'replay_failures': failures,
              'candidate_sha256': digest(out_path), 'quarantine_sha256': digest(quarantine_path),
              'hdt_calibration': calibration_summary,
              'training_ready': False,
              'blockers': ['paired_firestone_and_sendoption_not_calibrated', 'source_game_overlap_not_verified',
                           'firestone_legality_provenance_not_supported_by_hdt_validator', 'splits_not_frozen'],
              'note': ('Firestone XML loses NONE vs INVALID and target errors. POWER -1 is admitted as legal '
                       'on HDT calibration evidence; packets with targets stay quarantined. Review corpus only.')}
    report_tmp = output / ('report.' + token + '.tmp')
    report_tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(out_path, output / 'candidate_schema_v2.jsonl')
    os.replace(quarantine_path, output / 'quarantine.jsonl')
    os.replace(report_tmp, output / 'report.json')
    return report


def build(source=SOURCE, output=OUTPUT, calibration=CALIBRATION):
    output.mkdir(parents=True, exist_ok=True)
    lock = output / '.firestone-build.lock'
    with lock.open('x', encoding='utf-8') as stream:
        stream.write(str(os.getpid()))
    try:
        return _build(source, output, calibration)
    finally:
        lock.unlink()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--calibration', type=Path, default=CALIBRATION)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.output, args.calibration), ensure_ascii=False, indent=2))
