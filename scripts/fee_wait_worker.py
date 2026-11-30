"""Detached, expiring local fee confirmation page."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from heideng_merchant.fee_wait import serve


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--request-id',required=True)
    args = parser.parse_args()
    proof = sys.stdin.buffer.readline(128).decode('ascii').strip()
    if proof:
        serve(args.state,args.request_id,proof)
