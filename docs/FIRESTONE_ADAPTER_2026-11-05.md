# Firestone adapter: experimental data audit, 2026-11-05

The adapter writes a **review corpus**, not an approved training set. It leaves the existing HDT dataset and frozen splits untouched. Run the HDT calibration first, then the adapter:

```
python -m src.parser.firestone_calibrate --output data/processed/firestone_v2/calibration_hdt.json
python -m src.parser.firestone_adapter
```

Results and checksums are in `data/processed/firestone_v2/report.json`. The source manifest and every replay checksum are verified first. A separate quarantine records rejected option packets with reason codes. Source: 1,758 sanitized Firestone replays of top-100 hsguru players, builds 253216–255790, 2026-10-10 … 2026-11-04.

## Source limits

The Firestone converter's [PlayReq enum](https://github.com/Zero-to-Heroes/hs-game-converter-csharp-port/blob/master/HearthstoneReplays/Enums.cs) assigns both `NONE` and `INVALID` the value `-1`. Its [options handler](https://github.com/Zero-to-Heroes/hs-game-converter-csharp-port/blob/master/HearthstoneReplays/Parser/Handlers/OptionsHandler.cs) does not save target errors; `SubOption` elements carry no error at all. Other PlayReq codes (mana, your turn, etc.) are preserved. Blocks carry no board position. Nothing in the XML records the selection itself (no `SendOption`).

## HDT calibration

`firestone_calibrate` reads local HDT Power.log replays (1,615 games, 2026-04-21 … 2026-11-05) in one pass and writes `calibration_hdt.json`.

**Error semantics** (where `INVALID` actually occurs):

| Field | NONE | INVALID | other PlayReq |
|---|---|---|---|
| POWER option | 194,423 | 0 | 408,716 |
| END_TURN option | 0 | 44,110 | 0 |
| target | 159,537 | 0 | 305,704 |
| sub-option | 3,243 | 0 | 1,635 |

**Selection inference.** The HDT event stream after each `SendOption` is normalized into the same items the adapter builds from XML (`xml_items`), then run through the adapter's own `infer_action` and `select_option`, and compared with `SendOption` (option, target, sub-option, position):

| Inferred action | packets without targets | packets with targets |
|---|---|---|
| END_TURN (`STEP = MAIN_END` after the packet) | 8,117 match / 0 mismatch | 827 / 3 |
| PLAY without position (spell, weapon, hero power, location activation) | 5,195 / 0 | 7,069 / 0 |
| PLAY with position (minion or location from hand, position from `ZONE_POSITION`) | 2,525 / 0 | 4,043 / 0 |

Hero powers are PLAY blocks (type 7), not POWER blocks. Tag 1196 appears between a choice and its action in both formats and is skipped. Not inferred: attacks (`CARD_TARGET` or ATTACK block, 11,148 packets), sub-options (687), trades/forges (DECK_ACTION, 347), positioned plays without a `ZONE_POSITION` change (284).

The build refuses to run unless the calibration shows zero POWER `INVALID` and, for each admitted inference rule, at least one untargeted match and zero untargeted mismatches (`require_calibration`). The summary is copied into `report.json`.

## Admission rule

- **Candidates:** every POWER option with `-1` (`legality: firestone_minus1_hdt_calibrated`) plus END_TURN. Every candidate must be END_TURN, PLAY, HERO_POWER or LOCATION, and the candidate option set must equal the XML `-1` set. Packets where END_TURN is the only option are quarantined (`no_alternative`).
- **Gold action:** inferred from what follows the packet, as calibrated above. Packets with any `Target` or `SubOption` stay quarantined.
- **State:** the gold action needs an identified main player, tracked hand costs, heroes and hero powers. `ChangeEntity` is replayed as a transform (`CHANGE_ENTITY`, as in Power.log). A decision is rejected (`hidden_board_entity`) when a non-enchantment entity on the board, or a friendly secret, has no known card at that moment. Bare board entities (no card, only `ZONE`, `CONTROLLER`, `ENTITY_ID`) are skipped since stage 3c. Only `ResetGame` discards the rest of a game.

This does not establish optimality of the observed action.

## Recorded checks (2026-11-05)

