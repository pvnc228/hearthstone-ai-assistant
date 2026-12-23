"""Run from the repository root with python -m scratch.audit_d1 after isolated builds."""

import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from src.parser import lab_dataset as lab

OUT = Path("data/cache/d1-20261223")
DATA = Path("data/processed")
HDT = Path(os.path.expandvars(r"%APPDATA%/HearthstoneDeckTracker"))
RAW = Path("data/raw/sabberstone-firestone")
LAB = Path("D:/AI/SabberStone/reports/lab10")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(name, obj):
    (OUT / name).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def deck_hash(cards):
    return digest(str(sorted(cards)).encode()) if cards and all(cards) else None


def main_deck(code):
    """Compare main decks only. Ignore heroes, format and optional sideboards."""
    buf = iter(base64.b64decode(code))

    def number():
        value = 0
        for shift in range(0, 35, 7):
            b = next(buf)
            value |= (b & 127) << shift
            if b < 128:
                return value
        raise ValueError("invalid varint")

    if (number(), number()) != (0, 1):
        raise ValueError("deck version")
    number()
    for _ in range(number()):
        number()
    cards = []
    for copies in (1, 2, 0):
        for _ in range(number()):
            card = number()
            cards.extend([card] * (copies or number()))
    return deck_hash(cards)


def inventory():
    stats = HDT / "DeckStats.xml"
    nodes = [g for g in ET.parse(stats).findall(".//Game") if g.findtext("ReplayFile")]
    index = {g.findtext("ReplayFile"): g for g in nodes}
    with sqlite3.connect("file:data/cache/cards.db?mode=ro", uri=True) as db:
        ids = dict(db.execute("select card_id, dbf_id from cards"))
    rows = []
    for path in sorted((HDT / "Replays").glob("*.hdtreplay")):
        g = index.get(path.name, ET.Element("missing"))
        cards = [
            ids.get(c.get("Id"))
            for c in g.findall("PlayerCards/Card")
            for _ in range(int(c.get("Count", 1)))
        ]
        with zipfile.ZipFile(path) as z:
            log = z.read("output_log.txt")
        plays = re.findall(
            rb"BLOCK_START BlockType=PLAY Entity=\[[^\r\n]*? cardId=(\w+)", log
        )
        rows.append(
            dict(
                source="hdt",
                file=path.name,
                sha=sha(path),
                payload=digest(log),
                game=g.findtext("GameId"),
                date=g.findtext("StartTime"),
                build=g.findtext("HearthstoneBuild"),
                hero=g.findtext("PlayerHero"),
                opponent=g.findtext("OpponentHero"),
                mode=g.findtext("GameMode"),
                result=g.findtext("Result"),
                deck=deck_hash(cards),
                sequence=digest(b",".join(plays)) if plays else None,
                first_plays=[digest(card) for card in plays[:6]],
                plays=len(plays),
                sends=log.count(b"GameState.SendOption()"),
                options=log.count(b"DebugPrintOptions"),
            )
        )
    missing = sorted(set(index) - {r["file"] for r in rows})
    for path in sorted(RAW.glob("*.xml.zip")):
        with zipfile.ZipFile(path) as z:
            meta = json.loads(z.read("meta.json"))
            xml = z.read("replay.xml")
        entities, plays = {}, []
        for tag in re.findall(
            rb"<(?:FullEntity|ShowEntity|ChangeEntity|Block) [^>]+>", xml
        ):
            attrs = dict(re.findall(rb'(\w+)="([^"]*)"', tag))
            if tag.startswith(b"<Block "):
                if attrs.get(b"type") == b"7" and entities.get(attrs.get(b"entity")):
                    plays.append(entities[attrs[b"entity"]])
            elif b"cardID" in attrs:
                entities[attrs.get(b"id", attrs.get(b"entity"))] = attrs[b"cardID"]
        rows.append(
            dict(
                source="fs",
                file=path.name,
                sha=sha(path),
                payload=digest(xml),
                packets=xml.count(b"<Options "),
                game="firestone:" + meta["reviewId"],
                date=meta.get("creationDate"),
                build=str(meta.get("buildNumber")),
                hero=meta.get("playerClass"),
                opponent=meta.get("opponentClass"),
                mode=meta.get("gameMode"),
                format=meta.get("gameFormat"),
                result=meta.get("result"),
                deck=main_deck(meta["playerDecklist"])
                if meta.get("playerDecklist")
                else None,
                sequence=digest(b",".join(plays)) if plays else None,
                first_plays=[digest(card) for card in plays[:6]],
                plays=len(plays),
            )
        )
    write(
        "inventory.json",
        dict(rows=rows, missing=missing, duplicate_stats=len(nodes) - len(index)),
    )


