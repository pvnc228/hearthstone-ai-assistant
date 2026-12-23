import json

import pytest

from src.parser import OptionDecision, ReplayOptionCandidate, TurnSnapshot
from src.parser.next_action_dataset import (
    _audit_written_dataset,
    build_next_action_dataset,
    validate_option_decision,
)


def snapshot(*, mana=0):
    return TurnSnapshot(
        turn_number=3,
        active_player_id=1,
        active_player_name="HappyBread#21597",
        is_friendly_turn=True,
        friendly_mana=mana,
        friendly_max_mana=3,
        friendly_hero={"entity_id": 2, "health": 30, "armor": 0, "attack": 0, "can_attack": False},
        opponent_hero={"entity_id": 3, "health": 30, "armor": 0},
        friendly_hand=[],
        friendly_board=[],
        opponent_board=[],
        friendly_locations=[],
        opponent_locations=[],
        friendly_secrets=[],
        opponent_secrets_count=0,
        opponent_hand_count=0,
        hero_power={},
    )


def candidate(**overrides):
    values = {
        "candidate_id": 0,
        "option_id": 0,
        "option_type": "END_TURN",
        "action_type": "END_TURN",
        "entity_id": None,
        "entity_name": "End turn",
        "entity_card_id": "",
        "controller_id": 0,
        "description": "End turn",
    }
    values.update(overrides)
    return ReplayOptionCandidate(**values)


def decision(candidates, **overrides):
    values = {
        "sequence": 1,
        "options_id": 7,
        "snapshot": snapshot(),
        "candidates": candidates,
        "selected_option": 0,
        "selected_sub_option": -1,
        "selected_target": None,
        "selected_position": 0,
    }
    values.update(overrides)
    return OptionDecision(**values)


def test_validate_option_decision_accepts_exact_legal_selection():
    attack = candidate(
        candidate_id=1,
        option_id=4,
        option_type="POWER",
        action_type="ATTACK",
        entity_id=10,
        entity_name="River Crocolisk",
        entity_card_id="TEST_ATTACKER",
        controller_id=1,
        target_entity_id=3,
        target_name="Enemy hero",
        target_card_id="HERO_08",
        description="River Crocolisk -> Enemy hero",
    )
    result = validate_option_decision(
        decision(
            [candidate(), attack],
            selected_option=4,
            selected_target=3,
        )
    )

    assert result.accepted is True
    assert result.chosen_candidate_id == 1
    assert result.match_count == 1


def test_validate_option_decision_quarantines_unresolved_legal_alternative():
    unresolved = candidate(
        candidate_id=1,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Unknown Entity 20",
        entity_card_id="",
        controller_id=1,
    )

    result = validate_option_decision(decision([candidate(), unresolved]))

    assert result.accepted is False
    assert result.reason == "unresolved_legal_candidate"


def test_validate_option_decision_accepts_resolved_sub_option_without_target_cross_product():
    discover = candidate(
        candidate_id=1,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Discover card",
        entity_card_id="TEST_DISCOVER",
        controller_id=1,
        sub_option_id=0,
        sub_entity_id=21,
        sub_entity_name="Choice",
        sub_entity_card_id="TEST_CHOICE",
    )

    result = validate_option_decision(
        decision([candidate(), discover], selected_option=2, selected_sub_option=0)
    )

    assert result.accepted is True
    assert result.chosen_candidate_id == 1


def test_validate_option_decision_quarantines_sub_option_target_cross_product():
    discover = candidate(
        candidate_id=1,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Choose card",
        entity_card_id="TEST_CHOOSE",
        controller_id=1,
        target_entity_id=3,
        target_name="Enemy hero",
        target_card_id="HERO_08",
        sub_option_id=0,
        sub_entity_id=21,
        sub_entity_name="Choice",
        sub_entity_card_id="TEST_CHOICE",
    )

    result = validate_option_decision(
        decision(
            [candidate(), discover],
            selected_option=2,
            selected_sub_option=0,
            selected_target=3,
        )
    )

    assert result.accepted is False
    assert result.reason == "suboption_target_cross_product_unproven"


