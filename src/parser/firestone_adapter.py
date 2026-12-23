"""Conservative Firestone XML adaptation; uncertain selections stay quarantined.

Firestone's converter maps NONE and INVALID to -1 and drops target errors.
HDT calibration (firestone_calibrate) measures where INVALID really occurs;
POWER options with -1 are admitted as legal only while that calibration shows
zero POWER INVALID. Attack targets are recomputed from state (attack_target_legal,
calibrated on HDT target errors); targeted plays get requirements from the card text or from
HDT-mined card entries (target_rule); packets with any other targeted option stay quarantined.
END_TURN counts only when the turn ended before the player's TIMEOUT.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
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
ADMITTED_ACTION_TYPES = {'END_TURN', 'PLAY', 'HERO_POWER', 'LOCATION', 'ATTACK'}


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
    """Infer the chosen action from normalized items; no legality is implied.

    An attack is CARD_TARGET on the attacker (absent when unchanged) followed by its ATTACK block;
    a CARD_TARGET before any other block is a targeted play and stays unverified.
    """
    card_target = None
    for item in items:
        if item[0] == 'tag' and item[2] in NOISE_TAGS:
            continue
        if item[0] == 'tag' and item[2] == 'STEP' and item[3] == 'MAIN_END' and item[1] == 1 and card_target is None:
            return {'kind': 'END_TURN'}, ''
        if item[0] == 'tag' and item[2] in TARGET_TAGS and card_target is None and str(item[3]).isdigit():
            card_target = (item[1], int(item[3]))
            continue
        if item[0] == 'block':
            _, kind, entity, target, sub_option, tags = item
            if kind == 'ATTACK':
                if card_target is not None and (card_target[0] != entity or target not in (None, card_target[1])):
                    return None, 'attack_target_unverified'
                defender = card_target[1] if card_target is not None else target
                if not entity or not defender or str(sub_option) not in ('-1', ''):
                    return None, 'attack_target_unverified'
                return {'kind': 'ATTACK', 'entity': entity, 'target': defender, 'zone_position': 0}, ''
            if kind != 'PLAY':
                return None, ('targeted_action_unverified' if card_target is not None
                              else 'action_block_unverified:' + str(kind))
            if card_target is not None:
                # A targeted play: CARD_TARGET on the played card, then its PLAY block.
                if card_target[0] != entity or target not in (None, card_target[1]):
                    return None, 'targeted_action_unverified'
                target = card_target[1]
            if str(sub_option) not in ('-1', ''):
                return None, 'suboption_unverified'
            position = next((int(v) for e, t, v in tags
                             if e == entity and t == 'ZONE_POSITION' and str(v).isdigit() and int(v) > 0), 0)
            return {'kind': 'PLAY', 'entity': entity, 'target': target, 'zone_position': position}, ''
        if card_target is not None:
            return None, 'targeted_action_unverified'
        return None, 'unexpected_event_before_action'
    return None, 'targeted_action_unverified' if card_target is not None else 'no_action_found'


def seconds(ts):
    """'HH:MM:SS.ffffff' (Firestone ts, Power.log prefix) -> seconds of day; None if absent."""
    try:
        h, m, s = ts.split(':')
        return int(h) * 3600 + int(m) * 60 + float(s)
    except (AttributeError, ValueError):
        return None


def end_turn_timer(start, end, timeout):
    """'before' when STEP=MAIN_END came before the player's TIMEOUT ran out.

    The server also ends a turn on timeout; such packets look like END_TURN but were not chosen.
    HDT: every timer-ended turn has elapsed - TIMEOUT >= +2.29 s (firestone_calibrate).
    """
    if start is None or end is None or timeout is None:
        return 'unknown', None
    elapsed = (end - start) % 86400
    return ('before' if elapsed < timeout else 'after'), elapsed


def _main_end_ts(children, index):
    """ts of the first STEP=MAIN_END tag after an Options packet, before the next one."""
    for element in children[index + 1:]:
        if element.tag == 'Options':
            return None
        if element.tag == 'TagChange' and element.get('tag') == '19' and element.get('value') == '12':
            return seconds(element.get('ts'))
    return None


def _main_action_ts(element, names=None, current=None):
    """Turn start: ts of the last STEP=MAIN_ACTION on the game entity inside element, else current."""
    for tag in element.iter('TagChange'):
        if tag.get('tag') == '19' and tag.get('value') == '10' and _to_entity_id(tag.get('entity'), names) == 1:
            current = seconds(tag.get('ts'))
    return current


def _source_timeout(children, index, player_entity_id):
    """Last TIMEOUT (tag 7) of a player entity before children[index], straight from the XML."""
    value = None
    for element in children[:index]:
        for tag in element.iter():
            if tag.tag == 'TagChange' and tag.get('tag') == '7' and tag.get('entity') == player_entity_id:
                value = tag.get('value')
            elif (tag.tag == 'Tag' and tag.get('tag') == '7' and element.tag == 'Player'
                  and element.get('id') == player_entity_id):
                value = tag.get('value')
    return int(value) if value is not None and value.isdigit() else None


def _int_tag(entity, tag):
    """Integer tag value, or None when the tag was never set (get_tag would say 0)."""
    value = entity.tags.get(tag)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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


def is_attacker(entity):
    """A board hero or minion: its option is an attack (abilities come with SubOptions)."""
    return entity is not None and entity.zone == 'PLAY' and entity.card_type in (3, 4)


def attack_target_legal(entities, attacker, target):
    """Can attacker attack target? None when the state cannot decide (hidden target).

    Recomputed from state because Firestone drops target errors; calibrated against
    Power.log target errors in firestone_calibrate. The attacker's own legality is the
    option error, which Firestone keeps.
    """
    if target is None:
        return None
    if target.controller and target.controller == attacker.controller:
        return False
    if not target.card_id:
        return None
    if target.zone == 'PLAY' and target.card_type == 39:
        return None  # HDT: some attackers may hit enemy locations; the enabling state is not identified
    if target.zone != 'PLAY' or target.card_type not in (3, 4):
        return False
    if any(target.get_tag(tag) for tag in ('STEALTH', 'IMMUNE', 'DORMANT', 'UNTOUCHABLE', 'CANT_BE_ATTACKED')):
        return False
    if target.card_type == 3 and (attacker.get_tag('CANNOT_ATTACK_HEROES') or (
            attacker.card_type == 4 and attacker.get_tag('RUSH') and not attacker.get_tag('CHARGE')
            and not attacker.get_tag('NUM_TURNS_IN_PLAY'))):
        return False
    if not attacker.get_tag('IGNORE_TAUNT') and not _taunt_ok(entities, target):
        return False
    return True


def _taunt_ok(entities, target):
    # A starship waiting on its launchpad is UNTOUCHABLE and its Taunt does not apply (HDT).
    def taunting(e):
        return (e.controller == target.controller and e.zone == 'PLAY' and e.card_type == 4 and e.get_tag('TAUNT')
                and not any(e.get_tag(tag) for tag in ('STEALTH', 'DORMANT', 'IMMUNE', 'UNTOUCHABLE')))
    return taunting(target) or not any(taunting(e) for e in entities.values())


TARGET_REQUIREMENTS = OUTPUT / 'target_requirements_hdt.json'
# Requirements the server checks for every targeted play of a source type; calibration
# rejects a card if one of them ever contradicts its Power.log target errors.
GENERIC_REQUIREMENTS = ('REQ_ENEMY_TARGET_NOT_IMMUNE', 'REQ_NONSTEALTH_ENEMY_TARGET', 'REQ_TARGET_NOT_UNTOUCHABLE')
GENERIC_BY_SOURCE = {5: ('REQ_CAN_BE_TARGETED_BY_SPELLS',), 10: ('REQ_CAN_BE_TARGETED_BY_HERO_POWERS',)}


def target_features(entities, player_id, target):
    """The state facts requirement predicates read; None where the state does not say."""
    if target is None:
        return None
    known = bool(target.card_id)
    tags = {k for k, v in target.tags.items() if v not in (0, '0', '', None)} if known else None
    return {'side': None if not target.controller else ('own' if target.controller == player_id else 'enemy'),
            'zone': target.zone, 'known': known, 'card_type': target.card_type if known else None,
            'tags': tags, 'damage': target.get_tag('DAMAGE'), 'atk': target.get_tag('ATK'),
            'school': target.get_tag('SPELL_SCHOOL') if known else None,
            'taunt_ok': _taunt_ok(entities, target) if known else None}


_REQUIREMENT_CHECKS = {
    'REQ_MINION_TARGET': lambda f, p: f['card_type'] == 4,
    'REQ_HERO_OR_MINION_TARGET': lambda f, p: f['card_type'] in (3, 4),
    'REQ_TARGET_NOT_UNTOUCHABLE': lambda f, p: 'UNTOUCHABLE' not in f['tags'],
    # HDT: the server reads these tags; ELUSIVE alone does not block (10 own ELUSIVE targets were legal).
    'REQ_CAN_BE_TARGETED_BY_SPELLS': lambda f, p: 'CANT_BE_TARGETED_BY_SPELLS' not in f['tags'],
    'REQ_CAN_BE_TARGETED_BY_HERO_POWERS': lambda f, p: 'CANT_BE_TARGETED_BY_HERO_POWERS' not in f['tags'],
    'REQ_DAMAGED_TARGET': lambda f, p: f['damage'] > 0,
    'REQ_UNDAMAGED_TARGET': lambda f, p: f['damage'] == 0,
    'REQ_TARGET_MIN_ATTACK': lambda f, p: f['atk'] >= int(p),
    'REQ_TARGET_WITH_SPELL_SCHOOL': lambda f, p: f['school'] == int(p),
    'REQ_TARGET_MUST_HAVE_TAG': lambda f, p: str(p) in f['tags'],
    'REQ_TARGET_WITH_DEATHRATTLE': lambda f, p: 'DEATHRATTLE' in f['tags'],
    'REQ_MUST_TARGET_TAUNTER': lambda f, p: 'TAUNT' in f['tags'],
    'REQ_TARGET_TAUNTER': lambda f, p: f['taunt_ok'],
}
SUPPORTED_REQUIREMENTS = frozenset(_REQUIREMENT_CHECKS) | {
    'REQ_FRIENDLY_TARGET', 'REQ_ENEMY_TARGET', 'REQ_TARGET_NOT_IN_PLAY',
    'REQ_ENEMY_TARGET_NOT_IMMUNE', 'REQ_NONSTEALTH_ENEMY_TARGET'}


def requirement_holds(code, param, f):
    """Does target state f satisfy one PlayReq? None when undecidable or the code is unsupported."""
    side, tags = f['side'], f['tags']
    if code == 'REQ_FRIENDLY_TARGET':
        return None if side is None else side == 'own'
    if code == 'REQ_ENEMY_TARGET':
        return None if side is None else side == 'enemy'
    if code == 'REQ_TARGET_NOT_IN_PLAY':   # cards that pick a card in hand refuse board targets
        return f['zone'] != 'PLAY'
    if not f['known'] or code not in SUPPORTED_REQUIREMENTS:
        return None
    if code in ('REQ_ENEMY_TARGET_NOT_IMMUNE', 'REQ_NONSTEALTH_ENEMY_TARGET'):
        flag = 'IMMUNE' if code == 'REQ_ENEMY_TARGET_NOT_IMMUNE' else 'STEALTH'
        return flag not in tags or (side == 'own' if side else None)
    try:
        return bool(_REQUIREMENT_CHECKS[code](f, param))
    except (TypeError, ValueError):
        return None


def play_requirements(mined, source_type):
    """A card's mined (code, param) requirements plus the generic ones for its source type."""
    generic = GENERIC_REQUIREMENTS + GENERIC_BY_SOURCE.get(source_type, ())
    return sorted({(code, param) for code, param in mined} | {(code, '') for code in generic})