if __name__ == "__main__" and "inventory" in sys.argv:
    inventory()
    sys.exit()


def profile():
    return dict(
        games=set(),
        accepted=0,
        excluded=Counter(),
        choices=Counter(),
        available=Counter(),
        chosen=Counter(),
        classes=Counter(),
        builds=Counter(),
        cards_available=Counter(),
        cards_chosen=Counter(),
    )


def collect(p, game, hero, build, candidates, chosen):
    p["games"].add(game)
    p["accepted"] += 1
    p["choices"][len(candidates)] += 1
    p["available"].update({c["type"] for c in candidates})
    p["chosen"][chosen["type"]] += 1
    p["classes"][hero] += 1
    p["builds"][build] += 1
    p["cards_available"].update({c["card_id"] for c in candidates if c.get("card_id")})
    if chosen.get("card_id"):
        p["cards_chosen"][chosen["card_id"]] += 1


def duplicates(rows):
    results = {}
    for key in ("game", "sha", "payload", "sequence", "deck"):
        groups = defaultdict(list)
        for r in rows:
            if r[key] and (key != "sequence" or r["plays"] >= 6):
                groups[r[key].removeprefix("firestone:")].append(r)
        for label in ("hdt", "fs", "cross"):
            hits = []
            for group in groups.values():
                if label == "cross":
                    if len({r["source"] for r in group}) < 2:
                        continue
                    matches = group
                else:
                    matches = [r for r in group if r["source"] == label]
                if len(matches) > 1:
                    hits.append([r["game"] or r["sha"] for r in matches])
            results[label + "_" + key] = hits
    times = defaultdict(list)
    for r in rows:
        if r["date"] and r["hero"] and r["opponent"]:
            pair = tuple(
                sorted(s.lower().replace(" ", "") for s in (r["hero"], r["opponent"]))
            )
            times[pair].append((datetime.fromisoformat(r["date"]).timestamp(), r))
    results["near"] = [
        [
            a["game"],
            b["game"],
            round(abs(t - u)),
            bool(a["deck"] and a["deck"] == b["deck"]),
            a["plays"],
            b["plays"],
            sum(x == y for x, y in zip(a["first_plays"], b["first_plays"])),
        ]
        for group in times.values()
        for t, a in group
        if a["source"] == "hdt"
        for u, b in group
        if b["source"] == "fs" and abs(t - u) <= 1800
    ]
    results["review_ids"] = sorted(
        {game for pair in results["near"] for game in pair[:2]}
    )
    write("matches.json", results)
    print("matches", {k: len(v) for k, v in results.items()})


def signature(row):
    # Compare decision identity separately from descriptions and schema additions.
    keys = (
        "type",
        "option_id",
        "entity_id",
        "target_id",
        "position",
        "sub_option_id",
        "sub_entity_id",
    )

    def action(c):
        return tuple(c.get(k) for k in keys)

    def fp(value):
        return digest(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())

    cs = row["candidates"]
    costs = fp([(c.get("mana_cost"), c.get("is_tradeable")) for c in cs])
    alt = any(c.get("alternate_cost") for c in cs)
    for c in cs + [row["gold_action"]]:
        c.pop("alternate_cost", None)
    state = fp(row["state"])
    normalized = fp(row)
    for card in row["state"]["hand"]:
        card.pop("text", None)
    return dict(
        status=row.get("reason", "accepted"),
        options=row["options_id"],
        actions=fp([action(c) for c in cs]),
        selection=action(row["gold_action"]),
        state=state,
        nontext_state=fp(row["state"]),
        costs=costs,
        alt=alt,
        normalized=normalized,
    )


