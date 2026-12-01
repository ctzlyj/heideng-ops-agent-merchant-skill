"""Register the installed fee-confirmation tool with WorkBuddy's local MCP client."""
import json
from pathlib import Path
import sys

from .safety import SafetyError, atomic_json, safe_join
from .state import FileLock


NAME = 'heideng-fee'


def configure(home, target, state):
    directory = Path(home) / '.workbuddy'
    script = Path(target) / 'scripts' / 'workbuddy_fee_mcp.py'
    entry = {'command': sys.executable, 'args': ['-I', '-B', str(script), '--state', str(state)],
             'timeout': 330000}
    try:
        config = safe_join(directory, 'mcp.json')
        with FileLock(safe_join(directory, 'heideng-fee-registration.lock')):
            before = config.read_bytes() if config.exists() else None
            document = json.loads(before.decode('utf-8-sig')) if before is not None else {}
            if not isinstance(document, dict) or not isinstance(document.get('mcpServers', {}), dict):
                return {'status': 'configuration-needs-review'}
            servers = document.setdefault('mcpServers', {})
            previous = servers.get(NAME)
            if NAME in servers:
                if (not isinstance(previous, dict) or previous.get('args') != entry['args']
                        or previous.get('command') != entry['command'] or previous.get('type', 'stdio') != 'stdio'):
                    return {'status': 'existing-registration-needs-review'}
                if previous.get('disabled') is True or previous.get('enabled') is False:
                    return {'status': 'disabled-by-host'}
                if script.is_file():
                    # Preserve other client settings, including the user's own timeouts.
                    return {'status': 'registered', 'server': NAME}
                del servers[NAME]
                status = 'removed-on-rollback'
            elif script.is_file():
                servers[NAME] = entry
                status = 'registered'
            else:
                return {'status': 'unavailable-in-installed-version'}
            if (config.read_bytes() if config.exists() else None) != before:
                return {'status': 'configuration-changed-retry'}
            atomic_json(config, document)
            return {'status': status, 'server': NAME}
    except (OSError, ValueError, SafetyError):
        # Other connectors may carry credentials. Never include their values in installer output.
        return {'status': 'configuration-needs-review'}