| | initial | stage 1 | stage 2 |
|---|---|---|---|
| accepted decisions | 132 | 824 | 3,258 |
| games with decisions | 127 | 500 | 976 |
| gold END_TURN / PLAY / PLAY positioned / HERO_POWER / LOCATION | 0 / 132 / 0 / 0 / 0 | 0 / 824 / 0 / 0 / 0 | 660 / 1,002 / 1,141 / 359 / 96 |
| candidates per decision, median (max) | 2 (2) | — (27) | 4 (46) |
| candidate audit errors | 0 | 0 | 0 |
| replay failures | 0 | 0 | 0 |

Main remaining quarantine reasons after stage 2 (of 57,813 packets): `target_errors_missing` 22,915, `targeted_action_unverified` 11,718, `hidden_board_entity` 7,033, `hand_visibility_or_cost_unverified` 4,043, `no_alternative` 3,616, `suboption_unverified` 3,462, `action_block_unverified:ATTACK` 1,891.

Project pytest: 110 passed, 1 failed. The failure is `tests/test_live_watcher.py::test_hearthstone_log_watcher_discovery`, which passes on its own; it sorts two directories created in the same instant by `st_mtime`. `src/live` was not changed.

## Not verified

- Reconstructed states after `ChangeEntity` and hidden entities are covered by unit tests only. A paired check needs the same game in both formats, e.g. by running the Firestone C# converter on HDT Power.logs.
- Calibration comes from one account and client; Firestone games are other players' games on overlapping builds and dates.

Before using any of these records for training: paired state validation, game overlap check against the frozen evaluation and holdout sets, game-level and temporal splits with prompt deduplication, and an explicit Firestone provenance contract in the trainer and audit.

## Stage 3 (2026-11-07): turn timer and attacks

Plan: `plans/2026-11-05-firestone-stage3-targets.md`. HDT calibration now reads 1,630 games (new local replays since 2026-11-05).

**END_TURN and the turn timer.** The 3 targeted END_TURN mismatches were turns ended by the server timer: the player sent a card option about 0.7 s before `STEP = MAIN_END`, after 81–82 s of turn. The same happens without any `SendOption`; calibration never scored those packets, while the adapter labelled them END_TURN. Power.log has no timeout marker. The player's `TIMEOUT` tag (7) gives the turn length (45 s on turn 1, 55 s on turn 2, then 75 s; 20 s also occurs). Elapsed time is `STEP = MAIN_ACTION` → `STEP = MAIN_END`, from the Power.log prefix in HDT and from `ts` in Firestone (both take GameState lines: Firestone `ts` are monotonic and `Options` never precede adjacent tags).

| how the turn ended (HDT) | before TIMEOUT | after | TIMEOUT unknown |
|---|---|---|---|
| END_TURN option sent | 8,950 | 67 | 50 |
| another option was the last send | 0 | 4 | 0 |
| packet never answered | 0 | 30 | 1 |

Timer-ended turns ran 2.29–17.4 s past `TIMEOUT`. END_TURN is admitted only when the turn ended before `TIMEOUT` (`end_turn_timer_unverified` otherwise); the record keeps `provenance.end_turn_timer`, and the audit recomputes elapsed time and `TIMEOUT` from source XML.

**Attacks.** An attack in both formats is `CARD_TARGET` on the attacker (absent when the value did not change) and then its ATTACK block. Firestone keeps the attacker's option error and drops target errors, so `attack_target_legal` recomputes them: enemy side only; target in play and a hero or minion; not stealthed, immune, dormant, untouchable or `CANT_BE_ATTACKED`; Taunt from enemy minions that are not stealthed, dormant, immune or untouchable; no hero target for a Rush minion with `NUM_TURNS_IN_PLAY = 0` and no Charge, or with `CANNOT_ATTACK_HEROES`. Tag ids come from HDT `HearthDb.dll` 1.59.8 and were added to `GAME_TAG_MAP`.

Calibration replays every HDT game through `GameStateTracker` and checks every legal attack option (minion or hero in play, no sub-options) against Power.log target errors. The first rule had 66 disagreeing options (78 targets, all `NONE` judged illegal):
- a starship on its launchpad has Taunt and `UNTOUCHABLE = 1`, and its Taunt does not apply; untouchable minions no longer count as taunting;
- three attackers (CATA_490, CATA_897, AV_308) could attack enemy locations; the enabling state was not identified, so an enemy location among the targets makes the option undecidable and the packet is quarantined (`attack_target_undecidable`).