def audit():
    inv = read(OUT / "inventory.json")
    rows = inv["rows"]
    duplicates(rows)
    records = {r["game"]: r for r in rows if r["game"]}
    manifest = read(DATA / "next_action_split_manifest_v1.json")
    split = {}
    for name, part in manifest["splits"].items():
        assert len(set(part["game_ids"])) == part["games"] and not split.keys() & set(
            part["game_ids"]
        )
        split.update(dict.fromkeys(part["game_ids"], name.removesuffix("_game_ids")))
    profiles = defaultdict(profile)
    artifacts = {}
    for path in [
        HDT / "DeckStats.xml",
        *sorted((HDT / "CardDefs").glob("CardDefs.*.xml")),
        Path("data/cache/cards.db"),
        RAW / "manifest.json",
        DATA / "train_actions.jsonl",
        DATA / "next_action_split_manifest_v1.json",
        *sorted((DATA / "firestone_v2").glob("*.json")),
        *sorted(Path("src/parser").glob("*.py")),
        *sorted(Path("src/card_db").glob("*.py")),
        DATA / "next_action_validation_report.json",
        OUT / "hdt.json",
        OUT / "fs/report.json",
        Path(__file__),
        OUT / "inventory.json",
    ]:
        artifacts[str(path)] = sha(path)
    old = {}
    diff = defaultdict(list)
    counts = Counter()
    seen = {}
    current_fs = read(OUT / "fs/report.json")
    baseline_fs = read(DATA / "firestone_v2/report.json")
    assert current_fs == dict(
        baseline_fs, candidate_sha256=current_fs["candidate_sha256"]
    )
    assert sha(DATA / "train_next_actions.jsonl") == manifest["source"]["sha256"]
    for source, folder, report, filenames in [
        (
            "v1",
            DATA,
            "next_action_validation_report.json",
            ("train_next_actions.jsonl", "train_next_actions_quarantine.jsonl"),
        ),
        ("current", OUT, "hdt.json", ("hdt.jsonl", "hdt_q.jsonl")),
        (
            "firestone",
            DATA / "firestone_v2",
            "report.json",
            ("candidate_schema_v2.jsonl", "quarantine.jsonl"),
        ),
    ]:
        fs = source == "firestone"
        info = read(folder / report)
        stats = info if fs else info["decisions"]
        total = (
            stats["candidate_records"] + stats["quarantined_packets"]
            if fs
            else stats["option_selections_total"]
        )
        keys, games, reasons = set(), set(), Counter()
        for rejected, filename in enumerate(filenames):
            path = folder / filename
            artifacts[str(path)] = sha(path)
            expected = (
                info[["candidate_sha256", "quarantine_sha256"][rejected]]
                if fs
                else info["artifacts"][
                    ["dataset_sha256", "quarantine_sha256"][rejected]
                ]
            )
            assert artifacts[str(path)] == expected
            if fs:
                new = OUT / "fs" / filename
                artifacts[str(new)] = sha(new)
                assert (
                    artifacts[str(new)]
                    == current_fs[
                        "quarantine_sha256" if rejected else "candidate_sha256"
                    ]
                )
                if rejected:
                    assert artifacts[str(new)] == expected
                else:
                    text_changes = Counter()
                    with path.open("rb") as original, new.open("rb") as rebuilt:
                        for left, right in zip(original, rebuilt, strict=True):
                            if left == right:
                                continue
                            before, after = json.loads(left), json.loads(right)
                            for c, d in zip(
                                before["state"]["hand"],
                                after["state"]["hand"],
                                strict=True,
                            ):
                                if c.get("text") != d.get("text"):
                                    text_changes[c["card_id"]] += 1
                                    c["text"] = d["text"]
                            assert before == after
                            text_changes["records"] += 1
                    write("firestone_text.json", text_changes)
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    row = json.loads(line)
                    game = row["game_id"]
                    key = (game, row["decision_id"])
                    assert key not in keys and bool(row.get("reason")) == bool(rejected)
                    keys.add(key)
                    games.add(game)
                    meta = records[game]
                    assert row["replay_file"] == meta["file"]
                    group = "review" if fs else split.get(game, "outside_v1")
                    p = profiles[source + "/" + group]
                    p["games"].add(game)
                    if rejected:
                        reasons[row["reason"]] += 1
                    elif group in ("test", "temporal_holdout"):
                        p["accepted"] += 1
                    if group not in ("test", "temporal_holdout"):
                        if rejected:
                            p["excluded"][row["reason"]] += 1
                        else:
                            cs = row["candidates"]
                            (chosen,) = [
                                c for c in cs if c["id"] == row["chosen_candidate_id"]
                            ]
                            collect(p, game, meta["hero"], meta["build"], cs, chosen)
                    if source == "v1":
                        old[key] = signature(row)
                    elif source == "current" and key in old:
                        before = old.pop(key)
                        if before["status"] != "accepted" and not rejected:
                            assert before["status"] == "candidate_mana_cost_mismatch"
                            assert {
                                c["alternate_cost"]
                                for c in row["candidates"]
                                if c["type"] == "PLAY"
                                and c["mana_cost"] > row["state"]["mana"]
                            } == {1}
                        after = signature(row)
                        changes = [k for k in before if before[k] != after[k]]
                        counts[before["status"] + " -> " + after["status"]] += 1
                        for change in changes:
                            diff[change].append(key)
                    elif source == "current":
                        counts["new/" + row.get("reason", "accepted")] += 1
        assert len(keys) == total and reasons == stats["quarantine_reasons"]
        by_game = Counter(game for game, _ in keys)
        for game, count in by_game.items():
            assert count == records[game]["packets" if fs else "sends"]
        seen[source] = games
        print(source, len(keys), len(games))
    assert not old
    assert (
        sum(r["packets"] for r in rows if r["source"] == "fs")
        == baseline_fs["candidate_records"] + baseline_fs["quarantined_packets"]
    )
    cutoff = datetime.fromisoformat(
        read(DATA / "next_action_validation_report.json")["generated_at_utc"]
    )
    wins = [r for r in rows if r["mode"] == "Ranked" and r["result"] == "Win"]
    original = [r for r in wins if datetime.fromisoformat(r["date"]) <= cutoff]
    assert len(original) == 549 and {r["game"] for r in original if r["sends"]} == set(
        split
    )
    assert (
        sum(r["sends"] for r in original)
        == read(DATA / "next_action_validation_report.json")["decisions"][
            "option_selections_total"
        ]
    )
    assert (
        sum(r["sends"] for r in wins)
        == read(OUT / "hdt.json")["decisions"]["option_selections_total"]
    )
    assert len(wins) == read(OUT / "hdt.json")["source"]["games"]
    assert {r["game"] for r in wins if r["sends"]} == seen["current"]
    for name, part in manifest["splits"].items():
        p = profiles["v1/" + name.removesuffix("_game_ids")]
        assert len(p["games"]) == part["games"] and p["accepted"] == part["records"]
    eligible = {
        r["game"] for r in rows if r["mode"] == "Ranked" and r["result"] == "Win"
    }
    absent = eligible - seen["current"]
    print(
        "without decisions",
        len(absent),
        Counter((records[g]["sends"], bool(records[g]["options"])) for g in absent),
    )
    print("transitions", counts, "changed", {k: len(v) for k, v in diff.items()})
    write(
        "changes.json",
        dict(changed=diff, transitions=counts, no_decisions=sorted(absent)),
    )
    previous_seeds = set()
    for n in (10, 100):
        root, plan = LAB / f"pilot{n}", LAB / f"plan{n}.json"
        for path in (plan, *sorted(root.glob("*/manifest.json"))):
            artifacts[str(path)] = sha(path)
        groups = {}
        for ex in lab.examples(root, plan):
            s = ex["split"]
            assert groups.setdefault(ex["group"], s) == s
            name = f"lab{n}/{s}"
            if s not in ("train", "validation"):
                profiles[name]["games"].add(ex["game"])
                profiles[name]["accepted"] += 1
                continue
            x = ex["features"]
            cs = x["candidates"]
            hero = {"HERO_01": "Warrior", "HERO_07": "Warlock"}[
                x["state"]["friendly_hero"]["card_id"]
            ]
            slots = {f"hand_{i}": card for i, card in enumerate(x["state"]["hand"])}
            slots.update(
                {
                    c["slot"]: c
                    for k in ("friendly_board", "friendly_locations")
                    for c in x["state"][k]
                }
            )
            slots.update(
                friendly_hero=x["state"]["friendly_hero"],
                friendly_power=x["state"]["hero_power"],
            )
            cs = [
                dict(c, card_id=slots.get(c["source"], {}).get("card_id")) for c in cs
            ]
            for label in (name, name + "/" + ex["policy"]):
                collect(
                    profiles[label], ex["game"], hero, "255130", cs, cs[ex["label"]]
                )
        assert not previous_seeds.intersection(groups)
        previous_seeds.update(groups)
    for name, p in profiles.items():
        if p["choices"]:
            assert (
                sum(p["choices"].values()) == sum(p["chosen"].values()) == p["accepted"]
            )
        p["games"] = len(p["games"])
        print(
            name,
            p["games"],
            p["accepted"],
            p["choices"][1],
            sum(p["excluded"].values()),
        )
    write("profiles.json", profiles)
    write(
        "inputs.json",
        dict(
            python=sys.version,
            commit=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            sha256=artifacts,
        ),
    )


if __name__ == "__main__":
    audit()