def play_target_legal(requirements, f):
    """All requirements hold: False if any fails, None if none fails but one is undecidable.

    Off-board targets are judged only for cards that pick from hand (REQ_TARGET_NOT_IN_PLAY):
    HDT lists own hand cards as NONE for board-targeting cards too, with no rule found.
    """
    if f is None:
        return None
    if f['zone'] != 'PLAY' and not any(code == 'REQ_TARGET_NOT_IN_PLAY' for code, _ in requirements):
        return None
    verdicts = [requirement_holds(code, param, f) for code, param in requirements]
    if False in verdicts:
        return False
    return None if None in verdicts else True


# Card text -> requirements (stage 3f). Phrases whose requirement this rule cannot express, or whose
# object is not the chosen target, make it abstain.
_TEXT_ABSTAIN = re.compile(
    r"in (your|both players') hands?|card in your|from your deck|or less attack|non-legendary|legendary minion"
    r"|with taunt|deathrattle|bonus effect|\b(mech|demon|beast|murloc|dragon|undead|pirate|elemental|naga|totem"
    r"|draenei|quilboar)s?\b|choose a different|another minion|other minion|adjacent|its owner|swap"
    r"|copy of a|\b(draw|discover|summon|recruit|get) (an?|two|three) (random )?(friendly |enemy )?(minion|character)"
    r"|\{\d\}")