| attack calibration (HDT, 1,630 games) | count |
|---|---|
| options agreeing on every target | 41,677 |
| options disagreeing | 0 |
| options undecidable (enemy location listed) | 3,155 |
| targets agreeing: NONE / ENEMY_TARGET / TARGET_TAUNTER / MINION_TARGET / HERO_OR_MINION / NOT_IMMUNE / NONSTEALTH | 85,333 / 203,199 / 16,382 / 5,968 / 5,000 / 697 / 482 |
| ATTACK inference vs SendOption, match / mismatch | 10,755 / 0 |

The build refuses to run unless both rules hold (`require_calibration`). In the adapter, every targeted option must belong to an attacker; candidates are the (attacker, legal target) pairs; an attacker with no legal target gives no candidate; a chosen attack the rule calls illegal is quarantined. The audit checks that each candidate target is listed by its source option and only attacks carry targets.

| | stage 2 | stage 3 |
|---|---|---|
| accepted decisions | 3,258 | 8,010 |
| games with decisions | 976 | 1,128 |
| gold ATTACK / PLAY positioned / PLAY / END_TURN / HERO_POWER / LOCATION | 0 / 1,141 / 1,002 / 660 / 359 / 96 | 2,968 / 1,926 / 1,554 / 855 / 539 / 168 |
| decisions with attack candidates | 0 | 4,777 |
| candidates per decision, median (max) | 4 (46) | 5 (71) |
| candidate audit errors / replay failures | 0 / 0 | 0 / 0 |

Main quarantine reasons (of 53,061 packets): `hidden_board_entity` 24,539 (packets with attacks now reach this check), `target_errors_missing` 9,719 (targeted spells, battlecries, hero powers, locations), `hand_visibility_or_cost_unverified` 5,645, `suboption_unverified` 4,135, `no_alternative` 3,560, `attack_target_undecidable` 723, `end_turn_timer_unverified` 424.

Project pytest: 129 passed.

Not verified: the rule is calibrated on one account's games; Firestone games are other players' games on overlapping builds. States reconstructed from Firestone XML still lack a paired check against Power.log.

## Stage 3b (2026-11-07): targeted plays from HDT-mined card requirements

No local source has per-card target requirements: `CardDefs.base.xml` and HearthstoneJSON build 255130 carry no `PlayRequirement`; the last CardDefs with them (36393, in SabberStone) covers 17% of HDT targeted plays. Power.log names the failed requirement and its parameter for every target, so requirements are mined from HDT.

**Mining** (`firestone_calibrate.mine_requirements`, table `data/processed/firestone_v2/target_requirements_hdt.json`):
- observation: a legal (`NONE`) option of a known card that is not a board attacker and has no sub-options; per target, its error, `errorParam` and state from `GameStateTracker` (side, zone, card type, tags, damage, attack, spell school, taunt);
- games are split by the `HHMM-DDMMYY` stamp in the replay name: the latest 30% (489 of 1,630) are a holdout;
- a card's requirements are the (code, param) failures seen in the earlier games, plus generic ones for every card (`ENEMY_TARGET_NOT_IMMUNE`, `NONSTEALTH_ENEMY_TARGET`, `TARGET_NOT_UNTOUCHABLE`), `CAN_BE_TARGETED_BY_SPELLS` for spells and `CAN_BE_TARGETED_BY_HERO_POWERS` for hero powers;
- every option is re-judged with `play_target_legal`; a card is admitted only with supported codes, zero disagreement on earlier games and on the holdout, at least one agreeing holdout option and at least 3 games with agreeing options.

Two predicate fixes came from the first run (157 disagreeing options on earlier games, 3 cards):
- HDT lists own cards in hand as legal (`NONE`) targets of board-targeting cards (WW_331t, TTN_753, EX1_002); no rule was found. An off-board target is now judged only for cards that pick from hand (mined `REQ_TARGET_NOT_IN_PLAY`), otherwise it is undecidable;
- `ELUSIVE` alone does not block: 10 own `ELUSIVE` targets were legal for spells, and all 124 own refusals with `REQ_CAN_BE_TARGETED_BY_SPELLS` had `CANT_BE_TARGETED_BY_SPELLS`. Only the `CANT_BE_TARGETED_BY_*` tags are checked. Tag ids 217 `DEATHRATTLE`, 332 `CANT_BE_TARGETED_BY_HERO_POWERS`, 1635 `SPELL_SCHOOL` were added from `HearthDb.dll`.

