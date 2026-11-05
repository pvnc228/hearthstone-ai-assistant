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

Main remaining quarantine reasons (of 57,813 packets): `target_errors_missing` 22,915, `targeted_action_unverified` 11,718, `hidden_board_entity` 7,033, `hand_visibility_or_cost_unverified` 4,043, `no_alternative` 3,616, `suboption_unverified` 3,462, `action_block_unverified:ATTACK` 1,891.

Project pytest: 110 passed, 1 failed. The failure is `tests/test_live_watcher.py::test_hearthstone_log_watcher_discovery`, which passes on its own; it sorts two directories created in the same instant by `st_mtime`. `src/live` was not changed.

## Not verified

- Reconstructed states after `ChangeEntity` and hidden entities are covered by unit tests only. A paired check needs the same game in both formats, e.g. by running the Firestone C# converter on HDT Power.logs.
- Calibration comes from one account and client; Firestone games are other players' games on overlapping builds and dates.

Before using any of these records for training: paired state validation, game overlap check against the frozen evaluation and holdout sets, game-level and temporal splits with prompt deduplication, and an explicit Firestone provenance contract in the trainer and audit.

## Next stages

3. Targets: recompute target legality deterministically (friendly/enemy, taunt, stealth, immune, elusive), calibrate it against HDT target errors, and then admit attacks and targeted plays. The 3 targeted END_TURN mismatches need a look first.
4. Corpora that need no option legality: mulligans and discover picks (`Choices`/`ChosenEntities`), deck and matchup statistics from `meta.json`, opponent play sequences.