_TEXT_KEYWORDS = re.compile(r"^(?:(?:hero power|lifesteal|tradeable|shattered|forged|infused|taunt|rush|prepare)[.,]? )+")
# Damage or healing with no object: any character.
_TEXT_BARE = re.compile(r"^(?:[a-z ,]*?: )?(?:deal \d+ damage|restore \d+ health|deal damage)[.,]")
# The first chosen object; "a random ..." is not chosen.
_TEXT_OBJECT = re.compile(r"(?<!random )\b(?:an?) (friendly |enemy )?(damaged |undamaged )?(minion|character|enemy)\b")
_TEXT_MIN_ATTACK = re.compile(r"minion with (\d+) or more attack")


def text_requirements(text):
    """Requirements of a targeted play read from its English card text; None when the rule abstains.

    HDT (2026-11-07): wherever it applies, the mined requirements are a subset of these and every
    target error agrees except two cards with known in-sample state disagreements.
    """
    t = re.sub(r'\s+', ' ', (text or '').replace('#', '')).strip().lower()
    if not t or _TEXT_ABSTAIN.search(t):
        return None
    body = _TEXT_KEYWORDS.sub('', t)
    found = _TEXT_OBJECT.search(body)
    bare = _TEXT_BARE.match(body)
    if bare and (found is None or found.start() > bare.end()):
        return frozenset({('REQ_HERO_OR_MINION_TARGET', '')})
    if found is None:
        return None
    side, damage, noun = (found.group(1) or '').strip(), (found.group(2) or '').strip(), found.group(3)
    if noun == 'enemy':
        if side:
            return None
        requirements = {('REQ_ENEMY_TARGET', ''), ('REQ_HERO_OR_MINION_TARGET', '')}
    else:
        requirements = {('REQ_MINION_TARGET', '') if noun == 'minion' else ('REQ_HERO_OR_MINION_TARGET', '')}
        if side:
            requirements.add(('REQ_FRIENDLY_TARGET', '') if side == 'friendly' else ('REQ_ENEMY_TARGET', ''))
    if damage:
        requirements.add(('REQ_DAMAGED_TARGET', '') if damage == 'damaged' else ('REQ_UNDAMAGED_TARGET', ''))
    min_attack = _TEXT_MIN_ATTACK.search(body)
    if min_attack:
        requirements.add(('REQ_TARGET_MIN_ATTACK', min_attack.group(1)))
    return frozenset(requirements)