| HDT mining (1,630 games, `calibration_hdt.json`) | count |
|---|---|
| cards with targeted plays | 257 |
| admitted | 38 |
| rejected: fewer than 3 agreeing games or no holdout option | 175 (115 with < 3 games, 60 absent from the holdout) |
| rejected: seen only in holdout games | 37 |
| rejected: holdout disagreement | 4 (CORE_RLK_567, WW_0700p3, WW_0700p1, EX1_144) |
| rejected: unsupported code (`REQ_TARGET_WITH_RACE`) | 3 |
| options of admitted cards: earlier games agree / undecidable; holdout agree | 6,495 / 137; 2,495 |
| targeted PLAY inference vs SendOption, match / mismatch (plain; positioned) | 1,427 / 0; 575 / 0 |

In the adapter, every targeted option of a non-attacker needs an admitted card entry for its source card type (`target_requirements_unverified` otherwise); an undecidable target gives `play_target_undecidable`, no legal target `targeted_play_without_legal_target`, a chosen illegal target `selection_illegal_by_rule`. `_build` refuses to run unless the table's sha256 matches the one the calibration recorded and every admitted entry passes the gate again (`require_target_requirements`). The audit accepts targets on any non-END_TURN candidate when the source option lists them; an ATTACK needs a target.

| | stage 3 | stage 3b |
|---|---|---|
| accepted decisions | 8,010 | 8,471 |
| games with decisions | 1,128 | 1,146 |
| gold targeted PLAY / PLAY positioned / HERO_POWER | 0 / 0 / 0 | 36 / 55 / 3 |
| decisions with targeted-play candidates | 0 | 461 |
| targeted-play candidates (`firestone_minus1_card_requirements_hdt_mined`) | 0 | 3,957 (3,120 positioned) |
| candidates per decision, median (max) | 5 (71) | 5 (136) |
| candidate audit errors / replay failures | 0 / 0 | 0 / 0 |

On the 573 admitted targeted options, Firestone listed 3,837 targets; 1,719 are legal by the mined requirements, 532 options lost at least one target, no candidate target is missing from its source list (scratch check over `candidate_schema_v2.jsonl` and source XML).

Main quarantine reasons (of 52,600 packets): `hidden_board_entity` 24,539, `target_requirements_unverified` 8,678, `hand_visibility_or_cost_unverified` 6,034, `suboption_unverified` 4,135, `no_alternative` 3,560, `attack_target_undecidable` 772, `end_turn_timer_unverified` 424, `targeted_action_unverified` 106; `play_target_undecidable`, `targeted_play_without_legal_target` and `selection_illegal_by_rule` are 0.

Project pytest: 140 passed.

Not verified:
- a requirement that never failed in the mined games is missing from the table (for example, a damaged-target spell played only on damaged minions); the holdout caught 4 such cards, the rest is not measured;
- one EX1_144 holdout target is a minion on the board that `GameStateTracker` shows with `CARDTYPE = 5`; the cause is not found;
- `REQ_TARGET_MUST_HAVE_TAG` matches tags by number only, so it works only for tags without a name in `GAME_TAG_MAP`;
- mined on one account's games; Firestone games are other players' games, and their reconstructed states still lack a paired check against Power.log.

## Stage 3c (2026-11-07): hidden board entities

Diagnosis of the 24,539 `hidden_board_entity` packets (scratch scripts, no code change) found two causes.

**Zone numbers 5 and 7 were swapped** in `hsreplay_xml_parser.ZONE_MAP`: 5 was read as `SECRET` and 7 as `REMOVEDFROMGAME`. `HearthDb.Enums.Zone` in HDT 1.59.8 has `REMOVEDFROMGAME = 5`, `SECRET = 7`. Every "friendly secret without a card" was an entity removed from the game (often an enchantment shown, then hidden). Real secrets, quests and auras were read as removed. The map is fixed. All 77 distinct `friendly_secrets` names in the rebuilt corpus have an exact SPELL match in the card database.

