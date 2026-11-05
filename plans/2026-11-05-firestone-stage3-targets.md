# Plan: Firestone stage 3 — target legality, attacks and targeted plays

Status: planned (2026-11-05). Stages 0–2 are done: `docs/FIRESTONE_ADAPTER_2026-11-05.md`, `JOURNAL.md` 2026-11-05.

## Why

After stage 2 the review corpus holds 3,258 decisions. The largest quarantine classes all involve targets:

- `target_errors_missing` 22,915 — the selection was inferred, but some option in the packet has targets;
- `targeted_action_unverified` 11,718 — the chosen action itself is targeted (`CARD_TARGET` before the block);
- `action_block_unverified:ATTACK` 1,891.

Firestone drops target errors, and the listed targets are mostly illegal: on 1,615 HDT games, 159,537 targets have `NONE` and 305,704 carry a PlayReq error. A Firestone target list therefore cannot serve as a legal set; legality has to be recomputed and proven on HDT.

Local `CardDefs.base.xml` (2026-11-03) has no `PlayRequirement` elements, so per-card target requirements of spells, battlecries and hero powers are not available locally.

## Steps

1. [ ] **Explain the 3 targeted END_TURN mismatches** (`infer:targeted:END_TURN:mismatch` in `calibration_hdt.json`). Keep the END_TURN rule only if the cause is identified and excluded.
2. [ ] **Attack-target legality from state.** Deterministic function: enemy side only; taunt; stealth; immune; dormant; untargetable/can't-be-attacked tags; Rush on the turn played (minions only); hero attacks. The attacker's own legality is already preserved in Firestone (option-level PlayReq codes).
3. [ ] **Calibrate attacks on HDT.** In `firestone_calibrate`, compare the function with Power.log target errors for every ATTACK option: count agreement and every disagreement by PlayReq code. Gate: zero disagreement on the admitted subset; otherwise narrow the subset (e.g. no stealth/immune on board) until it is zero.
4. [ ] **Admit attacks.** `infer_action` for `CARD_TARGET` + ATTACK block; candidates expand to (attacker, legal target) pairs; `require_calibration` checks the attack rule like the stage-2 rules; the audit re-derives targets from source XML.
5. [ ] **Targeted plays (spells, battlecries, hero powers): choose a requirement source** — this needs a decision:
   - a) mine per-card requirements from HDT target errors (only cards seen in local games; unseen cards stay quarantined), or
   - b) a CardDefs build that includes `PlayRequirement` (e.g. HearthSim hsdata) — external download, only after explicit approval.
   Then calibrate per card on HDT and admit only cards with zero disagreement.
6. [ ] **Rebuild and report.** Rerun calibration and adapter; report accepted/quarantine deltas, per-rule agreement, and what stays quarantined.
7. [ ] **Tests**: unit tests for each legality rule and for the attack/targeted audit; full pytest (known flaky: `tests/test_live_watcher.py::test_hearthstone_log_watcher_discovery`).

## Constraints

- Calibration evidence comes from one account and client; Firestone games are other players' games on overlapping builds (253216–255790) and dates.
- Choose One (`SubOption`) stays out: Firestone writes no sub-option errors, while a third of HDT sub-options carry one.
- The corpus remains a review corpus (`training_ready: false`) until the existing blockers are closed: paired state validation, game overlap with frozen eval/holdout, splits, provenance contract in trainer and audit.
