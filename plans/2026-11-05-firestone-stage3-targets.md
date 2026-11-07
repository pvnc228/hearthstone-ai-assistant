# Plan: Firestone stage 3 — target legality, attacks and targeted plays

Status: done 2026-11-07 (see `docs/FIRESTONE_ADAPTER_2026-11-05.md`, stages 3 and 3b): option a) chosen, requirements mined from HDT. Stages 0–2 are done: `docs/FIRESTONE_ADAPTER_2026-11-05.md`, `JOURNAL.md` 2026-11-05.

## Why

After stage 2 the review corpus holds 3,258 decisions. The largest quarantine classes all involve targets:

- `target_errors_missing` 22,915 — the selection was inferred, but some option in the packet has targets;
- `targeted_action_unverified` 11,718 — the chosen action itself is targeted (`CARD_TARGET` before the block);
- `action_block_unverified:ATTACK` 1,891.

Firestone drops target errors, and the listed targets are mostly illegal: on 1,615 HDT games, 159,537 targets have `NONE` and 305,704 carry a PlayReq error. A Firestone target list therefore cannot serve as a legal set; legality has to be recomputed and proven on HDT.

Local `CardDefs.base.xml` (2026-11-03) has no `PlayRequirement` elements, so per-card target requirements of spells, battlecries and hero powers are not available locally.

## Steps

1. [x] **Explain the 3 targeted END_TURN mismatches** (`infer:targeted:END_TURN:mismatch` in `calibration_hdt.json`). Keep the END_TURN rule only if the cause is identified and excluded.
2. [x] **Attack-target legality from state.** Deterministic function: enemy side only; taunt; stealth; immune; dormant; untargetable/can't-be-attacked tags; Rush on the turn played (minions only); hero attacks. The attacker's own legality is already preserved in Firestone (option-level PlayReq codes).
3. [x] **Calibrate attacks on HDT.** In `firestone_calibrate`, compare the function with Power.log target errors for every ATTACK option: count agreement and every disagreement by PlayReq code. Gate: zero disagreement on the admitted subset; otherwise narrow the subset (e.g. no stealth/immune on board) until it is zero.
4. [x] **Admit attacks.** `infer_action` for `CARD_TARGET` + ATTACK block; candidates expand to (attacker, legal target) pairs; `require_calibration` checks the attack rule like the stage-2 rules; the audit re-derives targets from source XML.
5. [x] **Targeted plays (spells, battlecries, hero powers): choose a requirement source** — this needs a decision:
   - a) mine per-card requirements from HDT target errors (only cards seen in local games; unseen cards stay quarantined), or
   - b) a CardDefs build that includes `PlayRequirement` (e.g. HearthSim hsdata) — external download, only after explicit approval.
   Then calibrate per card on HDT and admit only cards with zero disagreement.

   Findings 2026-11-07:
   - Option b) gives nothing new: HearthstoneJSON (built from hsdata) build 255130 `CardDefs.xml` has no `PlayRequirement` (0 `reqID`), and SabberStone's `schema_observed.json` lists `playRequirements` as missing from every row. SabberStone's loader notes that the last CardDefs with requirements is build 36393 (`D:\AI\SabberStone\SabberStoneCore\resources\Data\CardDefs-36393.xml`, 2,162 `PlayRequirement`, sha256 `238916434b98…4d98`); nothing was downloaded.
   - CardDefs-36393 covers 2,952 of 17,703 legal non-attack targeted options in HDT (17%; 54 of 316 cards). Reprints carry new ids (`CORE_*`). SabberStone also hand-codes `PlayReq` for newer cards (1,321 references in 124 `CardSets` files); that is engine work, not an authoritative source.
   - Power.log names the failed requirement and its parameter for every target (`error=REQ_TARGET_WITH_RACE errorParam=24`). Codes on legal non-attack options (1,630 games): NONE 64,884; MINION_TARGET 18,401; FRIENDLY_TARGET 14,341; TARGET_NOT_IN_PLAY 7,002 (a hand-targeting card refuses board targets); ENEMY_TARGET 5,261; TARGET_WITH_SPELL_SCHOOL 1,986 (param 7); HERO_OR_MINION_TARGET 1,599; TARGET_TAUNTER 314; CAN_BE_TARGETED_BY_SPELLS 237; TARGET_NOT_UNTOUCHABLE 230; ENEMY_TARGET_NOT_IMMUNE 180; DAMAGED_TARGET 129; NONSTEALTH_ENEMY_TARGET 122; TARGET_WITH_RACE 95; TARGET_MUST_HAVE_TAG 79 (param 3881); UNDAMAGED 26; MUST_TARGET_TAUNTER 14; HAS_BONUS_EFFECT 7; MIN_ATTACK 7; WITH_DEATHRATTLE 6; CAN_BE_TARGETED_BY_HERO_POWERS 1.
   - Zones printed in log refs can be stale (own spells list "HAND" targets as NONE); mining must read target state from `GameStateTracker`, as the attack calibration does.
   - Proposed mining: per card, the requirement set = observed (code, param) failures; legality = every requirement predicate holds on tracked state; admit a card only with zero disagreement in-sample and on a later-games holdout, and a minimum number of games.
   - Done 2026-11-07: 38 of 257 cards admitted; corpus 8,010 → 8,471 decisions. Details and residual risks: docs, stage 3b.
6. [x] **Rebuild and report.** Rerun calibration and adapter; report accepted/quarantine deltas, per-rule agreement, and what stays quarantined.
7. [x] **Tests**: unit tests for each legality rule and for the attack/targeted audit; full pytest (known flaky: `tests/test_live_watcher.py::test_hearthstone_log_watcher_discovery`).

## Constraints

- Calibration evidence comes from one account and client; Firestone games are other players' games on overlapping builds (253216–255790) and dates.
- Choose One (`SubOption`) stays out: Firestone writes no sub-option errors, while a third of HDT sub-options carry one.
- The corpus remains a review corpus (`training_ready: false`) until the existing blockers are closed: paired state validation, game overlap with frozen eval/holdout, splits, provenance contract in trainer and audit.
