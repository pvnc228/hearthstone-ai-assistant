"""Checked synthetic Lab batches. Only features enter the model."""

from contextlib import closing
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def plan_at(path):
    plan = read(path)
    require(
        plan["schema"] == "sabberstone.lab.v2"
        and plan["source"] == "synthetic"
        and plan["rules"] == 255130
        and re.fullmatch("[a-f0-9]{40}", plan["base"]),
        "version",
    )
    files = plan["files"]
    require(
        len(files) == 8
        and all(
            p
            == (
                "core-extensions/SabberStoneCoreConsole/bin/Release/net8.0/"
                if p.endswith(".dll")
                else ".hearthstone-data/"
            )
            + Path(p).name
            for p in files
        )
        and {Path(p).name for p in files}
        == {
            "SabberStoneCore.dll",
            "SabberStoneBasicAI.dll",
            "SabberStoneSilverfish.dll",
            "SabberStoneCoreConsole.dll",
            "CardDefs.xml",
            "CardText.xml",
            "PlayErrors.xml",
            "AssembleTemplates.tsv",
        }
        and all(re.fullmatch("[a-f0-9]{64}", h) for h in [*files.values(), plan["registry"]]),
        "fingerprints",
    )
    seen = set()
    require(plan["jobs"], "empty plan")
    for job in plan["jobs"]:
        cfg = job["config"]
        require(
            job["split"] in ("train", "validation", "test", "transfer")
            and job["sides"]
            and set(job["sides"]) <= {"A", "B"},
            "selection",
        )
        limits = {"MaxSeconds", "MaxTurns", "MaxActions", "SearchWidth", "SearchNodes", "SearchDepth"}
        require(
            set(cfg) == limits | {"Games", "Swap", "A", "B", "Seed"}
            and all(type(cfg[k]) is int and cfg[k] > 0 for k in limits)
            and type(cfg["Seed"]) is int
            and type(cfg["Games"]) is int,
            "limits",
        )
        require(
            cfg["Swap"] is True and 2 <= cfg["Games"] <= 10 and cfg["Games"] % 2 == 0,
            "expected complete mirror pairs",
        )
        for side in "AB":
            require(
                set(cfg[side]) == {"Policy", "Code", "Seed"}
                and cfg[side]["Policy"] in ("basic-aggro", "random")
                and cfg[side]["Code"]
                and type(cfg[side]["Seed"]) is int,
                "policy",
            )
        for seed in range(cfg["Seed"], cfg["Seed"] + cfg["Games"] // 2):
            require(seed not in seen and 0 <= seed < 2**31, "duplicate seed group")
            seen.add(seed)
    return plan


def action_id(a):
    return "|".join(
        map(
            str,
            [
                "v1",
                a["Type"],
                a["ControllerId"],
                a["SourceEntityId"],
                a["TargetEntityId"],
                a["ChooseOne"],
                a["ZonePosition"],
                str(a["SkipPrePhase"]).lower(),
                ",".join(map(str, a["ChoiceEntityIds"])),
            ],
        )
    )


def features(row):
    obs = row["Observation"]
    actor = row["Friendly"]["Player"]
    require(
        obs["ActivePlayerId"] == obs["PerspectivePlayerId"] == actor
        and not obs["IsGameOver"]
        and obs["WinnerPlayerId"] is None,
        "perspective",
    )
    refs = {0: ""}
    state = {}
    for key in (
        "Turn",
        "CurrentMana",
        "BaseMana",
        "OverloadOwed",
        "OverloadLocked",
        "CardsPlayedThisTurn",
        "FriendlyDeckCount",
        "OpponentDeckCount",
        "OpponentHandCount",
        "OpponentSecretCount",
    ):
        require(type(obs[key]) is int, "state")
        state[{"CurrentMana": "mana", "BaseMana": "max_mana"}.get(key, snake(key))] = obs[key]

    def bind(entity, slot):
        require(entity not in refs, "duplicate entity")
        refs[entity] = slot

    for side in ("Friendly", "Opponent"):
        prefix = side.lower()
        info, hero = row[side], obs[side + "Hero"]
        bind(hero["EntityId"], prefix + "_hero")
        bind(info["Power"], prefix + "_power")
        state[prefix + "_hero"] = dict(
            fields(
                hero, "Health Armor Attack IsImmune IsFrozen HasWeapon WeaponAttack WeaponDurability"
            ),
            card_id=info["Hero"],
        )
        state["hero_power" if side == "Friendly" else "opponent_power"] = {
            "card_id": hero["HeroPowerCardId"],
            "cost": info["Cost"],
        }
        locations = {x["Id"]: x["Durability"] for x in info["Locations"]}
        board, places = [], []
        for i, card in enumerate(obs[side + "Board"]):
            slot = prefix + "_board_" + str(i)
            bind(card["EntityId"], slot)
            item = fields(
                card,
                "CardId ZonePosition Attack Health MaxHealth HasTaunt HasDivineShield "
                "HasStealth HasPoisonous HasLifesteal IsSilenced IsFrozen IsImmune CanAttack Exhausted",
            )
            item["slot"] = slot
            if card["EntityId"] in locations:
                item["durability"] = locations[card["EntityId"]]
                places.append(item)
            else:
                board.append(item)
        state[prefix + "_board"], state[prefix + "_locations"] = board, places
    state["hand"] = []
    for i, card in enumerate(obs["FriendlyHand"]):
        bind(card["EntityId"], f"hand_{i}")
        state["hand"].append(fields(card, "CardId CardType Cost"))
    state["friendly_secrets"] = row["Secrets"]
    require(len(row["Secrets"]) == obs["FriendlySecretCount"], "secrets")
    choices = row["Choices"] or []
    state["choices"] = [c["Card"] for c in choices]
    choice_slots = {c["Id"]: i for i, c in enumerate(choices)}
    options = {}
    for i, a in enumerate(row["Legal"]):
        require(
            a["Ordinal"] == i
            and a["ControllerId"] == actor
            and action_id(a) == a["ActionId"]
            and re.fullmatch("[A-Z_]+", a["Type"]),
            "action key",
        )
        pos = a["ZonePosition"] + 1 if a["Type"] == "PLAY_CARD" else 0
        key = (
            a["Type"],
            refs[a["SourceEntityId"]],
            refs[a["TargetEntityId"]],
            pos,
            a["ChooseOne"],
            a["SkipPrePhase"],
            tuple(sorted(choice_slots[c] for c in a["ChoiceEntityIds"])),
        )
        require(key not in options, "ambiguous option")
        options[key] = a["ActionId"]
    order = sorted(options)
    ids = [options[k] for k in order]
    require(ids.count(row["Chosen"]) == 1, "illegal label")
    candidates = []
    for i, (kind, source, target, pos, sub, skip, picks) in enumerate(order):
        desc = f"{kind} {source} -> {target} pos={pos} sub={sub} skip={skip}"
        for pick in picks:
            desc += f" choice={pick}/{state['choices'][pick]}"
        candidates.append(
            dict(
                id=i,
                type=kind,
                source=source,
                target=target,
                position=pos,
                sub_option_id=sub,
                skip_pre_phase=skip,
                choices=picks,
                description=desc,
            )
        )
    return (
        dict(state=state, candidates=candidates, mask=[True] * len(ids)),
        ids.index(row["Chosen"]),
        ids,
    )


def snake(s):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()


def fields(obj, names):
    return {snake(k): obj[k] for k in names.split()}


def reward(winner, actor):
    return 0 if winner is None else 1 if actor == winner else -1


def lines(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def inspect_batch(folder, job, groups, decks):
    cfg = job["config"]
    with closing(lines(folder / "trajectories.jsonl")) as rows:
        return inspect_rows(folder, job, groups, decks, rows, cfg)


def inspect_rows(folder, job, groups, decks, rows, cfg):
    counts = Counter()
    games = list(lines(folder / "games.jsonl"))
    require(len(games) == cfg["Games"], "game count")
    for index, record in enumerate(games):
        game = record["Match"]
        step = index // 2
        seed = cfg["Seed"] + step
        require(set(record["Options"]) == set(cfg), "missing options")
        require(game["Index"] == index and game["Seed"] == seed, "game order")
        for key, v in cfg.items():
            actual = record["Options"][key]
            require(
                (all(actual[k] == x for k, x in v.items()) if isinstance(v, dict) else actual == v),
                "configuration",
            )
        players = [game["Player1"], game["Player2"]]
        for seat, p in enumerate(players):
            side = "AB"[seat ^ (index % 2)]
            require(
                p["Side"] == side
                and p["Seed"] == cfg[side]["Seed"] + step
                and p["Policy"] == cfg[side]["Policy"],
                "bot or seat",
            )
            deck = encode([p["Hero"], sorted(p["Main"]), sorted(p["Band"])])
            require(decks.setdefault(cfg[side]["Code"], deck) == deck, "deck changed")
            transfer = job["split"] == "transfer"
            require(decks.setdefault(("holdout", deck), transfer) == transfer, "transfer overlap")
            support = record[f"Support{seat + 1}"]
            require(
                support["Build"] == 255130 and support["Effects"] and support["Combinations"], "support"
            )
        status = game["Status"]
        counts[status] += 1
        require(
            status
            in ("completed", "action_limit", "turn_limit", "game_time_limit", "cancelled", "error"),
            "unknown status",
        )
        outcome = game["Outcome"]
        if status != "completed":
            require(not outcome or not outcome["Completed"], "unfinished")
            continue
        require(
            game["Actions"] and outcome["Completed"] and outcome["TerminationReason"] == status,
            "completion",
        )
        winner = outcome["WinnerPlayerId"]
        require(
            winner in (None, 2, 3)
            and outcome["PerspectiveResult"] == {1: "win", 0: "draw", -1: "loss"}[reward(winner, 2)],
            "winner",
        )
        digest = hashlib.sha256()
        turn = 0
        for n, action in enumerate(game["Actions"]):
            row = next(rows, None)
            require(
                row and row["Game"] == index and row["Index"] == n and row["Chosen"] == action,
                "sequence",
            )
            seat = row["Seat"]
            require(
                seat in (1, 2)
                and row["Friendly"]["Player"] == seat + 1
                and row["Opponent"]["Player"] == 4 - seat,
                "seat",
            )
            if n == 0:
                require(game["FirstSide"] == players[seat - 1]["Side"], "opening side")
            require(turn <= row["Observation"]["Turn"] <= game["Turns"], "turn")
            turn = row["Observation"]["Turn"]
            x, label, _ = features(row)
            digest.update(encode([x, label]).encode())
            counts["decisions"] += 1
            if players[seat - 1]["Side"] in job["sides"]:
                counts["selected"] += 1
        key = digest.hexdigest()
        require(groups.setdefault(key, seed) == seed, "duplicate trajectory across groups")
    require(next(rows, None) is None, "extra decisions")
    return dict(counts)


FILES = ("games.jsonl", "trajectories.jsonl", "metrics.json")


def manifest(folder, plan_hash, index):
    return dict(plan=plan_hash, index=index, files={name: sha(folder / name) for name in FILES})


def verify(root, plan_path, partial=False):
    root, plan_path = Path(root), Path(plan_path)
    plan = plan_at(plan_path)
    fingerprint = sha(plan_path)
    require(sha(root / "plan.json") == fingerprint, "plan mismatch")
    folders = sorted(p for p in root.iterdir() if p.name != "plan.json")
    require(
        len(folders) <= len(plan["jobs"]) and (partial or len(folders) == len(plan["jobs"])),
        "incomplete dataset",
    )
    groups, decks = {}, {}
    for i, folder in enumerate(folders):
        require(
            folder.name == f"{i:05}" and {p.name for p in folder.iterdir()} == {*FILES, "manifest.json"},
            "incomplete package",
        )
        require(read(folder / "manifest.json") == manifest(folder, fingerprint, i), "checksum")
        metrics = inspect_batch(folder, plan["jobs"][i], groups, decks)
        require(metrics == read(folder / "metrics.json"), "metrics")
    return plan, len(folders)


def examples(root, plan_path):
    plan, _ = verify(root, plan_path)
    for i, job in enumerate(plan["jobs"]):
        folder = Path(root) / f"{i:05}"
        games = [g["Match"] for g in lines(folder / "games.jsonl")]
        for row in lines(folder / "trajectories.jsonl"):
            game = games[row["Game"]]
            player = game["Player" + str(row["Seat"])]
            if player["Side"] not in job["sides"]:
                continue
            x, label, ids = features(row)
            yield dict(
                features=x,
                label=label,
                value=reward(game["Outcome"]["WinnerPlayerId"], row["Friendly"]["Player"]),
                policy=player["Policy"],
                split=job["split"],
                group=game["Seed"],
                game=(i, row["Game"]),
                index=row["Index"],
                action_ids=ids,
            )


def batches(root, plan_path, split, policy, size=32):
    """Keep policy cohorts separate. Padding is local to each batch."""
    require(
        split in ("train", "validation", "test", "transfer")
        and size > 0
        and policy in ("random", "basic-aggro"),
        "batch parameters",
    )
    pending = []
    for ex in examples(root, plan_path):
        if ex["split"] != split or ex["policy"] != policy:
            continue
        pending.append(ex)
        if len(pending) == size:
            yield collate(pending)
            pending = []
    if pending:
        yield collate(pending)


def collate(items):
    width = max(len(ex["features"]["mask"]) for ex in items)
    result = []
    for ex in items:
        x = ex["features"]
        pad = width - len(x["mask"])
        result.append(
            dict(
                features=dict(
                    state=x["state"],
                    candidates=x["candidates"] + [None] * pad,
                    mask=x["mask"] + [False] * pad,
                ),
                label=ex["label"],
                value=ex["value"],
            )
        )
    return result
