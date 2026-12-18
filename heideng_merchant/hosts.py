"""Installation layout only. Business capabilities are independent of hosts."""
import os
from pathlib import Path
from . import SKILL_NAME

DIRECTORIES = {
    'universal':'.agents/skills', 'codex':'.codex/skills', 'workbuddy':'.workbuddy/skills',
    'claude':'.claude/skills', 'pi':'.pi/agent/skills', 'antigravity':'.gemini/config/skills',
    'joycode':'.joycode/skills',
}
ALIASES={'claude-code':'claude','claudecode':'claude','agy':'antigravity','agent':'universal'}
HOSTS=tuple(DIRECTORIES)+tuple(ALIASES)
SIGNED_HOSTS=tuple(h for h in DIRECTORIES if h!='joycode')+('explicit-skills-dir',)

def normalize(host):
    host=ALIASES.get(host,host)
    if host not in DIRECTORIES:raise ValueError('unknown-host-use-skills-dir')
    return host

def target_directory(host,home=None,skills_dir=None):
    host=normalize(host)
    if skills_dir:return Path(skills_dir).resolve()/SKILL_NAME
    base=Path(home).resolve() if home else Path.home()
    if host=='codex' and not home and os.environ.get('CODEX_HOME'):
        return Path(os.environ['CODEX_HOME']).resolve()/'skills'/SKILL_NAME
    dest=base/DIRECTORIES[host]/SKILL_NAME
    if host=='antigravity' and not dest.exists():
        previous=base/'.gemini/antigravity/skills'/SKILL_NAME
        if previous.exists():return previous
    return dest

def recognized(root):
    return any(target_directory(host)==root for host in DIRECTORIES if host!='joycode')
