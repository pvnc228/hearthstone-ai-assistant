"""Dump the HDT targeted-play rows that firestone_calibrate mines requirements from.

Usage: python scratch/hdt_targeted_plays_dump.py <repo root> <out.pickle>
Rows: (card id, source card type, game, [(target error, error param, target features)]).
Runs the normal calibration with mine_requirements wrapped; writes nothing into the repo.
"""
import pickle, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from src.parser import firestone_calibrate as fc

captured = []
orig = fc.mine_requirements


def mine(plays):
    captured.extend(plays)
    return orig(plays)


fc.mine_requirements = mine
fc.calibrate(fc.DEFAULT_REPLAY_DIR)
Path(sys.argv[2]).write_bytes(pickle.dumps(captured))
print('rows', len(captured))
