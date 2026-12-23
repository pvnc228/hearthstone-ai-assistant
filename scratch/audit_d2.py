"""Compare isolated Ranked builds with D1. Never select an action using future events."""

import hashlib
import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from src.parser.replay_reader import DEFAULT_REPLAY_DIR, load_deck_stats_index

ROOT = Path("data/cache/d2-20261223")
D1 = Path("data/cache/d1-20261223")


def rows(path):
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            yield json.loads(line)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def selection(gold):
    return tuple(
        gold[k] for k in ("option_id", "sub_option_id", "target_id", "position")
    )


def audit(folder):
    stats = load_deck_stats_index()
    split = read(Path("data/processed/next_action_split_manifest_v1.json"))["splits"]
    hidden = set(
        split["test_game_ids"]["game_ids"]
        + split["temporal_holdout_game_ids"]["game_ids"]
    )
    old = {
        r["decision_id"]: (
            r.get("reason", "accepted"),
            r["options_id"],
            selection(r["gold_action"]),
        )
        for f in ("hdt.jsonl", "hdt_q.jsonl")
        for r in rows(D1 / f)
    }
    inv = read(D1 / "inventory.json")["rows"]
    for result in ("Win", "Loss"):
        info = read(folder / (result + ".json"))
        for key in ("dataset", "quarantine"):
            with Path(info["artifacts"][key]).open("rb") as stream:
                assert (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    == info["artifacts"][key + "_sha256"]
                )
        assert not info["decisions"]["accepted_gate_violations"]
        expected = {
            r["game"]: r["sends"]
            for r in inv
            if r["mode"] == "Ranked" and r["result"] == result
        }
        assert len(expected) == info["source"]["games"]
        print(
            result,
            info["decisions"]["accepted"],
            info["decisions"]["quarantine_reasons"],
        )
        ids = set()
        per_game = Counter()
        examples = defaultdict(list)
        counts = Counter()
        checks = Counter()
        changes = Counter()
        classes = Counter()
        for suffix in (".jsonl", "_q.jsonl"):
            for r in rows(folder / (result + suffix)):
                key = r["decision_id"]
                assert key not in ids
                ids.add(key)
                per_game[r["game_id"]] += 1
                g = r["gold_action"]
                if result == "Win":
                    prev, opts, sel = old.pop(key)
                    assert opts == r["options_id"] and sel == selection(g)
                    changes[prev + " -> " + r.get("reason", "accepted")] += 1
                if r["game_id"] in hidden or r.get("reason"):
                    continue
                cs = r["candidates"]
                counts["open"] += 1
                counts["multi"] += len(cs) > 1
                counts["subtarget"] += any(c.get("target_scope") for c in cs)
                counts["alternate"] += any(c.get("alternate_cost") for c in cs)
                classes[stats[r["replay_file"]].player_hero] += 1
                counts["chosen/" + g["type"]] += 1
                for c in cs:
                    if c.get("deck_role") == "deck":
                        counts["offered_" + c["type"]] += 1
                if (
                    g["type"] in ("PLAY", "HERO_POWER")
                    or g.get("deck_role")
                    or g.get("alternate_cost")
                    or g.get("sub_option_id", -1) >= 0
                ):
                    examples[r["replay_file"]].append(
                        (
                            int(key.split(":")[-1]),
                            key,
                            g,
                            r["state"]["max_mana"] - r["state"]["mana"],
                        )
                    )
        assert per_game == Counter(expected)
        mismatches = []
        for file, items in examples.items():
            with zipfile.ZipFile(DEFAULT_REPLAY_DIR / file) as z:
                log = z.read("output_log.txt").replace(b"\\n", b"\n")
            segments = log.split(b"GameState.SendOption()")
            player = re.escape(stats[file].player_name.encode())
            changes_re = re.compile(
                rb"TAG_CHANGE Entity="
                + player
                + rb" tag=(RESOURCES_USED|TEMP_RESOURCES) value=(\d+)"
            )
            before = []
            resources = {b"RESOURCES_USED": 0, b"TEMP_RESOURCES": 0}
            # Reconnected games can start part-way through a turn, with
            # nonzero balances in the friendly Player declaration.
            pid = str(stats[file].friendly_player_id).encode()
            initial = re.search(
                rb"Player EntityID=\d+ PlayerID=" + pid
                + rb"\b[^\r\n]*((?:[\r\n]+[^\r\n]*? - +tag=[^\r\n]*)*)",
                segments[0],
            )
            if initial:
                for name, value in re.findall(
                    rb"tag=(RESOURCES_USED|TEMP_RESOURCES) value=(\d+)", initial[1]
                ):
                    resources[name] = int(value)
            for segment in segments:
                before.append(resources.copy())
                for name, value in changes_re.findall(segment):
                    resources[name] = int(value)
            for seq, key, g, used in items:
                line = re.search(
                    rb"BLOCK_START BlockType=(PLAY|DECK_ACTION|ATTACK) Entity=([^\r\n]+?) EffectCardId=",
                    segments[seq],
                )
                entity = re.search(rb"\bid=(\d+)\b", line[2]) if line else None
                actual = line[1].decode() if line else "missing"
                card = re.search(rb"cardId=(\w+)", line[2]) if line else None
                label = (
                    g["type"]
                    if g.get("deck_role")
                    else "alt"
                    if g.get("alternate_cost")
                    else "sub"
                    if g.get("sub_option_id", -1) >= 0
                    else "ordinary_" + g["type"]
                )
                expected_kind = (
                    "DECK_ACTION" if g.get("deck_role") == "deck" else "PLAY"
                )
                ok = bool(
                    entity
                    and int(entity[1]) == g["entity_id"]
                    and (not card or card[1].decode() == g["card_id"])
                    and actual == expected_kind
                )
                checks[f"{label}/{actual}/{ok}"] += 1
                if ok:
                    block = (
                        segments[seq][line.end() :]
                        .split(b"BLOCK_END", 1)[0]
                        .split(b"BLOCK_START", 1)[0]
                    )
                    prior = before[seq]
                    after = prior.copy()
                    for name, value in changes_re.findall(block):
                        after[name] = int(value)
                    if prior[b"RESOURCES_USED"] != used:
                        counts["resource_baseline_mismatch"] += 1
                        mismatches.append(
                            (
                                key,
                                g["card_id"],
                                "baseline",
                                prior[b"RESOURCES_USED"],
                                used,
                            )
                        )
                        continue
                    if after != prior:
                        delta = (
                            after[b"RESOURCES_USED"]
                            - used
                            + prior[b"TEMP_RESOURCES"]
                            - after[b"TEMP_RESOURCES"]
                        )
                        costs_ok = delta == (
                            0 if g.get("alternate_cost") else g["mana_cost"]
                        )
                        counts[f"paid/{label}/{costs_ok}"] += 1
                        if not costs_ok:
                            mismatches.append(
                                (key, g["card_id"], "paid", delta, g["mana_cost"])
                            )
                    elif not g.get("alternate_cost") and g["mana_cost"]:
                        counts["without_direct_debit/" + label] += 1
                        mismatches.append(
                            (key, g["card_id"], "missing_debit", g["mana_cost"])
                        )
                    elif g.get("alternate_cost"):
                        counts["alternate_without_mana_debit"] += 1
                if not ok:
                    mismatches.append((key, g["card_id"], label, actual))
        print(counts, checks, changes)
        print("mismatches", mismatches[:4])
        (folder / (result + "_audit.json")).write_text(
            json.dumps(
                dict(
                    metrics=counts,
                    checks=checks,
                    transitions=changes,
                    mismatches=mismatches,
                    heroes=classes,
                ),
                indent=2,
            ),
            encoding="utf-8",
        )
    assert not old


if __name__ == "__main__":
    audit(ROOT / sys.argv[1])
