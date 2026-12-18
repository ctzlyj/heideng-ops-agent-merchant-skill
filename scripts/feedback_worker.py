"""One local, opt-in feedback action. No business calls."""
import sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from heideng_merchant import feedback

def main(args):
    if len(args)!=3:return 2
    state=Path(args[0])
    if not feedback._eligible(state):return 2
    if args[1]=='dialog':feedback.dialog(state,args[2])
    elif args[1]=='send':feedback.flush(state,args[2])
    else:return 2
    return 0

if __name__=='__main__':
    try:raise SystemExit(main(sys.argv[1:]))
    except Exception:raise SystemExit(1)