**Bare board entities.** Every remaining rejection came from an entity in `PLAY` with no card and exactly the tags `ZONE`, `CONTROLLER`, `ENTITY_ID` (175,528 entity-packet observations in Firestone, no other tag set). The server creates enchantments on cards the viewer cannot see this way (`FullEntity` in `SETASIDE`, then `ZONE = PLAY`); `ShowEntity` names them when the host card is revealed. HDT Power.log does the same, so this is how the game logs and not a Firestone loss.

| bare board entities at options packets | HDT, 1,630 games (calibration) | Firestone, rejected packets (scratch) |
|---|---|---|
| observations | 95,489 | 175,528 |
| later revealed as ENCHANTMENT | 32,577 | 62,686 |
| later revealed as anything else | 0 | 0 |
| never revealed | 62,912 | 112,842 |
| option source or target | 0 | 0 |

`is_bare_board_entity` skips such entities in the hidden-entity check. An entity with any other tag, or one that kept `CARDTYPE` after `HideEntity`, still rejects the decision. `firestone_calibrate` counts `hidden_board:*`, and `require_calibration` refuses to build unless some are revealed as enchantments and none as anything else or as an option reference. The rerun calibration left every other count and the requirement table unchanged (same bytes).

| | stage 3b | stage 3c |
|---|---|---|
| accepted decisions | 8,471 | 16,036 |
| games with decisions | 1,146 | 1,385 |
| `hidden_board_entity` | 24,539 | 0 |
| quarantined packets | 52,600 | 45,035 |
| candidate audit errors / replay failures | 0 / 0 | 0 / 0 |

Main quarantine reasons (of 45,035 packets): `target_requirements_unverified` 17,726, `hand_visibility_or_cost_unverified` 8,628, `no_alternative` 5,713, `suboption_unverified` 4,135, `hero_power_unverified` 2,156, `attack_target_undecidable` 1,775, `card_or_dynamic_cost_unverified` 1,508.

The zone fix also changes the state of decisions accepted before: on the first 150 games, records with opponent secrets went from 735 (old map) to 315, with friendly secrets from 747 to 330. Stage 3b records had removed-from-game entities counted as secrets.

Project pytest: 144 passed.

Not verified:
- a never-revealed bare entity is assumed to be an enchantment; no observation contradicts it, but 62,912 HDT and 112,842 Firestone observations were never named;
- `hsreplay_dataset_builder` uses the same parser; `train_hsreplay_actions.jsonl` and `train_master_actions.jsonl` (2026-08-28) were built with the swapped zones and were not rebuilt.

## Stage 3d (2026-11-07): leave-one-game-out instead of the time holdout

Diagnosis of the 17,726 `target_requirements_unverified` packets (scratch wrapper around `_selection_gate`; every targeted non-attacker option classified by its table entry):

| blocking classes in a packet | packets |
|---|---|
| only cards absent from the HDT table | 8,243 |
| only too-little-evidence cards | 3,779 |
| absent + too little evidence | 3,007 |
| only cards seen only in holdout games | 1,555 |
| only disagreement cards | 336 |
| other mixes | 806 |

In 13,677 packets the blocking option is not the chosen one. 262 of the 376 blocking cards never appear as a targeted-play source in HDT (mostly new sets and hero-power skins); mining cannot reach them. 60 table cards with zero disagreement and ≥ 3 games were rejected only because none of their games fell in the latest 30%.

**Change.** `mine_requirements` drops the time holdout. Requirements are the (code, param) failures over all of a card's games. Each option is judged twice: in-sample, and leave-one-game-out (LOGO): with the requirements mined from the card's other games. Admitted: supported codes, zero disagreement in both checks, at least 3 games whose options agree in both. A requirement whose failures all come from one game makes that game disagree under LOGO, so every admitted requirement is seen failing in at least 2 games. A card whose requirements changed between patches disagrees too. `require_target_requirements` checks `disagree`, `logo_disagree`, `unsupported`, `games`.

| HDT mining (1,643 games, `calibration_hdt.json`) | time holdout (1,630 games) | LOGO |
|---|---|---|
| cards with targeted plays | 257 | 257 |
| admitted | 38 | 91 |
| rejected: disagreement | 4 | 104 (101 LOGO only) |
| rejected: too little evidence / holdout only | 175 / 37 | 56 / – |
| rejected: unsupported code | 3 | 6 |
| options of admitted cards: agree / undecidable | 6,495 / 137 (+2,495 holdout agree) | 14,247 / 157 (both checks) |