def card_text_requirements(card_db, card_id):
    card = card_db.get_by_id(card_id) if card_db is not None and card_id else None
    return text_requirements(getattr(card, 'text_en', '')) if card is not None else None


def target_rule(entry, source, card_db):
    """(requirements, 'text' | 'mined') for a targeted play's source, or None while unverified.

    Card text first, unless the card's HDT target errors contradict it; otherwise an admitted mined entry.
    """
    from_text = card_text_requirements(card_db, source.card_id)
    if from_text is not None and not (entry and entry['text_disagree']):
        return play_requirements(sorted(from_text), source.card_type), 'text'
    if entry and entry['admitted'] and source.card_type in entry['source_types']:
        return play_requirements([tuple(r) for r in entry['requirements']], source.card_type), 'mined'
    return None


# Tags of an entity the server created without telling the viewer its card (ENTITY_ID is tag 53).
BARE_ENTITY_TAGS = {'ZONE', 'CONTROLLER', 'ENTITY_ID', '53'}


def is_bare_board_entity(entity):
    """In play with no card and no tag beyond zone, controller and id, e.g. an enchantment on a hidden card.

    HDT calibration (hidden_board:*) shows every such entity later revealed is an enchantment and none
    is ever an option source or target.
    """
    return entity.zone == 'PLAY' and not entity.card_id and set(entity.tags) <= BARE_ENTITY_TAGS