def test_validate_option_decision_matches_board_position():
    play = candidate(
        candidate_id=1,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="River Crocolisk",
        entity_card_id="CS2_120",
        entity_card_type=4,
        controller_id=1,
        position=1,
    )

    accepted = validate_option_decision(
        decision([candidate(), play], selected_option=2, selected_position=1)
    )
    rejected = validate_option_decision(
        decision([candidate(), play], selected_option=2, selected_position=2)
    )

    assert accepted.accepted is True
    assert accepted.chosen_candidate_id == 1
    assert rejected.reason == "selected_position_outside_derived_range"


def test_validate_option_decision_quarantines_unreliable_mana_on_any_candidate():
    chosen = candidate(candidate_id=1)
    discounted_alternative = candidate(
        candidate_id=2,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Discounted card",
        entity_card_id="TEST_DISCOUNTED",
        controller_id=1,
        mana_cost=8,
    )

    result = validate_option_decision(decision([chosen, discounted_alternative], snapshot=snapshot(mana=3)))

    assert result.accepted is False
    assert result.reason == "candidate_mana_cost_mismatch"


@pytest.mark.parametrize("resource, amount, accepted", [
    (1, 5, False), (1, 6, True), (2, 4, False), (2, 5, True),
    (3, 4, False), (3, 5, True), (99, 99, False),
])
def test_alternate_cost_requires_the_correct_resource(resource, amount, accepted):
    # CARD_ALTERNATE_COST: the card is paid with Health, Armor or Corpses instead of mana.
    corpse_card = candidate(
        candidate_id=2,
        option_id=2,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Corpse card",
        entity_card_id="TEST_CORPSES",
        controller_id=1,
        mana_cost=5,
        alternate_cost=resource,
    )

    state = snapshot(mana=10)
    state.friendly_hero.update(health=amount, armor=amount)
    state.friendly_corpses = amount
    result = validate_option_decision(decision([candidate(candidate_id=1), corpse_card], snapshot=state))
    assert result.accepted is accepted


def test_validate_option_decision_quarantines_unproven_tradeable_option():
    tradeable = candidate(
        candidate_id=1,
        option_id=1,
        option_type="POWER",
        action_type="PLAY",
        entity_id=20,
        entity_name="Tradeable minion",
        entity_card_id="TEST_TRADEABLE",
        controller_id=1,
        is_tradeable=True,
        position=1,
    )

    result = validate_option_decision(decision([candidate(), tradeable]))

    assert result.accepted is False
    assert result.reason == "tradeable_option_semantics_unproven"