13 HDT games were added between the two runs, so other calibration counts moved too (`games_read` 1,630 → 1,643); every gate still passes (zero POWER INVALID, zero inference mismatches, zero attack disagreements, bare entities only enchantments).

Four cards admitted before are rejected now: CORE_BRM_013, CORE_CS2_029, CS2_012, HERO_08lbp (1–7 LOGO disagreements each). Their requirement sets are the same or wider; at least one code rests on a single game. Which code was not checked. Eight admitted cards gained codes from the pooled games (for example BT_490 `NONSTEALTH_ENEMY_TARGET`, EX1_002 `MINION_TARGET`).

| | stage 3c | stage 3d |
|---|---|---|
| accepted decisions | 16,036 | 17,051 |
| games with decisions | 1,385 | 1,406 |
| `target_requirements_unverified` | 17,726 | 15,473 |
| quarantined packets | 45,035 | 44,020 |
| candidate audit errors / replay failures | 0 / 0 | 0 / 0 |

Of the 2,253 packets released by the gate, 1,015 became decisions; the rest stopped at later gates (`hand_visibility_or_cost_unverified` 8,628 → 9,338, `card_or_dynamic_cost_unverified` 1,508 → 1,675, `attack_target_undecidable` 1,775 → 1,881, others smaller).

Project pytest: 143 passed (the `holdout_games` test went with the function).

Not verified:
- LOGO, like the holdout, cannot see a requirement that never failed in any HDT game;
- the 3 in-sample disagreements (EX1_144, DAL_010, CORE_RLK_567) are not explained; the EX1_144 one is the `CARDTYPE = 5` minion from stage 3b.

## Stage 3e (2026-11-07): untagged zero cost

Diagnosis of the 9,338 `hand_visibility_or_cost_unverified` packets (scratch wrapper around `_selection_gate`): in every one the offending hand card is known (no hidden card at all) and has no `COST` tag, and every such card costs 0 in CardDefs (12,459 entities: coins, TLC_451, JAIL_504t, Preparation, Innervate, …). The same cause blocks all 1,675 `card_or_dynamic_cost_unverified` packets (the played card) and 2,063 of 2,223 `hero_power_unverified` packets (0-cost hero powers such as JAIL_800hp2, BE_004p; the other 160 have two hero powers in play).

Firestone XML, like Power.log, omits zero-valued tags. Measured on all 1,758 Firestone games (`python scratch/firestone_untagged_cost.py <repo root>`):

| reveals (`FullEntity` / `ShowEntity` / `ChangeEntity`) of cards with CardDefs cost 0 | count |
|---|---|
| no `COST` tag | 89,598 (17,150 / 72,025 / 423) |
| explicit `COST` = 0 | 776 |
| explicit nonzero `COST` (cost changed) | 275 |

| plays of known cards without a `COST` tag, mana spent (`NUM_RESOURCES_SPENT_THIS_GAME` delta) | count |
|---|---|
| CardDefs cost 0, spent 0 | 2,857 |
| CardDefs cost 0, spent > 0 | 1 (OG_114 Forbidden Ritual: spends all mana by its effect) |
| CardDefs cost > 0, spent 0 | 3 |

Revealed cards with a nonzero CardDefs cost and no tag are rare (12 `FullEntity`, 0 `ShowEntity`/`ChangeEntity`), and the 3 such plays spent 0, so an untagged nonzero card is not read as its CardDefs cost. The spend measure is noisy (4,728 of 35,432 tagged plays spend a different amount, e.g. costs paid in health or reduced on play), so it only backs the reveal count.

**Change.** `cost_known(entity, card_db)`: a known card with a `COST` tag, or without one when its CardDefs cost is 0. The hand, played-card and hero-power checks of `_selection_gate` use it. `take_turn_snapshot` now falls back to the CardDefs cost for an untagged hero power (it wrote 2), as the hand already did.