def cost_known(entity, card_db):
    """The live cost is known: a COST tag, or none on a card whose CardDefs cost is 0.

    Firestone XML, like Power.log, omits zero-valued tags. Over all 1,758 Firestone games (2026-11-07)
    a revealed card with CardDefs cost 0 had no COST tag 89,598 times and a nonzero live cost was
    always tagged (275 reveals); 2,857 of 2,858 plays of such untagged cards spent no mana (the other,
    OG_114, spends mana by its effect). Untagged cards with a nonzero CardDefs cost stay unverified.
    """
    if not entity.card_id:
        return False
    if 'COST' in entity.tags:
        return True
    card = card_db.get_by_id(entity.card_id)
    return card is not None and card.cost == 0


def _selection_gate(options, items, tracker, tainted, main_player_id=None, turn_clock=(None, None), requirements=None):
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
    if any(not t.get('entity', '').isdigit() for t in options.findall('.//Target')):
        return None, 'malformed_target'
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
    timer = None
    if action['kind'] == 'END_TURN':
        timeout = _int_tag(player_entity, 'TIMEOUT')
        verdict, elapsed = end_turn_timer(*turn_clock, timeout)
        if verdict != 'before':
            return None, 'end_turn_timer_unverified'
        timer = {'elapsed_s': round(elapsed, 3), 'timeout_s': timeout}
    for option in possible:
        owner = tracker.entities.get(int(option.get('entity', '0')))
        if not owner or owner.controller != tracker.active_player_id:
            return None, 'owner_mismatch'
    player_ids = {1} | {pl.entity_id for pl in tracker.players.values()}
    for ent in tracker.entities.values():
        # Hidden enchantments are harmless (their effects live in the host's tags);
        # opponent secrets are hidden by design and only counted.
        if (ent.zone not in ('PLAY', 'SECRET') or ent.card_id or ent.entity_id in player_ids or ent.card_type == 6
                or is_bare_board_entity(ent)):
            continue
        if ent.zone == 'SECRET' and ent.controller != tracker.active_player_id:
            continue
        return None, 'hidden_board_entity'
    # Firestone lost the target errors. Attacks get them back from the calibrated attack rule,
    # targeted plays from the card's HDT-mined requirements (admitted cards only).
    legal_targets, target_rules = {}, {}
    for option in possible:
        targets = [int(t.get('entity')) for t in option.findall('Target')]
        if not targets:
            continue
        source = tracker.entities.get(int(option.get('entity', '0')))
        if is_attacker(source):
            verdicts = {t: attack_target_legal(tracker.entities, source, tracker.entities.get(t)) for t in targets}
            if None in verdicts.values():
                return None, 'attack_target_undecidable'
        else:
            rule = None
            if source is not None and source.card_id:
                rule = target_rule((requirements or {}).get(source.card_id), source, getattr(tracker, 'card_db', None))
            if rule is None:
                return None, 'target_requirements_unverified'
            play_reqs, target_rules[int(option.get('index'))] = rule
            verdicts = {t: play_target_legal(play_reqs, target_features(tracker.entities, tracker.active_player_id,
                                                                    tracker.entities.get(t))) for t in targets}
            if None in verdicts.values():
                return None, 'play_target_undecidable'
            if not any(verdicts.values()):
                return None, 'targeted_play_without_legal_target'   # the card may then be playable untargeted
        legal_targets[int(option.get('index'))] = verdicts
    if action['kind'] == 'PLAY':
        actor = tracker.entities.get(action['entity'])
        if actor is None:
            return None, 'selection_not_found'
        positioned, admitted = _play_kind(actor)
        if not admitted:
            return None, 'action_type_unverified'
        if not cost_known(actor, tracker.card_db):
            return None, 'card_or_dynamic_cost_unverified'
    elif action['kind'] == 'ATTACK':
        if not is_attacker(tracker.entities.get(action['entity'])):
            return None, 'action_type_unverified'
        positioned = False
    else:
        positioned = False
    selection, reason = select_option(options, action, positioned)
    if reason:
        return None, reason
    if action.get('target') is not None and not legal_targets.get(selection['option_id'], {}).get(action['target']):
        return None, 'selection_illegal_by_rule'
    selection['legal_targets'] = legal_targets
    selection['target_rules'] = target_rules
    for ent in tracker.entities.values():
        if ent.controller == tracker.active_player_id and ent.zone == 'HAND' and not cost_known(ent, tracker.card_db):
            return None, 'hand_visibility_or_cost_unverified'
    for player in tracker.players.values():
        hero = tracker.entities.get(player.hero_entity_id or 0)
        if not hero or not hero.card_id or 'HEALTH' not in hero.tags:
            return None, 'hero_state_unverified'
        powers = [e for e in tracker.entities.values()
                  if e.controller == player.player_id and e.zone == 'PLAY' and e.card_type == 10]
        if len(powers) != 1 or not cost_known(powers[0], tracker.card_db):
            return None, 'hero_power_unverified'
        player.hero_power_entity_id = powers[0].entity_id
    if timer:
        selection['end_turn_timer'] = timer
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
        verdicts = selection.get('legal_targets', {}).get(int(o.attrib['index']), {})
        for target in o.findall('Target'):
            tid = int(target.get('entity'))
            tracker.process_event(PowerEvent('OPTION_TARGET', {
                'entity': {'id': tid}, 'error': 'NONE' if verdicts.get(tid) else 'ATTACK_RULE_ILLEGAL'}))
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


