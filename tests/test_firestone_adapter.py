"""Conservative Firestone XML -> schema-v2 selection inference tests."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from types import SimpleNamespace

import pytest

from src.parser.firestone_adapter import (
    _play_kind, _process_node, _selection_gate, audit_candidates, infer_action,
    require_calibration, select_option, xml_items,
)
from src.parser.hsreplay_xml_parser import parse_hsreplay_xml_events
from src.parser.state_tracker import Entity


def _xml(xml: str) -> ET.Element:
    return ET.fromstring(xml)


def _items(*fragments: str):
    return xml_items([_xml(f) for f in fragments])


def _play(entity=30, target=None, zone_position=0):
    return {'kind': 'PLAY', 'entity': entity, 'target': target, 'zone_position': zone_position}


END_AND_SPELL = ('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                 '<Option index="1" type="3" entity="30" error="-1" /></Options>')


# --- infer_action: what follows an Options packet ---

def test_infers_end_turn_from_main_end_step_after_noise_tags() -> None:
    items = _items('<TagChange entity="1" tag="1196" value="3" />', '<TagChange entity="1" tag="19" value="12" />')
    assert infer_action(items) == ({'kind': 'END_TURN'}, '')


def test_infers_play_with_board_position_from_zone_position() -> None:
    items = _items('<Block type="7" entity="30" subOption="-1">'
                   '<TagChange entity="30" tag="49" value="1" />'
                   '<TagChange entity="30" tag="263" value="2" /></Block>')
    assert infer_action(items) == (_play(zone_position=2), '')


def test_attack_and_targeted_actions_stay_unverified() -> None:
    assert infer_action(_items('<TagChange entity="1" tag="267" value="44" />'))[1] == 'targeted_action_unverified'
    assert infer_action(_items('<Block type="1" entity="30" target="44" />'))[1] == 'action_block_unverified:ATTACK'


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


def test_rejects_alternative_with_lost_target_errors():
    options = _xml('<Options id="1"><Option index="0" type="2" entity="0" error="-1" />'
                   '<Option index="1" type="3" entity="30" error="-1"><Target index="0" entity="42" /></Option></Options>')
    assert _selection_gate(options, _items('<Block type="7" entity="30" target="42" />'), None, False) == (
        None, 'target_errors_missing')


def test_opponent_turn_is_not_misattributed_to_main_player():
    tracker = SimpleNamespace(current_turn=2, active_player_id=2, players={2: object()})
    assert _selection_gate(_xml(END_AND_SPELL), _items('<Block type="7" entity="30" />'), tracker, False, 1) == (
        None, 'main_player_unverified_or_inactive')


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
    tracker = SimpleNamespace(current_turn=3, active_player_id=1,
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
            'infer:untargeted:PLAY:match': 5, 'infer:untargeted:PLAY_positioned:match': 5}
    path.write_text(json.dumps(good), encoding='utf-8')
    assert require_calibration(path)['power_none'] == 10
    path.write_text(json.dumps({**good, 'infer:untargeted:PLAY_positioned:mismatch': 1}), encoding='utf-8')
    with pytest.raises(RuntimeError):
        require_calibration(path)


def _audit(tmp_path, xml, candidates, chosen_id):
    with zipfile.ZipFile(tmp_path / 'game.xml.zip', 'w') as archive:
        archive.writestr('replay.xml', xml)
    gold = next(c for c in candidates if c['id'] == chosen_id)
    record = {'decision_id': 'firestone:game:option:0001', 'replay_file': 'game.xml.zip',
              'state': {'active_player_id': 1, 'mana': 0}, 'candidates': candidates,
              'gold_action': gold, 'chosen_candidate_id': chosen_id}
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


def test_audit_accepts_end_turn_and_positioned_play(tmp_path):
    end_xml = ('<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + OPTIONS3 +
               '<TagChange entity="1" tag="19" value="12"/></Game></HSReplay>')
    spell = {**BASE, 'id': 2, 'option_id': 1, 'type': 'PLAY', 'entity_id': 30}
    other = {**BASE, 'id': 3, 'option_id': 2, 'type': 'PLAY', 'entity_id': 31}
    assert _audit(tmp_path, end_xml, [END, spell, other], 1) == {}

    minion_xml = ('<HSReplay><Game><Player playerID="1" isMainPlayer="true"/>' + OPTIONS3 +
                  '<Block type="7" entity="30"><TagChange entity="30" tag="263" value="2"/></Block></Game></HSReplay>')
    minion = {**spell, 'card_type': 4, 'position': 2}
    assert _audit(tmp_path, minion_xml, [END, minion, other], 2) == {}
    assert _audit(tmp_path, minion_xml, [END, {**minion, 'position': 1}, other], 2) == {'source_selection_mismatch': 1}
