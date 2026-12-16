import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from src.parser.lab_dataset import (
    action_id,
    encode,
    examples,
    features,
    lines,
    manifest,
    plan_at,
    read,
    reward,
    sha,
    verify,
)
from src.llm.next_action_contract import build_next_action_prompt


class LabTests(unittest.TestCase):
    def test_rewards(self):
        self.assertEqual([reward(w, p) for w in [None, 2, 3] for p in (2, 3)], [0, 0, 1, -1, -1, 1])


@unittest.skipUnless(os.getenv("LAB_FIXTURE"), "requires a small two-seat Lab export")
class LabExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "export"
        shutil.copytree(os.environ["LAB_FIXTURE"], self.root)
        self.plan = Path(tmp.name) / "plan.json"
        shutil.copyfile(self.root / "plan.json", self.plan)
        self.batch = self.root / "00000"

    def test_recover(self):
        found = set()
        for i, job in enumerate(plan_at(self.plan)["jobs"]):
            batch = self.root / f"{i:05}"
            games = list(lines(batch / "games.jsonl"))
            for row in lines(batch / "trajectories.jsonl"):
                x, label, keys = features(row)
                self.assertEqual(keys[label], games[row["Game"]]["Match"]["Actions"][row["Index"]])
                self.assertEqual(x["mask"], [True] * len(keys))
                self.assertEqual(len(set(c["description"] for c in x["candidates"])), len(keys))
                self.assertIn(f"[{label}]", build_next_action_prompt(x["state"], x["candidates"]))
                chosen = x["candidates"][label]
                if chosen["target"]:
                    found.add("target")
                if chosen["position"]:
                    found.add("position")
                found.add(chosen["type"])
        self.assertTrue({"target", "position", "CHOOSE", "END_TURN"} <= found)

    def test_permutation_and_hidden_fields(self):
        row = next(lines(self.batch / "trajectories.jsonl"))
        expected = features(row)[:2]
        row.update(Seed=999, Result="loss", After={}, OpponentDeck="other")
        row["Observation"].update(OpponentHand=["secret"], OpponentSecrets=["hidden"])
        row["Legal"].reverse()
        for c in row["Observation"]["FriendlyHand"]:
            c["EntityId"] += 500
        for i, a in enumerate(row["Legal"]):
            a["Ordinal"] = i
            if a["SourceEntityId"]:
                a["SourceEntityId"] += 500
            chosen = a["ActionId"] == row["Chosen"]
            a["ActionId"] = action_id(a)
            if chosen:
                row["Chosen"] = a["ActionId"]
        self.assertEqual(features(row)[:2], expected)

    def test_wrong_legal_label_even_with_new_checksum(self):
        path = self.batch / "trajectories.jsonl"
        rows = list(lines(path))
        row = next(r for r in rows if len(r["Legal"]) > 1)
        row["Chosen"] = next(a["ActionId"] for a in row["Legal"] if a["ActionId"] != row["Chosen"])
        path.write_text("".join(encode(r) + "\n" for r in rows), encoding="utf-8")
        (self.batch / "manifest.json").write_text(
            encode(manifest(self.batch, sha(self.plan), 0)), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "sequence"):
            next(examples(self.root, self.plan))

    def test_corruption_in_last_batch_blocks_first_row(self):
        last = sorted(self.root.glob("0*"))[-1]
        with (last / "trajectories.jsonl").open("ab") as f:
            f.write(b"broken\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            next(examples(self.root, self.plan))

    def test_missing_file(self):
        (self.batch / "metrics.json").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            verify(self.root, self.plan, partial=True)

    def test_group_overlap(self):
        data = read(self.plan)
        data["jobs"].append(copy.deepcopy(data["jobs"][0]))
        data["jobs"][-1]["split"] = "test"
        self.plan.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate seed"):
            plan_at(self.plan)

    def test_padding_and_policy_filter(self):
        from src.parser.lab_dataset import batches

        batch = next(batches(self.root, self.plan, "train", "basic-aggro", 16))
        self.assertEqual(len(batch), 16)
        self.assertEqual(len({len(x["features"]["mask"]) for x in batch}), 1)
        for x in batch:
            self.assertEqual(set(x), {"features", "label", "value"})
            self.assertTrue(x["features"]["mask"][x["label"]])
            self.assertEqual(x["features"]["mask"], [c is not None for c in x["features"]["candidates"]])

    def test_wrong_first_side(self):
        path = self.batch / "games.jsonl"
        games = list(lines(path))
        game = games[0]["Match"]
        game["FirstSide"] = "B" if game["FirstSide"] == "A" else "A"
        path.write_text("".join(encode(g) + "\n" for g in games), encoding="utf-8")
        (self.batch / "manifest.json").write_text(
            encode(manifest(self.batch, sha(self.plan), 0)), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "opening side"):
            verify(self.root, self.plan)