def test_serialized_audit_checks_mana_on_every_candidate(tmp_path):
    output = tmp_path / "accepted.jsonl"
    output.write_text(
        json.dumps(
            {
                "decision_id": "game:option:0001",
                "chosen_candidate_id": 1,
                "state": {"active_player_id": 1, "mana": 3},
                "gold_action": {
                    "option_id": 0,
                    "sub_option_id": -1,
                    "target_id": None,
                    "position": 0,
                    "type": "END_TURN",
                },
                "candidates": [
                    {
                        "id": 1,
                        "option_id": 0,
                        "sub_option_id": -1,
                        "target_id": None,
                        "position": 0,
                        "type": "END_TURN",
                        "mana_cost": 0,
                        "legality": "power_log_end_turn",
                    },
                    {
                        "id": 2,
                        "option_id": 2,
                        "sub_option_id": -1,
                        "target_id": None,
                        "position": 0,
                        "type": "PLAY",
                        "mana_cost": 8,
                        "legality": "power_log_error_none",
                    },
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert _audit_written_dataset(output) == {"candidate_mana_violation": 1}


def test_build_refuses_a_shared_output_lock_even_with_another_report(tmp_path):
    output = tmp_path / "accepted.jsonl"
    quarantine = tmp_path / "quarantine.jsonl"
    report = tmp_path / "report.json"
    lock = output.with_suffix(output.suffix + ".lock")
    lock.write_text("123", encoding="ascii")

    with pytest.raises(RuntimeError, match="Another build is active"):
        build_next_action_dataset(
            output_path=output,
            quarantine_path=quarantine,
            report_path=report,
            max_replays=0,
        )


def test_build_rejects_an_artifact_path_that_collides_with_a_lock(tmp_path):
    output = tmp_path / "accepted.jsonl"

    with pytest.raises(ValueError, match="collides"):
        build_next_action_dataset(
            output_path=output,
            quarantine_path=output.with_suffix(output.suffix + ".lock"),
            report_path=tmp_path / "report.json",
            max_replays=0,
        )


def test_losses_cannot_overwrite_default_wins():
    with pytest.raises(ValueError, match="separate"):
        build_next_action_dataset(ranked_result="Loss")


def hdt_decision(tags, options, selection, mana=3):
    from src.parser import GameStateTracker, PowerEvent, parse_power_log_lines
    from types import SimpleNamespace

    tracker = GameStateTracker(card_db=SimpleNamespace(get_by_id=lambda _: None))
    for player in (1, 2):
        tracker.process_event(
            PowerEvent("PLAYER_ENTITY", {"entity_id": player + 1, "player_id": player})
        )
    tracker.current_turn = 1
    tracker.players[1].resources = mana
    ent = tracker.get_or_create_entity(8)
    ent.card_id, ent.name = "TEST", "Test"
    ent.tags.update({"ZONE": "HAND", "CONTROLLER": 1, "CARDTYPE": 4, "COST": 4, **tags})
    lines = [
        "GameState.DebugPrintOptions() - " + line
        for line in [
            "id=23",
            "  option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            *options,
        ]
    ]
    lines.append("GameState.SendOption() - " + selection)
    for event in parse_power_log_lines(lines):
        tracker.process_event(event)
    return tracker.option_decisions[0]


def test_suboptions_keep_their_own_targets_and_errors():
    d = hdt_decision(
        {"ZONE": "PLAY"},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
            "    subOption 0 entity=[entityName=A id=20 cardId=A] error=NONE errorParam=",
            "    subOption 1 entity=[entityName=B id=21 cardId=B] error=NONE errorParam=",
            "      target 0 entity=[entityName=X id=31 cardId=X] error=NONE errorParam=",
            "      target 1 entity=[entityName=Y id=32 cardId=Y] error=REQ_MINION_TARGET errorParam=",
            "    subOption 2 entity=[entityName=C id=22 cardId=C] error=REQ_TARGET_TO_PLAY errorParam=",
            "      target 0 entity=[entityName=Z id=33 cardId=Z] error=NONE errorParam=",
        ],
        "selectedOption=1 selectedSubOption=0 selectedTarget=0 selectedPosition=0",
    )
    assert [(c.sub_option_id, c.target_entity_id) for c in d.candidates[1:]] == [
        (0, None),
        (1, 31),
    ]
    assert validate_option_decision(d).accepted
    d.selected_target = 31
    assert not validate_option_decision(d).accepted


@pytest.mark.parametrize(
    "tag,kind,cost",
    [("TRADEABLE", "TRADE", 1), ("FORGE", "FORGE", 2), ("PREPARE", "PREPARE", 1)],
)
def test_deck_action_does_not_inherit_minion_cost_or_position(tag, kind, cost):
    d = hdt_decision(
        {tag: 1, "DECK_ACTION_COST": cost},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
            "  option 2 type=POWER mainEntity=8 error=REQ_ENOUGH_MANA errorParam=",
        ],
        "selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=0",
    )
    assert [(c.action_type, c.mana_cost, c.position) for c in d.candidates[1:]] == [
        (kind, cost, 0)
    ]
    assert validate_option_decision(d).accepted
    d.snapshot.friendly_mana = 0
    assert not validate_option_decision(d).accepted


def test_tradeable_play_and_exchange_are_distinct():
    d = hdt_decision(
        {"TRADEABLE": 1, "DECK_ACTION_COST": 1},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
            "  option 2 type=POWER mainEntity=8 error=NONE errorParam=",
            "    target 0 entity=8 error=NONE errorParam=",
        ],
        "selectedOption=2 selectedSubOption=-1 selectedTarget=8 selectedPosition=0",
        mana=4,
    )
    assert [(c.action_type, c.mana_cost, c.position) for c in d.candidates[1:]] == [
        ("PLAY", 4, 1),
        ("TRADE", 1, 0),
    ]
    assert validate_option_decision(d).accepted


def test_rejected_play_with_available_trade():
    d = hdt_decision(
        {"TRADEABLE": 1, "DECK_ACTION_COST": 1, "CARDTYPE": 5, "COST": 0},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
            "  option 2 type=POWER mainEntity=8 error=REQ_LITERALLY_UNPLAYABLE errorParam=",
        ],
        "selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=0",
    )
    assert validate_option_decision(d).accepted
    assert (d.candidates[1].action_type, d.candidates[1].mana_cost) == ("TRADE", 1)


