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
- **State:** the gold action needs an identified main player, tracked hand costs, heroes and hero powers. `ChangeEntity` is replayed as a transform (`CHANGE_ENTITY`, as in Power.log). A decision is rejected (`hidden_board_entity`) when a non-enchantment entity on the board, or a friendly secret, has no known card at that moment. Only `ResetGame` discards the rest of a game.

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

## Next stages

3. More targeted plays: 60 cards are rejected only for lack of holdout evidence and 115 for fewer than 3 games; more HDT games or a weaker per-card holdout rule (decision needed) would admit more. `REQ_TARGET_WITH_RACE` needs a race tag.
4. Corpora that need no option legality: mulligans and discover picks (`Choices`/`ChosenEntities`), deck and matchup statistics from `meta.json`, opponent play sequences.
