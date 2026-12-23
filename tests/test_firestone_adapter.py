"""Conservative Firestone XML -> schema-v2 selection inference tests."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from types import SimpleNamespace

import pytest

from src.parser.firestone_adapter import (
    _main_action_ts, _main_end_ts, _play_kind, _process_node, _selection_gate, attack_target_legal,
    audit_candidates, cost_known, end_turn_timer, infer_action, play_requirements, play_target_legal, require_calibration,
    require_target_requirements, requirement_holds, select_option, target_features, target_rule, text_requirements,
    xml_items,
)
from src.parser.firestone_calibrate import _bare_board, _turn_step, mine_requirements
from src.parser.hsreplay_xml_parser import parse_hsreplay_xml_events
from src.parser.log_parser import PowerEvent
from src.parser.state_tracker import Entity, GameStateTracker, PlayerState


def _xml(xml: str) -> ET.Element:
    return ET.fromstring(xml)


def _items(*fragments: str):
    return xml_items([_xml(f) for f in fragments])


def _play(entity=30, target=None, zone_position=0):
    return {'kind': 'PLAY', 'entity': entity, 'target': target, 'zone_position': zone_position}


END_AND_SPELL = ('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                 '<Option index="1" type="3" entity="30" error="-1" /></Options>')
# CardDefs costs for the fake card database of tracker fixtures.
CARD_COSTS = {'SPELL': 1, 'COIN': 0, 'HP0': 0, 'HP2': 2, 'HERO': 0}
DB = SimpleNamespace(get_by_id=lambda cid: SimpleNamespace(cost=CARD_COSTS[cid]) if cid in CARD_COSTS else None)


# --- infer_action: what follows an Options packet ---

def test_infers_end_turn_from_main_end_step_after_noise_tags() -> None:
    items = _items('<TagChange entity="1" tag="1196" value="3" />', '<TagChange entity="1" tag="19" value="12" />')
    assert infer_action(items) == ({'kind': 'END_TURN'}, '')


def test_infers_play_with_board_position_from_zone_position() -> None:
    items = _items('<Block type="7" entity="30" subOption="-1">'
                   '<TagChange entity="30" tag="49" value="1" />'
                   '<TagChange entity="30" tag="263" value="2" /></Block>')
    assert infer_action(items) == (_play(zone_position=2), '')


def test_infers_targeted_play_from_card_target_and_play_block() -> None:
    assert infer_action(_items('<TagChange entity="1" tag="267" value="44" />'))[1] == 'targeted_action_unverified'
    assert infer_action(_items('<TagChange entity="30" tag="267" value="44" />',
                               '<Block type="7" entity="30" />')) == (_play(target=44), '')
    assert infer_action(_items('<TagChange entity="31" tag="267" value="44" />',
                               '<Block type="7" entity="30" />'))[1] == 'targeted_action_unverified'
    assert infer_action(_items('<TagChange entity="30" tag="267" value="44" />',
                               '<Block type="7" entity="30" target="45" />'))[1] == 'targeted_action_unverified'
    assert infer_action(_items('<TagChange entity="30" tag="267" value="44" />',
                               '<Block type="5" entity="30" />'))[1] == 'targeted_action_unverified'


def test_infers_attack_from_card_target_and_attack_block() -> None:
    attack = {'kind': 'ATTACK', 'entity': 30, 'target': 44, 'zone_position': 0}
    assert infer_action(_items('<TagChange entity="1" tag="1196" value="0" />', '<TagChange entity="30" tag="267" value="44" />',
                               '<Block type="1" entity="30" target="44" />')) == (attack, '')
    # CARD_TARGET is not re-sent when unchanged: the block target alone names the defender.
    assert infer_action(_items('<Block type="1" entity="30" target="44" />')) == (attack, '')
    assert infer_action(_items('<TagChange entity="31" tag="267" value="44" />',
                               '<Block type="1" entity="30" target="44" />'))[1] == 'attack_target_unverified'
    assert infer_action(_items('<Block type="1" entity="30" />'))[1] == 'attack_target_unverified'


def test_unexpected_event_before_action_is_not_skipped() -> None:
    items = _items('<FullEntity id="70" />', '<Block type="7" entity="30" />')
    assert infer_action(items) == (None, 'unexpected_event_before_action')


def test_suboption_block_is_unverified() -> None:
    assert infer_action(_items('<Block type="7" entity="30" subOption="1" />'))[1] == 'suboption_unverified'


# --- select_option: inferred action -> option id ---

def test_matches_direct_option_and_target() -> None:
    options = _xml('<Options id="9"><Option index="0" type="2" entity="0" error="-1" />'
                   '<Option index="3" type="3" entity="30" error="-1"><Target index="0" entity="42" /></Option></Options>')
    assert select_option(options, _play(target=42), False) == (
        {'option_id': 3, 'target_id': 42, 'sub_option_id': -1, 'position': 0}, '')


def test_selects_end_turn_option() -> None:
    assert select_option(_xml(END_AND_SPELL), {'kind': 'END_TURN'}, False) == (
        {'option_id': 0, 'target_id': None, 'sub_option_id': -1, 'position': 0}, '')


def test_positioned_play_requires_zone_position() -> None:
    options = _xml(END_AND_SPELL)
    assert select_option(options, _play(zone_position=3), True)[0]['position'] == 3
    assert select_option(options, _play(), True) == (None, 'position_unverified')


def test_ignores_non_none_error_but_accepts_minus1_option() -> None:
    options = _xml('<Options id="1"><Option index="0" type="3" entity="30" error="14" />'
                   '<Option index="1" type="3" entity="30" error="-1" /></Options>')
    assert select_option(options, _play(), False)[0]['option_id'] == 1


def test_rejects_when_only_matching_option_has_error() -> None:
    options = _xml('<Options id="1"><Option index="0" type="3" entity="30" error="14" /></Options>')
    assert select_option(options, _play(), False) == (None, 'selection_not_found')


def test_rejects_unverified_suboption_even_when_direct_match_exists() -> None:
    options = _xml('<Options id="1"><Option index="0" type="3" entity="30" error="-1" />'
                   '<Option index="1" type="3" entity="31" error="-1"><SubOption index="0" entity="99" /></Option></Options>')
    assert select_option(options, _play(), False) == (None, 'suboption_unverified')


def test_rejects_ambiguous_duplicate_valid_selection() -> None:
    options = _xml('<Options id="1"><Option index="0" type="3" entity="30" error="-1" />'
                   '<Option index="1" type="3" entity="30" error="-1" /></Options>')
    assert select_option(options, _play(), False) == (None, 'ambiguous_selection')


def test_requires_exact_target_match() -> None:
    options = _xml('<Options id="1"><Option index="0" type="3" entity="30" error="-1">'
                   '<Target index="0" entity="42" /></Option></Options>')
    assert select_option(options, _play(target=43), False) == (None, 'selection_not_found')


def test_play_kind_admits_hero_power_and_rejects_board_minion() -> None:
    hero_power = Entity(entity_id=5, card_id='HP', tags={'ZONE': 'PLAY', 'CARDTYPE': 10})
    minion_in_hand = Entity(entity_id=6, card_id='M', tags={'ZONE': 'HAND', 'CARDTYPE': 4})
    minion_on_board = Entity(entity_id=7, card_id='M', tags={'ZONE': 'PLAY', 'CARDTYPE': 4})
    assert _play_kind(hero_power) == (False, True)
    assert _play_kind(minion_in_hand) == (True, True)
    assert _play_kind(minion_on_board) == (False, False)


# --- _selection_gate ---

def test_rejects_prior_unsupported_event_before_interpreting_options():
    assert _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), None, True) == (
        None, 'unsupported_prior_entity_event')


def test_several_minus1_alternatives_pass_to_state_checks():
    # HDT calibration: POWER options are never INVALID, so -1 alternatives are legal candidates.
    options = _xml('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                   '<Option index="1" type="3" entity="30" error="-1" />'
                   '<Option index="2" type="3" entity="31" error="-1" /></Options>')
    tracker = SimpleNamespace(current_turn=0, active_player_id=1, players={})
    assert _selection_gate(options, _items('<Block type="7" entity="30" />'), tracker, False, 1) == (None, 'active_player_unknown')


def test_rejects_targeted_play_without_admitted_requirements():
    # A targeted spell gets its target errors back only from an admitted HDT-mined card entry.
    options = _xml('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                   '<Option index="1" type="3" entity="30" error="-1"><Target index="0" entity="42" /></Option></Options>')
    assert _selection_gate(options, _items('<Block type="7" entity="30" target="42" />'), _board_tracker(6), False, 1) == (
        None, 'target_requirements_unverified')


def test_opponent_turn_is_not_misattributed_to_main_player():
    tracker = SimpleNamespace(current_turn=2, active_player_id=2, players={2: object()})
    assert _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), tracker, False, 1) == (
        None, 'main_player_unverified_or_inactive')


# --- END_TURN vs. turn timer ---

def test_end_turn_timer_requires_main_end_before_timeout():
    assert end_turn_timer(100.0, 160.0, 75) == ('before', 60.0)
    assert end_turn_timer(100.0, 175.0, 75)[0] == 'after'
    assert end_turn_timer(86390.0, 20.0, 75) == ('before', 30.0)   # across midnight
    assert end_turn_timer(None, 20.0, 75)[0] == 'unknown'
    assert end_turn_timer(1.0, 20.0, None)[0] == 'unknown'


def test_turn_clock_is_read_from_step_tags():
    children = [_xml('<Block type="5" entity="1"><TagChange ts="10:00:00.5" entity="1" tag="19" value="10"/></Block>'),
                _xml(END_AND_SPELL),
                _xml('<TagChange ts="10:00:40.0" entity="2" tag="7" value="75"/>'),
                _xml('<TagChange ts="10:01:00.5" entity="1" tag="19" value="12"/>'),
                _xml('<Options id="2"/>'),
                _xml('<TagChange ts="10:02:00.0" entity="1" tag="19" value="12"/>')]
    assert _main_action_ts(children[0], None, 5.0) == 36000.5
    assert _main_action_ts(children[2], None, 5.0) == 5.0
    assert _main_end_ts(children, 1) == 36060.5
    assert _main_end_ts(children, 3) is None   # stops at the next Options packet


def _end_turn_tracker(timeout):
    tracker = _board_tracker(6)
    if timeout is not None:
        tracker.entities[2].tags['TIMEOUT'] = str(timeout)
    return tracker


@pytest.mark.parametrize('timeout, clock, expected', [
    (75, (0.0, 80.0), 'end_turn_timer_unverified'),   # timer ran out: not a chosen END_TURN
    (None, (0.0, 30.0), 'end_turn_timer_unverified'),
    (75, (None, 30.0), 'end_turn_timer_unverified'),
    (75, (0.0, 30.0), 'hero_state_unverified'),       # passes the timer check
])
def test_end_turn_gate_checks_timer(timeout, clock, expected):
    items = _items('<TagChange entity="1" tag="19" value="12" />')
    assert _selection_gate(_xml(END_AND_SPELL), items, _end_turn_tracker(timeout), False, 1, clock) == (None, expected)


def _ev(tag, value, entity, ts='10:00:00.0'):
    return PowerEvent('TAG_CHANGE', {'entity': entity, 'tag': tag, 'value': value},
                      f'D {ts} GameState.DebugPrintPower() - TAG_CHANGE')


def test_calibration_classifies_turn_end_against_timeout():
    counts, state = Counter(), {'start': None, 'packet': None, 'timeouts': {}, 'current': None}
    game = {'name': 'GameEntity'}
    _turn_step(_ev('TIMEOUT', '75', {'id': 2}), state, None, counts)
    _turn_step(_ev('CURRENT_PLAYER', '1', {'name': 'Me#1'}), state, None, counts)
    _turn_step(_ev('STEP', 'MAIN_ACTION', game, '10:00:00.0'), state, None, counts)
    state['packet'] = 'open'
    _turn_step(_ev('STEP', 'MAIN_END', game, '10:01:20.0'), state, None, counts)
    assert counts == {'end_turn_timer:no_send:after': 1}

    pending = (_xml(END_AND_SPELL), {'selected_option': 0}, [], None, {'timer': None})
    _turn_step(_ev('STEP', 'MAIN_ACTION', game, '10:02:00.0'), state, pending, counts)
    state['packet'] = 'sent'
    _turn_step(_ev('STEP', 'MAIN_END', game, '10:02:30.0'), state, pending, counts)
    assert counts['end_turn_timer:send_end_turn:before'] == 1 and pending[4]['timer'] == 'before'
    _turn_step(_ev('STEP', 'MAIN_END', game, '10:03:30.0'), state, pending, counts)   # opponent's turn end
    assert sum(counts.values()) == 2


# --- attack-target legality ---

def _ent(eid, card='C', **tags):
    return Entity(entity_id=eid, card_id=card, tags={'ZONE': 'PLAY', 'CARDTYPE': 4, 'CONTROLLER': 2, **tags})


ATTACKER = _ent(30, CONTROLLER=1, NUM_TURNS_IN_PLAY=1)
HERO = _ent(64, 'HERO', CARDTYPE=3)


def _legal(target, *others, attacker=ATTACKER):
    entities = {e.entity_id: e for e in (attacker, target, *others)}
    return attack_target_legal(entities, attacker, target)


def test_attack_rule_enemy_side_and_hidden_targets():
    assert _legal(_ent(31, CONTROLLER=1)) is False                  # REQ_ENEMY_TARGET
    assert _legal(_ent(31, '', CONTROLLER=1)) is False
    assert _legal(_ent(41, '')) is None                              # hidden enemy entity
    assert _legal(_ent(41, ZONE='HAND')) is False
    assert _legal(_ent(41, CARDTYPE=39)) is None                     # enemy location: not decidable
    assert _legal(_ent(41)) is True and _legal(HERO) is True


@pytest.mark.parametrize('tag', ['STEALTH', 'IMMUNE', 'DORMANT', 'UNTOUCHABLE', 'CANT_BE_ATTACKED'])
def test_attack_rule_untargetable_states(tag):
    assert _legal(_ent(41, **{tag: 1})) is False


def test_attack_rule_taunt():
    taunt = _ent(42, TAUNT=1)
    assert _legal(HERO, taunt) is False and _legal(_ent(41), taunt) is False and _legal(taunt) is True
    assert _legal(HERO, _ent(42, TAUNT=1, STEALTH=1)) is True
    assert _legal(HERO, _ent(42, TAUNT=1, UNTOUCHABLE=1)) is True       # starship on its launchpad
    assert _legal(HERO, _ent(42, TAUNT=1, CONTROLLER=1)) is True        # own taunt does not block
    assert _legal(HERO, taunt, attacker=_ent(30, CONTROLLER=1, IGNORE_TAUNT=1)) is True


def test_attack_rule_rush_and_cannot_attack_heroes():
    fresh_rush = _ent(30, CONTROLLER=1, RUSH=1, NUM_TURNS_IN_PLAY=0)
    assert _legal(HERO, attacker=fresh_rush) is False and _legal(_ent(41), attacker=fresh_rush) is True
    assert _legal(HERO, attacker=_ent(30, CONTROLLER=1, RUSH=1, CHARGE=1)) is True
    assert _legal(HERO, attacker=_ent(30, CONTROLLER=1, RUSH=1, NUM_TURNS_IN_PLAY=1)) is True
    assert _legal(HERO, attacker=_ent(30, CONTROLLER=1, CANNOT_ATTACK_HEROES=1, NUM_TURNS_IN_PLAY=2)) is False


ATTACK_OPTIONS = ('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                  '<Option index="1" type="3" entity="50" error="-1"><Target index="0" entity="64" />'
                  '<Target index="1" entity="42" /><Target index="2" entity="51" /></Option></Options>')


def _attack_tracker(*extra):
    tracker = _board_tracker(6)
    for e in (_ent(50, CONTROLLER=1, NUM_TURNS_IN_PLAY=1), _ent(51, CONTROLLER=1), HERO, *extra):
        tracker.entities[e.entity_id] = e
    return tracker


def test_attack_gate_checks_the_chosen_target():
    attack_hero = _items('<Block type="1" entity="50" target="64" />')
    tracker = _attack_tracker(_ent(42, TAUNT=1))
    assert _selection_gate(_xml(ATTACK_OPTIONS), attack_hero, tracker, False, 1) == (None, 'selection_illegal_by_rule')
    tracker = _attack_tracker(_ent(42))
    assert _selection_gate(_xml(ATTACK_OPTIONS), attack_hero, tracker, False, 1) == (None, 'hero_state_unverified')
    tracker = _attack_tracker(_ent(42, CARDTYPE=39))
    assert _selection_gate(_xml(ATTACK_OPTIONS), attack_hero, tracker, False, 1) == (None, 'attack_target_undecidable')


# --- targeted plays: HDT-mined card requirements ---

def _features(target, *others):
    entities = {e.entity_id: e for e in (target, *others)}
    return target_features(entities, 1, target)


def test_requirement_predicates_read_tracked_state():
    own, enemy = _ent(43, CONTROLLER=1), _ent(42)
    assert requirement_holds('REQ_ENEMY_TARGET', '0', _features(enemy)) is True
    assert requirement_holds('REQ_ENEMY_TARGET', '0', _features(own)) is False
    assert requirement_holds('REQ_FRIENDLY_TARGET', '0', _features(own)) is True
    assert requirement_holds('REQ_MINION_TARGET', '0', _features(HERO)) is False
    assert requirement_holds('REQ_TARGET_NOT_IN_PLAY', '0', _features(_ent(44, ZONE='HAND'))) is True
    assert requirement_holds('REQ_TARGET_WITH_SPELL_SCHOOL', '7', _features(_ent(44, SPELL_SCHOOL=7))) is True
    assert requirement_holds('REQ_TARGET_MUST_HAVE_TAG', '3881', _features(_ent(44, **{'3881': 1}))) is True
    assert requirement_holds('REQ_DAMAGED_TARGET', '0', _features(_ent(44, DAMAGE=2))) is True
    assert requirement_holds('REQ_TARGET_TAUNTER', '0', _features(enemy, _ent(45, TAUNT=1))) is False
    assert requirement_holds('REQ_MINION_TARGET', '0', _features(_ent(46, ''))) is None      # hidden card
    assert requirement_holds('REQ_TARGET_WITH_RACE', '24', _features(enemy)) is None         # unsupported code
    # Generic requirements: spells respect CANT_BE_TARGETED_BY_SPELLS (ELUSIVE alone does not block
    # on HDT), nobody targets enemy stealth.
    spell = play_requirements([], 5)
    assert play_target_legal(spell, _features(_ent(44, CANT_BE_TARGETED_BY_SPELLS=1))) is False
    assert play_target_legal(spell, _features(_ent(44, ELUSIVE=1))) is True
    assert play_target_legal(spell, _features(_ent(44, STEALTH=1))) is False
    assert play_target_legal(spell, _features(_ent(44, STEALTH=1, CONTROLLER=1))) is True
    assert play_target_legal(play_requirements([], 4), _features(_ent(44, CANT_BE_TARGETED_BY_SPELLS=1))) is True
    # Hand targets are judged only for cards that pick from hand.
    in_hand = _features(_ent(44, ZONE='HAND', CONTROLLER=1))
    assert play_target_legal(play_requirements([('REQ_ENEMY_TARGET', '0')], 5), in_hand) is None
    picker = play_requirements([('REQ_TARGET_NOT_IN_PLAY', '0'), ('REQ_FRIENDLY_TARGET', '0')], 5)
    assert play_target_legal(picker, in_hand) is True
    assert play_target_legal(picker, _features(_ent(43, CONTROLLER=1))) is False


SPELL_OPTIONS = ('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                 '<Option index="1" type="3" entity="30" error="-1"><Target index="0" entity="42" />'
                 '<Target index="1" entity="43" /></Option></Options>')
ENEMY_ONLY = {'SPELL': {'admitted': True, 'source_types': [5], 'requirements': [['REQ_ENEMY_TARGET', '0']]}}


def _spell_tracker():
    tracker = _board_tracker(6)
    for e in (_ent(42), _ent(43, CONTROLLER=1)):
        tracker.entities[e.entity_id] = e
    return tracker


@pytest.mark.parametrize('target,requirements,expected', [
    (42, ENEMY_ONLY, 'hero_state_unverified'),              # legal target: passes to the next check
    (43, ENEMY_ONLY, 'selection_illegal_by_rule'),
    (42, {'SPELL': {**ENEMY_ONLY['SPELL'], 'admitted': False}}, 'target_requirements_unverified'),
    (42, {'SPELL': {**ENEMY_ONLY['SPELL'], 'source_types': [4]}}, 'target_requirements_unverified'),
    (42, {'SPELL': {**ENEMY_ONLY['SPELL'], 'requirements': [['REQ_TARGET_WITH_RACE', '24']]}}, 'play_target_undecidable'),
    (42, {'SPELL': {**ENEMY_ONLY['SPELL'], 'requirements': [['REQ_DAMAGED_TARGET', '0']]}},
     'targeted_play_without_legal_target'),
])
def test_targeted_play_gate_uses_mined_requirements(target, requirements, expected):
    items = _items(f'<TagChange entity="30" tag="267" value="{target}" />', '<Block type="7" entity="30" />')
    assert _selection_gate(_xml(SPELL_OPTIONS), items, _spell_tracker(), False, 1, requirements=requirements) == (None, expected)


def test_mining_admits_only_cards_without_leave_one_game_out_disagreement():
    own, enemy, hero = _ent(43, CONTROLLER=1), _ent(42), _ent(64, 'HERO', CARDTYPE=3)
    f = {e.entity_id: _features(e) for e in (own, enemy, hero)}
    plays = []
    for game in ('g1', 'g2', 'g3'):
        plays.append(('X', 5, game, [('REQ_ENEMY_TARGET', '0', f[43]), ('NONE', '0', f[42])]))
        plays.append(('Y', 5, game, [('REQ_ENEMY_TARGET', '0', f[43]), ('NONE', '0', f[42])]))
        plays.append(('Z', 5, game, [('REQ_TARGET_WITH_RACE', '24', f[43]), ('NONE', '0', f[42])]))
    plays.append(('X', 5, 'g3', [('NONE', '0', f[64])]))
    plays.append(('Y', 5, 'g3', [('REQ_MINION_TARGET', '0', f[64])]))   # a requirement seen in one game only
    table = mine_requirements(plays)
    assert table['X']['requirements'] == [['REQ_ENEMY_TARGET', '0']] and table['X']['admitted']
    assert table['X']['games'] == 3 and table['X']['logo'] == {'agree': 4} and table['X']['in_sample'] == {'agree': 4}
    # In-sample the mined set explains every error; judged without its own game, g3 disagrees.
    assert table['Y']['in_sample'] == {'agree': 4} and table['Y']['logo_disagree'] == 1 and not table['Y']['admitted']
    assert table['Z']['unsupported'] == ['REQ_TARGET_WITH_RACE'] and not table['Z']['admitted']
    assert not mine_requirements([p for p in plays if p[2] != 'g3'])['X']['admitted']   # fewer than 3 games


def test_requirement_table_must_match_calibration(tmp_path):
    entry = {'admitted': True, 'disagree': 0, 'logo_disagree': 0, 'unsupported': [], 'games': 3,
             'in_sample': {'agree': 3}, 'logo': {'agree': 3}, 'requirements': [], 'source_types': [5],
             'text_requirements': None, 'text': {}, 'text_disagree': 0}
    path = tmp_path / 'req.json'
    path.write_text(json.dumps({'X': entry}), encoding='utf-8')
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert require_target_requirements(path, sha)['X']['admitted']
    with pytest.raises(RuntimeError):
        require_target_requirements(path, '0' * 64)
    for bad in ({'disagree': 1}, {'logo_disagree': 1}, {'games': 2}, {'unsupported': ['REQ_X']}):
        path.write_text(json.dumps({'X': {**entry, **bad}}), encoding='utf-8')
        with pytest.raises(RuntimeError):
            require_target_requirements(path, hashlib.sha256(path.read_bytes()).hexdigest())
    # A table built before the card-text check cannot say which cards contradict their text.
    path.write_text(json.dumps({'X': {k: v for k, v in entry.items() if k != 'text_disagree'}}), encoding='utf-8')
    with pytest.raises(RuntimeError):
        require_target_requirements(path, hashlib.sha256(path.read_bytes()).hexdigest())


# --- targeted plays: requirements from card text ---

M, H, F, E = 'REQ_MINION_TARGET', 'REQ_HERO_OR_MINION_TARGET', 'REQ_FRIENDLY_TARGET', 'REQ_ENEMY_TARGET'


@pytest.mark.parametrize('text,expected', [
    ('Deal 3 damage to a minion. If it dies, draw a card.', {M}),
    ('Lifesteal Deal 3 damage to a minion.', {M}),
    ('Hero Power Deal 1 damage.', {H}),
    ('Restore #8 Health. Discover a spell.', {H}),
    ('Deal 2 damage. Deal 1 damage to a random enemy minion.', {H}),     # the random one is not chosen
    ('Battlecry: Give a friendly minion Windfury.', {M, F}),
    ('Silence an enemy minion. Outcast: Draw a card.', {M, E}),
    ('Battlecry: Freeze an enemy.', {E, H}),
    ('Deal 3 damage to a character and Freeze it.', {H}),
    ('Deal 2 damage to an undamaged minion.', {M, 'REQ_UNDAMAGED_TARGET'}),
    ('Give a damaged minion +3 Attack.', {M, 'REQ_DAMAGED_TARGET'}),
    ('Destroy a minion with 7 or more Attack.', {M, 'REQ_TARGET_MIN_ATTACK'}),
    # Abstain: requirements the rule cannot express, or an object that is not the chosen target.
    ('Give a friendly Mech +2 Attack and Rush.', None),
    ('Destroy a Legendary minion.', None),
    ('Destroy a non-Legendary minion, then return it to life.', None),
    ('Destroy a minion with 3 or less Attack.', None),
    ('Battlecry: Choose a card in your hand to discard.', None),
    ('Draw a minion. Give it +1/+1.', None),
    ('Summon two random 4-Cost minions.', None),
    ('Gain 1 Mana Crystal this turn only.', None),
    ('{0} {1}', None),
    ('', None),
])
def test_text_requirements_read_the_chosen_object(text, expected):
    got = text_requirements(text)
    assert (None if got is None else {code for code, _ in got}) == expected
    if expected and 'REQ_TARGET_MIN_ATTACK' in expected:
        assert ('REQ_TARGET_MIN_ATTACK', '7') in got


def _text_db(text):
    return SimpleNamespace(get_by_id=lambda card_id: SimpleNamespace(text_en=text) if card_id == 'SPELL' else None)


def test_target_rule_prefers_card_text_unless_hdt_contradicts_it():
    source = _ent(30, 'SPELL', CARDTYPE=5, ZONE='HAND', CONTROLLER=1)
    mined = {**ENEMY_ONLY['SPELL'], 'text_disagree': 0}
    reqs, kind = target_rule(None, source, _text_db('Deal 2 damage to a minion.'))   # card absent from HDT
    assert kind == 'text' and ('REQ_MINION_TARGET', '') in reqs
    assert target_rule(mined, source, _text_db('Deal 2 damage to a minion.'))[1] == 'text'
    reqs, kind = target_rule({**mined, 'text_disagree': 1}, source, _text_db('Deal 2 damage to a minion.'))
    assert kind == 'mined' and ('REQ_ENEMY_TARGET', '0') in reqs
    assert target_rule({**mined, 'text_disagree': 1, 'admitted': False}, source, _text_db('Deal 2.')) is None
    assert target_rule(None, source, _text_db('Destroy a Legendary minion.')) is None      # rule abstains


def test_targeted_play_gate_judges_targets_by_card_text():
    tracker = _spell_tracker()
    tracker.card_db = _text_db('Silence an enemy minion.')
    for target, expected in ((42, 'hero_state_unverified'), (43, 'selection_illegal_by_rule')):
        items = _items(f'<TagChange entity="30" tag="267" value="{target}" />', '<Block type="7" entity="30" />')
        assert _selection_gate(_xml(SPELL_OPTIONS), items, tracker, False, 1) == (None, expected)


def test_mining_records_card_text_contradictions():
    own, enemy = _ent(43, CONTROLLER=1), _ent(42)
    f = {e.entity_id: _features(e) for e in (own, enemy)}
    plays = [('X', 5, 'g1', [('REQ_FRIENDLY_TARGET', '0', f[42]), ('NONE', '0', f[43])]),
             ('Y', 5, 'g1', [('NONE', '0', f[42]), ('NONE', '0', f[43])])]
    text = {'X': frozenset({('REQ_FRIENDLY_TARGET', ''), ('REQ_MINION_TARGET', '')}),
            'Y': frozenset({('REQ_FRIENDLY_TARGET', ''), ('REQ_MINION_TARGET', '')})}
    table = mine_requirements(plays, text.get)
    assert table['X']['text'] == {'agree': 1} and table['X']['text_disagree'] == 0
    assert table['Y']['text'] == {'disagree': 1} and table['Y']['text_disagree'] == 1   # enemy target was legal
    assert mine_requirements(plays)['X']['text_requirements'] is None


# --- hidden entities and transforms ---

def test_hidden_card_does_not_keep_revealed_identity_in_hand():
    entity = Entity(entity_id=30, card_id='TEST_CARD', name='Card',
                    tags={'ZONE': 'PLAY', 'CONTROLLER': 1, 'CARDTYPE': 4, 'COST': 3})
    tracker = SimpleNamespace(entities={30: entity})
    assert not _process_node(_xml('<HideEntity entity="30" zone="3"/>'), tracker, {})
    assert entity.zone == 'HAND'
    assert entity.controller == 1
    assert entity.card_id == ''
    assert 'COST' not in entity.tags


def _board_tracker(hidden_card_type):
    player = Entity(entity_id=2, tags={'CURRENT_PLAYER': 1, 'RESOURCES': 5})
    spell = Entity(entity_id=30, card_id='SPELL', tags={'ZONE': 'HAND', 'CONTROLLER': 1, 'CARDTYPE': 5, 'COST': 1})
    hidden = Entity(entity_id=40, card_id='OLD', tags={'ZONE': 'PLAY', 'CONTROLLER': 2, 'CARDTYPE': hidden_card_type})
    tracker = SimpleNamespace(current_turn=3, active_player_id=1, card_db=DB,
                              players={1: SimpleNamespace(entity_id=2, player_id=1, hero_entity_id=None)},
                              entities={2: player, 30: spell, 40: hidden})
    assert not _process_node(_xml('<HideEntity entity="40" zone="1"/>'), tracker, {})
    return tracker


def test_hidden_board_minion_rejects_only_the_current_decision():
    tracker = _board_tracker(4)
    assert tracker.entities[40].card_type == 4
    assert _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), tracker, False, 1) == (
        None, 'hidden_board_entity')


def test_hidden_board_enchantment_does_not_block_decision():
    # Passes the hidden-entity check and stops at the next (hero) check of this minimal tracker.
    result = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), _board_tracker(6), False, 1)
    assert result == (None, 'hero_state_unverified')


def _bare_tracker(**extra):
    tracker = _board_tracker(6)
    tracker.entities[41] = Entity(entity_id=41, tags={'ZONE': 'PLAY', 'CONTROLLER': 2, '53': 41, **extra})
    return tracker


def test_bare_board_entity_does_not_block_decision():
    # Created with only zone, controller and id (an enchantment on a hidden card): passes the hidden-entity check.
    result = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), _bare_tracker(), False, 1)
    assert result == (None, 'hero_state_unverified')


def test_board_entity_with_more_than_bare_tags_still_blocks():
    result = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), _bare_tracker(ATK=2), False, 1)
    assert result == (None, 'hidden_board_entity')


# --- untagged zero cost ---

def test_untagged_cost_is_known_only_for_zero_cost_cards():
    # Firestone XML, like Power.log, omits zero-valued tags: COST is absent on a card that costs 0.
    def hand(card, **tags):
        return Entity(entity_id=50, card_id=card, tags={'ZONE': 'HAND', 'CONTROLLER': 1, **tags})
    assert cost_known(hand('SPELL', COST=3), DB)
    assert cost_known(hand('COIN'), DB)
    assert not cost_known(hand('SPELL'), DB)     # nonzero CardDefs cost without a tag stays unverified
    assert not cost_known(hand('UNKNOWN'), DB)
    assert not cost_known(hand(''), DB)


def _cost_tracker(*hand):
    tracker = _board_tracker(6)
    for e in hand:
        tracker.entities[e.entity_id] = e
    return tracker


@pytest.mark.parametrize('card,expected', [('COIN', 'hero_state_unverified'), ('SPELL', 'hand_visibility_or_cost_unverified')])
def test_hand_gate_accepts_untagged_zero_cost_card(card, expected):
    coin = Entity(entity_id=50, card_id=card, tags={'ZONE': 'HAND', 'CONTROLLER': 1, 'CARDTYPE': 5})
    result = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), _cost_tracker(coin), False, 1)
    assert result == (None, expected)


def test_played_untagged_zero_cost_card_passes_cost_check():
    tracker = _cost_tracker()
    tracker.entities[30] = Entity(entity_id=30, card_id='COIN', tags={'ZONE': 'HAND', 'CONTROLLER': 1, 'CARDTYPE': 5})
    result = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), tracker, False, 1)
    assert result == (None, 'hero_state_unverified')


@pytest.mark.parametrize('power,expected', [('HP0', ''), ('HP2', 'hero_power_unverified')])
def test_hero_power_gate_accepts_untagged_zero_cost_power(power, expected):
    tracker = _cost_tracker()
    tracker.players[1].hero_entity_id = 60
    tracker.entities[60] = Entity(entity_id=60, card_id='HERO', tags={'ZONE': 'PLAY', 'CONTROLLER': 1, 'CARDTYPE': 3, 'HEALTH': 30})
    tracker.entities[61] = Entity(entity_id=61, card_id=power, tags={'ZONE': 'PLAY', 'CONTROLLER': 1, 'CARDTYPE': 10})
    selection, reason = _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), tracker, False, 1)
    assert reason == expected


def test_snapshot_hero_power_cost_falls_back_to_carddefs():
    tracker = GameStateTracker(card_db=DB)
    tracker.players[1] = PlayerState(player_id=1, entity_id=2, hero_power_entity_id=61)
    tracker.entities[61] = Entity(entity_id=61, card_id='HP0', tags={'ZONE': 'PLAY', 'CONTROLLER': 1, 'CARDTYPE': 10})
    assert tracker.take_turn_snapshot().hero_power['cost'] == 0
    tracker.entities[61].tags['COST'] = 3
    assert tracker.take_turn_snapshot().hero_power['cost'] == 3


def test_xml_zone_numbers_follow_hearthdb():
    game = _xml('<Game><TagChange entity="9" tag="49" value="5"/><TagChange entity="9" tag="49" value="7"/></Game>')
    assert [e.data['value'] for e in parse_hsreplay_xml_events(game, {})] == ['REMOVEDFROMGAME', 'SECRET']


def test_calibration_counts_bare_board_entities_and_their_reveals():
    tracker = SimpleNamespace(players={1: SimpleNamespace(entity_id=2)},
                              entities={2: Entity(entity_id=2, tags={'ZONE': 'PLAY'}),
                                        41: Entity(entity_id=41, tags={'ZONE': 'PLAY', 'CONTROLLER': 2, 'ENTITY_ID': 41})})
    db = SimpleNamespace(get_by_id=lambda cid: SimpleNamespace(card_type=SimpleNamespace(name='ENCHANTMENT')))
    bare, seen, counts = set(), Counter(), Counter()
    for event in (PowerEvent('OPTIONS_START', {}), PowerEvent('OPTION_TARGET', {'entity': {'id': 41}}),
                  PowerEvent('OPTIONS_START', {}), PowerEvent('SHOW_ENTITY', {'entity': {'id': 41}, 'card_id': 'X_e'})):
        _bare_board(event, tracker, bare, seen, counts, db)
    assert counts == {'hidden_board:observations': 2, 'hidden_board:option_ref': 1, 'hidden_board:revealed:ENCHANTMENT': 2}
    assert not seen


def test_change_entity_is_replayed_as_transform():
    game = _xml('<Game><ChangeEntity entity="55" cardID="NEW_CARD"><Tag tag="48" value="2"/></ChangeEntity></Game>')
    events = list(parse_hsreplay_xml_events(game, {}))
    assert [e.event_type for e in events] == ['CHANGE_ENTITY', 'TAG_CHANGE']
    assert events[0].data == {'entity': {'id': 55}, 'card_id': 'NEW_CARD'}
    assert events[1].data['tag'] == 'COST'


# --- calibration contract and audit ---

def test_build_refuses_without_calibration_evidence(tmp_path):
    path = tmp_path / 'calibration.json'
    path.write_text(json.dumps({'error:option:POWER:NONE': 10, 'error:option:POWER:INVALID': 1}), encoding='utf-8')
    with pytest.raises(RuntimeError):
        require_calibration(path)
    good = {'error:option:POWER:NONE': 10, 'games_read': 1, 'infer:untargeted:END_TURN:match': 5,
            'infer:untargeted:PLAY:match': 5, 'infer:untargeted:PLAY_positioned:match': 5,
            'end_turn_timer:send_end_turn:before': 5, 'end_turn_timer:no_send:after': 2,
            'attack:options:agree': 5, 'attack:target:NONE:agree': 5, 'infer:targeted:ATTACK:match': 5,
            'infer:targeted:PLAY_target:match': 5, 'infer:targeted:PLAY_positioned_target:match': 5,
            'hidden_board:revealed:ENCHANTMENT': 5, 'targets:text:options:agree': 5}
    path.write_text(json.dumps(good), encoding='utf-8')
    assert require_calibration(path)['power_none'] == 10
    for bad in ({'infer:untargeted:PLAY_positioned:mismatch': 1},
                {'end_turn_timer:no_send:before': 1},          # an unchosen turn end would pass the rule
                {'end_turn_timer:send_other:before': 1},
                {'end_turn_timer:no_send:after': 0},           # rule never exercised on timer-ended turns
                {'attack:options:disagree': 1},
                {'attack:target:REQ_TARGET_TAUNTER:disagree': 1},
                {'infer:targeted:ATTACK:mismatch': 1},
                {'infer:targeted:PLAY_target:mismatch': 1},
                {'infer:targeted:PLAY_positioned_target:match': 0},
                {'hidden_board:revealed:MINION': 1},           # a bare board entity was a real card
                {'hidden_board:option_ref': 1},
                {'hidden_board:revealed:ENCHANTMENT': 0},
                {'targets:text:options:agree': 0}):          # card-text rule never checked on HDT
        path.write_text(json.dumps({**good, **bad}), encoding='utf-8')
        with pytest.raises(RuntimeError):
            require_calibration(path)


def _audit(tmp_path, xml, candidates, chosen_id, provenance=None):
    with zipfile.ZipFile(tmp_path / 'game.xml.zip', 'w') as archive:
        archive.writestr('replay.xml', xml)
    gold = next(c for c in candidates if c['id'] == chosen_id)
    record = {'decision_id': 'firestone:game:option:0001', 'replay_file': 'game.xml.zip',
              'state': {'active_player_id': 1, 'mana': 0}, 'candidates': candidates,
              'gold_action': gold, 'chosen_candidate_id': chosen_id, 'provenance': provenance or {}}
    dataset = tmp_path / 'records.jsonl'
    dataset.write_text(json.dumps(record) + '\n', encoding='utf-8')
    return audit_candidates(dataset, tmp_path)


BASE = {'sub_option_id': -1, 'target_id': None, 'position': 0, 'controller_id': 1, 'mana_cost': 0, 'is_tradeable': False}
END = {**BASE, 'id': 1, 'option_id': 0, 'type': 'END_TURN', 'controller_id': None}
OPTIONS3 = ('<Options><Option index="0" type="2" entity="0" error="-1"/>'
            '<Option index="1" type="3" entity="30" error="-1"/>'
            '<Option index="2" type="3" entity="31" error="-1"/>'
            '<Option index="3" type="3" entity="32" error="14"/></Options>')


def test_audit_rejects_candidate_that_does_not_match_source(tmp_path):
    xml = ('<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + END_AND_SPELL.replace(' id="1"', '') +
           '<Block type="7" entity="99"/></Game></HSReplay>')
    chosen = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30}
    assert _audit(tmp_path, xml, [END, chosen], 2) == {'source_selection_mismatch': 1}


def test_audit_checks_full_candidate_option_set(tmp_path):
    xml = '<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + OPTIONS3 + '<Block type="7" entity="30"/></Game></HSReplay>'
    chosen = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30}
    other = {**BASE, 'id': 3, 'option_id': 2, 'type': 'PLAY', 'entity_id': 31}
    assert _audit(tmp_path, xml, [END, chosen, other], 2) == {}
    assert _audit(tmp_path, xml, [END, chosen], 2) == {'source_selection_mismatch': 1}


def test_audit_exempts_alternate_cost_from_mana_check(tmp_path):
    xml = '<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + OPTIONS3 + '<Block type="7" entity="30"/></Game></HSReplay>'
    chosen = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30}
    other = {**BASE, 'id': 3, 'option_id': 2, 'type': 'PLAY', 'entity_id': 31, 'mana_cost': 5}
    assert _audit(tmp_path, xml, [END, chosen, other], 2) == {'mana_or_tradeable': 1}
    assert _audit(tmp_path, xml, [END, chosen, {**other, 'alternate_cost': 3}], 2) == {}


def test_audit_checks_attack_targets_against_source(tmp_path):
    xml = ('<HSReplay><Game><Player id="2" playerID="1" isMainPlayer="true"/>' + ATTACK_OPTIONS.replace(' id="1"', '') +
           '<TagChange entity="50" tag="267" value="64"/><Block type="1" entity="50" target="64"/></Game></HSReplay>')
    hit = {**BASE, 'id': 2, 'option_id': 1, 'type': 'ATTACK', 'entity_id': 50, 'target_id': 64}
    other = {**hit, 'id': 3, 'target_id': 42}
    assert _audit(tmp_path, xml, [END, hit, other], 2) == {}
    assert _audit(tmp_path, xml, [END, hit, {**other, 'target_id': 99}], 2) == {'source_target_mismatch': 1}
    assert _audit(tmp_path, xml, [END, hit, other], 3) == {'source_selection_mismatch': 1}
    assert _audit(tmp_path, xml, [END, hit, {**other, 'target_id': None}], 2) == {'source_target_mismatch': 1}
    assert _audit(tmp_path, xml, [END, {**hit, 'target_id': None}, other], 2) != {}


def test_audit_accepts_targeted_play_listed_by_source(tmp_path):
    options = ('<Options><Option index="0" type="2" entity="0" error="-1"/>'
               '<Option index="1" type="3" entity="30" error="-1"><Target index="0" entity="42"/><Target index="1" entity="43"/></Option>'
               '<Option index="2" type="3" entity="31" error="-1"/></Options>')
    xml = ('<HSReplay><Game><Player id="2" playerID="1" isMainPlayer="true"/>' + options +
           '<TagChange entity="30" tag="267" value="42"/><Block type="7" entity="30"/></Game></HSReplay>')
    spell = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30, 'target_id': 42}
    other = {**BASE, 'id': 3, 'option_id': 2, 'type': 'HERO_POWER', 'entity_id': 31}
    assert _audit(tmp_path, xml, [END, spell, other], 2) == {}
    assert _audit(tmp_path, xml, [END, spell, {**spell, 'id': 4, 'target_id': 99}, other], 2) == {'source_target_mismatch': 1}


def test_audit_accepts_end_turn_and_positioned_play(tmp_path):
    end_xml = ('<HSReplay><Game><Player id="2" playerID="1" isMainPlayer="true"/>'
               '<TagChange ts="10:00:00.0" entity="2" tag="7" value="75"/>'
               '<TagChange ts="10:00:01.0" entity="1" tag="19" value="10"/>' + OPTIONS3 +
               '<TagChange ts="10:00:31.0" entity="1" tag="19" value="12"/></Game></HSReplay>')
    spell = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30}
    other = {**BASE, 'id': 3, 'option_id': 2, 'type': 'PLAY', 'entity_id': 31}
    timer = {'end_turn_timer': {'elapsed_s': 30.0, 'timeout_s': 75}}
    assert _audit(tmp_path, end_xml, [END, spell, other], 1, timer) == {}
    for wrong in ({'elapsed_s': 29.0, 'timeout_s': 75}, {'elapsed_s': 30.0, 'timeout_s': 20}):
        assert _audit(tmp_path, end_xml, [END, spell, other], 1, {'end_turn_timer': wrong}) == {'end_turn_timer_mismatch': 1}

    minion_xml = ('<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + OPTIONS3 +
                  '<Block type="7" entity="30"><TagChange entity="30" tag="263" value="2"/></Block></Game></HSReplay>')
    minion = {**spell, 'card_type': 4, 'position': 2}
    assert _audit(tmp_path, minion_xml, [END, minion, other], 2) == {}
    assert _audit(tmp_path, minion_xml, [END, {**minion, 'position': 1}, other], 2) == {'source_selection_mismatch': 1}