| | stage 3d | stage 3e |
|---|---|---|
| accepted decisions | 17,051 | 28,549 |
| games with decisions | 1,406 | 1,703 |
| `hand_visibility_or_cost_unverified` | 9,338 | 0 |
| `card_or_dynamic_cost_unverified` | 1,675 | 0 |
| `hero_power_unverified` | 2,223 | 212 |
| quarantined packets | 44,020 | 32,522 |
| candidate audit errors / replay failures | 0 / 0 | 0 / 0 |

HDT calibration is unchanged (same `calibration_hdt.json`). Released packets that stopped at later gates: `no_alternative` 5,713 → 6,283, `tradeable_option_semantics_unproven` 517 → 1,218, `candidate_mana_cost_mismatch` 781 → 1,014. In the accepted records 15,070 hand cards with CardDefs cost 0 carry cost 0; hero-power cost equals CardDefs in 28,247 of 28,549 records, the rest are tagged live costs; no candidate has a negative mana cost.

Main quarantine reasons (of 32,522 packets): `target_requirements_unverified` 15,473, `no_alternative` 6,283, `suboption_unverified` 4,135, `attack_target_undecidable` 1,881, `tradeable_option_semantics_unproven` 1,218, `candidate_mana_cost_mismatch` 1,014.

Project pytest: 150 passed (7 new).

Not verified:
- the rule rests on the Firestone XML itself; HDT Power.log follows the same zero-tag convention but was not measured for it;
- the 12 untagged reveals of nonzero-cost cards are not explained;
- corpora built from `take_turn_snapshot` before this change (the frozen HDT split among them) may carry cost 2 for an untagged 0-cost hero power; not checked, not rebuilt.

## Stage 3f (2026-11-07): target requirements from card text

Diagnosis of the 15,473 `target_requirements_unverified` packets (`scratch/firestone_target_blockers.py`): 342 blocking cards. 262 never appear in HDT (they alone block 10,030 packets), 52 are rejected by LOGO (mostly cards seen in one HDT game), 24 have too few games. In 12,137 packets the blocking option is not the chosen one. HDT mining cannot reach these cards.

The requirement vocabulary is small and nearly always written in the card text. `text_requirements` reads the first chosen object of the English text: "a minion" -> `MINION`, "a friendly/an enemy minion" adds `FRIENDLY`/`ENEMY`, "an enemy" -> `ENEMY` + `HERO_OR_MINION`, "a (un)damaged minion" adds `(UN)DAMAGED`, "with N or more Attack" adds `MIN_ATTACK`, bare "Deal N damage." / "Restore N Health." -> `HERO_OR_MINION`. It abstains on phrases it cannot express (races, Legendary, Taunt, Deathrattle, hand or deck targets, "or less Attack", drawn/summoned objects, `{0}` placeholders).

Prerequisite fix: `clean_card_text` deleted `_`, which CardDefs uses as a layout space, so `text_en` read "acharacter", "enemyminion". It is now a space; the card cache was rebuilt by hand (its staleness check sees only XML dates).

**Check.** `mine_requirements` judges every HDT option with the text rule too (`text`, `text_disagree` per entry). `target_rule` uses the text requirements unless the card's HDT errors contradict them, then an admitted mined entry, else the packet stays quarantined. Candidates get legality `firestone_minus1_card_text_requirements_hdt_checked`.

| HDT check (1,643 games) | value |
|---|---|
| cards with targeted plays / rule applies | 257 / 171 |
| options agree / undecidable / disagree | 13,156 / 174 / 6 |
| contradicted cards (excluded) | 3: EX1_144, DAL_010 (1 option each, known state disagreements), DMF_515 (4) |
| mined vs text requirement sets (non-generic codes) | equal 139, text adds an unobserved code 31, mined has a code the text lacks 1 (DMF_515) |

DMF_515 is a parse miss: "Draw a spell. Combo: And a minion." has no target, the rule took "a minion" as one.

| | stage 3e | stage 3f |
|---|---|---|
| accepted decisions | 28,549 | 37,985 |
| games with decisions | 1,703 | 1,713 |
| `target_requirements_unverified` | 15,473 | 4,105 |
| quarantined packets | 32,522 | 23,086 |
| candidate audit errors / replay failures / `selection_illegal_by_rule` | 0 / 0 / 0 | 0 / 0 / 0 |