def test_card_identity_conflict_is_quarantined():
    d = hdt_decision(
        {"COST": 1},
        [
            "  option 1 type=POWER mainEntity=[entityName=Other id=8 zone=HAND cardId=OTHER player=1] error=NONE errorParam=",
        ],
        "selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=1",
    )
    assert validate_option_decision(d).reason == "hand_option_card_mismatch"


def test_reconnect_does_not_drop_or_reuse_an_old_packet():
    from src.parser import GameStateTracker, PowerEvent

    tracker = GameStateTracker(card_db=object())
    tracker.process_event(PowerEvent("OPTIONS_START", {"options_id": 46}))
    tracker.process_event(PowerEvent("CREATE_GAME"))
    tracker.current_turn = 14
    tracker.process_event(PowerEvent("SEND_OPTION", {"selected_option": 1}))
    (d,) = tracker.option_decisions
    assert not d.candidates and d.options_id == 0
    assert validate_option_decision(d).reason == "missing_option_packet"


def test_flat_targets_under_suboptions_fail_closed():
    d = hdt_decision(
        {"ZONE": "PLAY"},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
            "    subOption 0 entity=[entityName=A id=20 cardId=A] error=NONE errorParam=",
            "    target 0 entity=[entityName=X id=31 cardId=X] error=NONE errorParam=",
        ],
        "selectedOption=1 selectedSubOption=0 selectedTarget=31 selectedPosition=0",
    )
    assert validate_option_decision(d).reason == "suboption_target_scope_unknown"


def test_stale_tag_reference_does_not_undo_forge_discount():
    from types import SimpleNamespace
    from src.parser import GameStateTracker, PowerEvent

    t = GameStateTracker(card_db=SimpleNamespace(get_by_id=lambda _: None))
    ent = t.get_or_create_entity(120)
    ent.card_id = "TTN_430"
    ent.tags.update(COST=1, FORGE=1, DECK_ACTION_COST=2, CARD_ALTERNATE_COST=1)
    old = {"id": 120, "cardId": "TTN_430"}
    t.process_event(PowerEvent("CHANGE_ENTITY", {"entity": old, "card_id": "TTN_430t"}))
    t.process_event(PowerEvent("TAG", {"entity_id": 120, "tag": "COST", "value": "2"}))
    t.process_event(
        PowerEvent("TAG_CHANGE", {"entity": old, "tag": "COST", "value": "1"})
    )
    t.process_event(
        PowerEvent(
            "TAG_CHANGE",
            {
                "entity": {"id": 120, "cardId": "TTN_430t"},
                "tag": "ZONE_POSITION",
                "value": "3",
            },
        )
    )
    assert ent.card_id == "TTN_430t" and ent.cost == 1
    assert not any(
        ent.get_tag(k) for k in ("FORGE", "DECK_ACTION_COST", "CARD_ALTERNATE_COST")
    )


def test_later_block_can_only_veto_not_rewrite_the_selection():
    from src.parser.replay_reader import _check_selected_block

    d = hdt_decision(
        {"COST": 1},
        [
            "  option 1 type=POWER mainEntity=8 error=NONE errorParam=",
        ],
        "selectedOption=1 selectedSubOption=-1 selectedTarget=0 selectedPosition=1",
    )
    assert validate_option_decision(d).accepted
    _check_selected_block(
        d, {"block_type": "PLAY", "entity": {"id": 8, "cardId": "OTHER"}}
    )
    assert validate_option_decision(d).reason == "selected_block_mismatch"
    assert (
        d.candidates[1].entity_card_id
        == d.snapshot.friendly_hand[0]["card_id"]
        == "TEST"
    )