def adapt(path, card_db, requirements=None):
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
    turn_start = None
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
                turn_clock = (turn_start, _main_end_ts(children, index))
                selection, reason = _selection_gate(element, items, tracker, tainted, main_player_id, turn_clock,
                                                    requirements)
                if not reason and 'end_turn_timer' in selection:
                    record['provenance']['end_turn_timer'] = selection['end_turn_timer']
                if not reason:
                    decision = _decision(element, selection, tracker)
                    if decision is None:
                        reason = 'snapshot_unavailable'
                    else:
                        validation = validate_option_decision(decision)
                        legal_targets = selection['legal_targets']
                        # An attacker with no legal target yields no candidate.
                        possible = {int(o.attrib['index']) for o in element.findall('Option')
                                    if o.get('type') == '3' and o.get('error') == '-1'
                                    and (not o.findall('Target') or any(legal_targets[int(o.attrib['index'])].values()))}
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
                                candidate['legality'] = (
                                    'firestone_end_turn' if candidate['type'] == 'END_TURN'
                                    else 'firestone_minus1_attack_rule_hdt_calibrated' if candidate['type'] == 'ATTACK'
                                    else ('firestone_minus1_card_text_requirements_hdt_checked'
                                          if selection['target_rules'][candidate['option_id']] == 'text'
                                          else 'firestone_minus1_card_requirements_hdt_mined')
                                    if candidate['target_id'] is not None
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
            turn_start = _main_action_ts(element, names, turn_start)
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
                targeted_ok = action['target_id'] is not None if action['type'] == 'ATTACK' else (
                    action['target_id'] is None or action['type'] != 'END_TURN')
                if (not targeted_ok or (action['position'] >= 1) != positioned
                        or (action['type'] != 'END_TURN' and action['controller_id'] != r['state']['active_player_id'])):
                    errors['action_identity'] += 1
                if any(action.get(k) != r['gold_action'].get(k) for k in ('option_id', 'sub_option_id', 'target_id', 'position', 'type')):
                    errors['gold_mismatch'] += 1
                if any((c['mana_cost'] > r['state']['mana'] and not c.get('alternate_cost')) or c['is_tradeable']
                       for c in candidates):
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
                options = {int(o.get('index')): o for o in children[i].findall('Option')
                           if o.get('type') == '3' and o.get('error') == '-1'}
                possible = {k: o.get('entity') for k, o in options.items()}
                listed = {k: [int(t.get('entity')) for t in o.findall('Target')] for k, o in options.items()}
                ends = [o for o in children[i].findall('Option') if o.get('type') == '2']
                chosen_options = {c['option_id'] for c in candidates if c['type'] != 'END_TURN'}
                if (reason or selection['option_id'] != action['option_id'] or selection['position'] != action['position']
                    or selection['target_id'] != action['target_id'] or len(ends) != 1
                    or not {k for k in options if not listed[k]} <= chosen_options <= set(options)
                    or (action['type'] != 'END_TURN' and possible.get(action['option_id']) != str(action['entity_id']))):
                    errors['source_selection_mismatch'] += 1
                # Every candidate target must be listed by its source option; untargeted options get none.
                if any((c['target_id'] is not None) != bool(listed.get(c['option_id']))
                       or (c['target_id'] is not None and c['target_id'] not in listed[c['option_id']])
                       for c in candidates if c['type'] != 'END_TURN'):
                    errors['source_target_mismatch'] += 1
                players = [p for p in game.findall('Player') if p.get('isMainPlayer', '').lower() == 'true']
                main = [int(p.get('playerID')) for p in players]
                if main != [r['state']['active_player_id']]:
                    errors['source_perspective_mismatch'] += 1
                if action['type'] == 'END_TURN':
                    timer = r['provenance']['end_turn_timer']
                    start = None
                    for element in children[:i]:
                        start = _main_action_ts(element, None, start)
                    verdict, elapsed = end_turn_timer(start, _main_end_ts(children, i), timer['timeout_s'])
                    if (verdict != 'before' or abs(elapsed - timer['elapsed_s']) > 0.001
                            or _source_timeout(children, i, players[0].get('id')) != timer['timeout_s']):
                        errors['end_turn_timer_mismatch'] += 1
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
    # END_TURN is admitted only before TIMEOUT: no unchosen (timer-ended) turn may end that early,
    # and timer-ended turns must actually have been observed.
    timer = {cls: {v: counts.get(f'end_turn_timer:{cls}:{v}', 0) for v in ('before', 'after', 'unknown')}
             for cls in ('send_end_turn', 'send_other', 'no_send')}
    if (not timer['send_end_turn']['before'] or timer['send_other']['before'] or timer['no_send']['before']
            or not timer['send_other']['after'] + timer['no_send']['after']):
        raise RuntimeError(f'HDT calibration does not support the END_TURN timer rule: {timer}')
    # Attack targets are recomputed by attack_target_legal: it must never contradict a Power.log
    # target error on any decidable attack option, and attack inference must match SendOption.
    attack = {'options_agree': counts.get('attack:options:agree', 0),
              'options_disagree': counts.get('attack:options:disagree', 0),
              'options_undecidable': counts.get('attack:options:undecidable', 0),
              'targets_disagree': sum(v for k, v in counts.items() if k.startswith('attack:target:') and k.endswith(':disagree')),
              'inference_match': counts.get('infer:targeted:ATTACK:match', 0),
              'inference_mismatch': counts.get('infer:targeted:ATTACK:mismatch', 0)}
    if (not attack['options_agree'] or attack['options_disagree'] or attack['targets_disagree']
            or not attack['inference_match'] or attack['inference_mismatch']):
        raise RuntimeError(f'HDT calibration does not support the attack rule: {attack}')
    # Targeted plays: inference must match SendOption (target included).
    play = {label: (counts.get(f'infer:targeted:{label}:match', 0), counts.get(f'infer:targeted:{label}:mismatch', 0))
            for label in ('PLAY_target', 'PLAY_positioned_target')}
    if any(not match or mismatch for match, mismatch in play.values()):
        raise RuntimeError(f'HDT calibration does not support targeted-play inference: {play}')
    # Bare board entities (is_bare_board_entity) are skipped by the hidden-entity check: in HDT every
    # revealed one must be an enchantment, and none may be an option source or target.
    hidden = {k.removeprefix('hidden_board:'): v for k, v in counts.items() if k.startswith('hidden_board:')}
    # Card-text requirements: the rule must be checked on HDT cards; contradicted cards are excluded per card.
    text = {k.removeprefix('targets:text:'): v for k, v in counts.items() if k.startswith('targets:text:')}
    if not text.get('options:agree'):
        raise RuntimeError(f'HDT calibration does not check the card-text requirement rule: {text}')
    if (not hidden.get('revealed:ENCHANTMENT') or hidden.get('option_ref')
            or any(k.startswith('revealed:') and k != 'revealed:ENCHANTMENT' for k in hidden)):
        raise RuntimeError(f'HDT calibration does not support skipping bare board entities: {hidden}')
    return {'games_read': counts.get('games_read'), 'power_none': none, 'power_invalid': invalid,
            'end_turn_invalid': counts.get('error:option:END_TURN:INVALID', 0),
            'untargeted_inference_match_mismatch': inference, 'end_turn_timer': timer, 'attack': attack,
            'targeted_play_inference_match_mismatch': play, 'bare_board_entities': hidden,
            'card_text_requirements': text,
            'target_requirements_sha256': counts.get('targets:requirements_sha256'),
            'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}


MIN_REQUIREMENT_GAMES = 3


def require_target_requirements(path, expected_sha256):
    """Load the HDT-mined requirement table that the calibration counts point to.

    Admitted cards must have no disagreement with Power.log target errors, in-sample and
    leave-one-game-out, and must be seen in enough games. Every entry must carry its card-text check
    (text_disagree), which target_rule reads.
    """
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise RuntimeError('Target requirement table does not match the calibration it came from')
    table = json.loads(raw)
    for card, entry in table.items():
        if 'text_disagree' not in entry:
            raise RuntimeError(f'Requirement table predates the card-text check: {card}')
        if entry['admitted'] and (entry['disagree'] or entry['logo_disagree'] or entry['unsupported']
                                  or entry['games'] < MIN_REQUIREMENT_GAMES):
            raise RuntimeError(f'Admitted card fails the requirement gate: {card} {entry}')
    return table


def _build(source, output, calibration=CALIBRATION, requirements_path=TARGET_REQUIREMENTS):
    """Write a separate candidate corpus; never overwrite the frozen HDT split."""
    calibration_summary = require_calibration(calibration)
    requirements = require_target_requirements(requirements_path, calibration_summary['target_requirements_sha256'])
    calibration_summary['target_requirements'] = {
        'cards': len(requirements), 'admitted': sum(e['admitted'] for e in requirements.values())}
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
                for record in adapt(path, db, requirements):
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
                       'on HDT calibration evidence; attack targets are recomputed by a state rule calibrated on '
                       'HDT target errors; targeted plays use requirements read from the card text (checked card '
                       'by card against HDT target errors, contradicted cards excluded) or, where the text rule '
                       'abstains, requirements mined from HDT target errors without disagreement. Review corpus only.')}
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