Candidates by legality label: text 108,310, mined 11,497 (gold 2,700 / 238). Later gates grew: `attack_target_undecidable` 1,881 -> 2,504, `tradeable_option_semantics_unproven` 1,218 -> 1,846, `candidate_mana_cost_mismatch` 1,014 -> 1,396, `hero_power_unverified` 212 -> 410.

Project pytest: 175 passed.

Not verified:
- the rule is checked on 171 HDT cards and missed on one (DMF_515); for cards outside HDT nothing catches such a miss except `selection_illegal_by_rule`, which sees only the chosen target;
- requirements absent from the text are invisible to the rule;
- texts come from the current CardDefs; text changes between patches are not tracked.

## Stage 3g (2026-11-07): alternate cost and the other quarantine reasons

**Breakdown** (`python scratch/firestone_quarantine_breakdown.py . <out.json>`, `python scratch/firestone_mana_mismatch.py . <out.json>`, Firestone, 1,758 games, diagnostic only):
- `attack_target_undecidable` 2,504: every packet has an enemy location among an attacker's targets; no other cause.
- `suboption_unverified` 4,135: the chosen PLAY block has a sub-option 1,741; a sub-option source elsewhere in the packet 2,394 (2,316 with targeted sub-options). Sources: board minions 2,270 (BE_017, BE_009, BE_784, GDB_100t*, titans), spells in hand 1,159 (EDR_813, CORE_AT_037...), hero power AV_205p 293.
- `tradeable_option_semantics_unproven` 1,846: the chosen option is the tradeable card in 134. Tradeable cards (CORE_SW_066, CORE_SW_072, JAM_034, CATA_203...) are legal options while their cost exceeds the mana: the option covers playing and trading.
- `candidate_mana_cost_mismatch` 1,396: the over-cost legal candidate has `CARD_ALTERNATE_COST` (tag 2837, HearthDb 1.59.8) in 555 packets: TLC_436 (value 3, "Costs Corpses instead of Mana"), value 1 on cards under a "costs Health" effect, value 2 on BE_042. The other 841 hold `PREPARE` (4354) cards (JAIL_912, JAIL_321, JAIL_444...), legal at any mana; their semantics are not established.

**HDT check** (`python scratch/hdt_mana_over_cost.py . <out.json>`, 1,652 games, Power.log errors): over-cost NONE candidates: `CARD_ALTERNATE_COST=1` 566, tradeable 1,013, `PREPARE` 100, no flag 4,110 (hero powers HERO_07bp/HERO_01bp, CATA_490, RLK_532...). The unflagged ones point at a mana tracking gap on the HDT stream; not investigated.

**Change.** Tag 2837 `CARD_ALTERNATE_COST` is mapped; `ReplayOptionCandidate.alternate_cost` takes it for PLAY candidates and is serialized as `alternate_cost`. `validate_option_decision` and both written-dataset audits skip the mana check for such candidates; tradeable and `PREPARE` cards still fail it.

| build | before | after |
|---|---|---|
| decisions | 37,985 | 38,523 |
| quarantined packets | 23,086 | 22,548 |
| `candidate_mana_cost_mismatch` | 1,396 | 841 |
| `candidate_action_type_unverified` | 109 | 126 |
| records with an alternate-cost candidate (gold) | - | 849 (237) |

Candidate audit errors 0, replay failures 0. Project pytest: 179 passed.

Not verified: `mana_cost` of an alternate-cost candidate is still its card cost; the Health, Armor or Corpses it spends are not checked against the hero or the corpse count.

## Next stages

3. More targeted plays: 4,105 packets are still `target_requirements_unverified` (not broken down after stage 3f): cards where the text rule abstains (race, Legendary, Taunt, Deathrattle, hand targets, `{0}` texts) and have no admitted mined entry. `REQ_TARGET_WITH_RACE` needs a race tag.
4. Corpora that need no option legality: mulligans and discover picks (`Choices`/`ChosenEntities`), deck and matchup statistics from `meta.json`, opponent play sequences.
5. Attacks on enemy locations (2,504 packets): which attackers may hit a location is not identified.
6. Tradeable and `PREPARE` cards (1,846 + 841 packets, plus 742 `DECK_ACTION` trades): need trade/prepare candidates in the schema and their cost rules.
7. Sub-options (4,135 packets): candidates per sub-option, with sub-option targets judged like targeted plays.