def test_serialized_alternate_cost_is_checked_even_when_mana_is_sufficient(tmp_path):
    from src.parser.next_action_dataset import _candidate_dict, _gold_dict, _state_dict

    state = snapshot(mana=10)
    state.friendly_hero["health"] = 4
    play = candidate(
        candidate_id=1,
        option_id=1,
        action_type="PLAY",
        option_type="POWER",
        entity_id=8,
        entity_card_id="TEST",
        entity_name="Test",
        controller_id=1,
        alternate_cost=1,
        mana_cost=4,
    )
    state.friendly_hand = [{"entity_id": 8, "card_id": "TEST"}]
    d = decision([candidate(), play], snapshot=state)
    row = dict(
        decision_id="sample",
        state=_state_dict(d),
        chosen_candidate_id=0,
        candidates=[_candidate_dict(c) for c in d.candidates],
        gold_action=_gold_dict(d, d.candidates[0]),
    )
    path = tmp_path / "test.jsonl"
    path.write_text(json.dumps(row), encoding="utf-8")
    assert _audit_written_dataset(path) == {"insufficient_alternate_resource": 1}


def test_main_action_preserves_start_of_turn_spending():
    from src.parser import GameStateTracker, PowerEvent

    t = GameStateTracker(card_db=object())
    t.process_event(PowerEvent("PLAYER_ENTITY", {"entity_id": 2, "player_id": 1}))
    for entity, tag, value in [
        (1, "TURN", "11"),
        (2, "RESOURCES", "6"),
        (2, "RESOURCES_USED", "0"),
        (2, "RESOURCES_USED", "2"),
        (1, "STEP", "MAIN_ACTION"),
    ]:
        t.process_event(
            PowerEvent(
                "TAG_CHANGE", {"entity": {"id": entity}, "tag": tag, "value": value}
            )
        )
    assert t.turn_snapshots[-1].friendly_mana == 4
    assert t.take_turn_snapshot().friendly_mana == 4


def test_bloodbloom_applies_only_to_spells_while_the_player_tag_is_set():
    from types import SimpleNamespace
    from src.parser import GameStateTracker, PowerEvent

    tracker = GameStateTracker(card_db=SimpleNamespace(get_by_id=lambda _: None))
    tracker.process_event(PowerEvent("PLAYER_ENTITY", {"entity_id": 2, "player_id": 1}))
    tracker.current_turn = 1
    tracker.players[1].resources = 1
    tracker.players[1].hero_entity_id = 80
    tracker.get_or_create_entity(80).tags.update(HEALTH=30, DAMAGE=9, CARDTYPE=3)
    for eid, kind in [(8, 5), (9, 4)]:
        ent = tracker.get_or_create_entity(eid)
        ent.name = ent.card_id = f"CARD_{eid}"
        ent.tags.update(
            ZONE="HAND", CONTROLLER=1, CARDTYPE=kind, COST=8 if kind == 5 else 1
        )
    for value in ("1", "0"):
        tracker.process_event(
            PowerEvent(
                "TAG_CHANGE",
                {
                    "entity": {"id": 2},
                    "tag": "SPELLS_COST_HEALTH",
                    "value": value,
                },
            )
        )
        tracker.process_event(PowerEvent("OPTIONS_START", {"options_id": 4}))
        for eid in (8, 9):
            tracker.process_event(
                PowerEvent(
                    "OPTION",
                    {
                        "option_id": eid,
                        "option_type": "POWER",
                        "main_entity": {"id": eid},
                        "error": "NONE",
                        "hdt": True,
                    },
                )
            )
        tracker.process_event(PowerEvent("SEND_OPTION", {"selected_option": 8}))
    first, second = tracker.option_decisions
    assert [c.alternate_cost for c in first.candidates] == [1, 0]
    assert validate_option_decision(first).accepted
    assert [c.alternate_cost for c in second.candidates] == [0, 0]
    assert validate_option_decision(second).reason == "candidate_mana_cost_mismatch"
