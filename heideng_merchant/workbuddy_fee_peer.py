"""Recognize a registered local WorkBuddy stdio launcher. Unverified hosts cannot issue a form decision."""
import ctypes
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys


def _windows_args(command):
    from ctypes import wintypes
    shell = ctypes.WinDLL('shell32')
    kernel = ctypes.WinDLL('kernel32')
    nargs = ctypes.c_int()
    shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    address = shell.CommandLineToArgvW(command,ctypes.byref(nargs))
    if not address:
        return []
    try:
        return list(address[:nargs.value])
    finally:
        kernel.LocalFree(address)


def _possible_windows_launcher():
    """Cheap negative filter before launching signature verification. Never establishes trust."""
    from ctypes import wintypes
    class Entry(ctypes.Structure):
        _fields_ = [('size',wintypes.DWORD),('usage',wintypes.DWORD),('pid',wintypes.DWORD),
                    ('heap',ctypes.c_size_t),('module',wintypes.DWORD),('threads',wintypes.DWORD),
                    ('parent',wintypes.DWORD),('priority',wintypes.LONG),('flags',wintypes.DWORD),
                    ('name',wintypes.WCHAR*260)]
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD,wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = (wintypes.HANDLE,ctypes.POINTER(Entry))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateToolhelp32Snapshot(2,0)
    if handle == wintypes.HANDLE(-1).value:
        return False
    parents = {}
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(handle,ctypes.byref(entry))
        while more:
            parents[entry.pid] = (entry.name.casefold(), entry.parent)
            more = kernel.Process32NextW(handle,ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    name, parent = parents.get(os.getppid(),('',0))
    if name in ('python.exe','pythonw.exe'):
        name, parent = parents.get(parent,('',0))
    if name == 'node.exe':
        name, _ = parents.get(parent,('',0))
    return name == 'workbuddy.exe'


def _windows_parents():
    # Fetch only the short, direct launch chain. Command lines stay in memory for entrypoint comparison.
    system_dir = ctypes.create_unicode_buffer(32768)
    if not ctypes.WinDLL('kernel32').GetSystemDirectoryW(system_dir,len(system_dir)):
        return []
    powershell = Path(system_dir.value)/'WindowsPowerShell/v1.0/powershell.exe'
    script = r'''
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $env:PSModulePath = Join-Path $PSHOME 'Modules'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $rows = @()
    $child = Get-CimInstance Win32_Process -Filter 'ProcessId=SERVER_PID'
    for ($i=0; $i -lt 5 -and $child.ParentProcessId; $i++) {
        $parent = Get-CimInstance Win32_Process -Filter ("ProcessId=" + [int]$child.ParentProcessId)
        if (!$parent -or !$parent.ExecutablePath -or $parent.CreationDate -gt $child.CreationDate) { break }
        $file = $parent.ExecutablePath
        $vendor = $false
        if ($parent.Name -ieq 'WorkBuddy.exe') {
            $sig = Get-AuthenticodeSignature -LiteralPath $file
            $vendor = $sig.Status -eq 'Valid' -and $sig.SignerCertificate.GetNameInfo('SimpleName',$false) -eq 'Tencent Technology (Shenzhen) Company Limited' -and (Get-Item -LiteralPath $file).VersionInfo.ProductName -eq 'WorkBuddy'
        }
        $rows += @{ image=$file; command=$parent.CommandLine; vendor=$vendor }
        if ($vendor -and $parent.CommandLine -notmatch '\.(?:cjs|mjs|js)(?:\s|"|$)') { break }
        if ($parent.Name -notin 'WorkBuddy.exe','python.exe','pythonw.exe','node.exe') { break }
        $child = $parent
    }
    ConvertTo-Json -InputObject $rows -Compress
    '''.replace('SERVER_PID',str(os.getpid()))
    result = subprocess.run([str(powershell),'-NoProfile','-NonInteractive','-Command',script],
                            capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        return []
    return [(Path(row['image']),_windows_args(row['command'] or ''),row['vendor'] is True)
            for row in json.loads(result.stdout.decode('utf-8-sig'))]


def _windows_host(records, launch, home):
    rows = list(records)
    # Windows venv python.exe can be a forwarding executable. Allow only this exact connector invocation.
    if rows and rows[0][0] == Path(sys.executable) and rows[0][1][1:] == launch:
        rows.pop(0)
    for i,(image,argv,signed) in enumerate(rows[:3]):
        args = argv[1:]
        if not argv or any(arg in ('-e','--eval','-p','--print','--import')
                           or arg.startswith(('--eval=','--import=','--require=','--app=')) for arg in args):
            return False
        scripts = [Path(arg) for arg in args if arg.lower().endswith(('.js','.cjs','.mjs'))]
        if signed:
            if image.name.lower() != 'workbuddy.exe':
                return False
            if scripts:
                official = image.parent/'resources/app.asar/main'
                if len(scripts) != 1 or scripts[0] not in (official/'sidecar-entry.js',official/'daemon-app-server-entry.js'):
                    return False
                # A desktop-owned daemon is launched by the same verified desktop binary.
                return i+1 < len(rows) and rows[i+1][0] == image and rows[i+1][2]
            return all(arg in ('--autostart','--auto-launch','--hidden','--start-minimized') for arg in args)
        # An official bundled JS worker may start the connector via its signed desktop parent.
        if (image.name.lower() != 'node.exe' or not image.is_relative_to(home/'.workbuddy/binaries/node/versions')
                or i+1 >= len(rows) or not rows[i+1][2] or not scripts):
            return False
        resources = rows[i+1][0].parent/'resources'
        if not all(path.is_absolute() and '..' not in path.parts and path.is_relative_to(resources) for path in scripts):
            return False
        if not all(arg in ('-r','--require') or arg.startswith('--disable-warning=') or Path(arg) in scripts for arg in args):
            return False
    return False


def _mac_host():
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib')
    buf = ctypes.create_string_buffer(4096)
    if libproc.proc_pidpath(os.getppid(),buf,len(buf)) <= 0:
        return False
    image = Path(os.fsdecode(buf.value)).resolve()
    apps = (Path('/Applications/WorkBuddy.app'),Path.home()/'Applications/WorkBuddy.app')
    bundle = next((path for path in apps if image.is_relative_to(path/'Contents')),None)
    if not bundle:
        return False
    info = plistlib.loads((bundle/'Contents/Info.plist').read_bytes())
    if info.get('CFBundleExecutable') != 'WorkBuddy':
        return False
    # Require the application itself or its signed Electron helper, not a shell or arbitrary package binary.
    if image != bundle/'Contents/MacOS/WorkBuddy':
        relative = image.relative_to(bundle/'Contents')
        if (len(relative.parts) != 5 or relative.parts[0] != 'Frameworks' or relative.parts[2:4] != ('Contents','MacOS')
                or not relative.parts[1].startswith('WorkBuddy Helper') or relative.parts[1] != image.name+'.app'):
            return False
    requirement = 'anchor apple generic and (certificate leaf[subject.O] = "Tencent Technology (Shanghai) Company Limited" or certificate leaf[subject.O] = "Tencent Technology (Shenzhen) Company Limited")'
    checked = subprocess.run(['/usr/bin/codesign','--verify','-R',requirement,str(image)],
                             capture_output=True,timeout=10)
    if checked.returncode:
        return False
    # Electron can also be run as a general JS interpreter. A desktop helper's parent must be the app.
    # Inspect the argument vector from the kernel, including paths containing spaces.
    mib = (ctypes.c_int * 3)(1,49,os.getppid())  # CTL_KERN, KERN_PROCARGS2
    libc = ctypes.CDLL(None)
    size = ctypes.c_size_t()
    if libc.sysctl(mib,3,None,ctypes.byref(size),None,0) or not 4 < size.value <= 2 ** 20:
        return False
    raw = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib,3,raw,ctypes.byref(size),None,0):
        return False
    count = int.from_bytes(raw.raw[:4],sys.byteorder)
    _, separator, arguments = raw.raw[4:size.value].partition(b'\0')
    if not separator or count < 1:
        return False
    argv = [os.fsdecode(s) for s in arguments.lstrip(b'\0').split(b'\0')[:count]]
    if len(argv) != count:
        return False
    scripts = [Path(arg) for arg in argv[1:] if arg.lower().endswith(('.js','.cjs','.mjs'))]
    official = bundle/'Contents/Resources/app.asar/main'
    if any(path not in (official/'sidecar-entry.js',official/'daemon-app-server-entry.js') for path in scripts):
        return False
    if any(arg.split('=')[0] in ('-e','--eval','-p','--print','-r','--require','--import','--app') for arg in argv[1:]):
        return False
    parent = subprocess.run(['/bin/ps','-p',str(os.getppid()),'-o','ppid='],
                            capture_output=True,timeout=2,check=True)
    grandparent = int(parent.stdout.strip())
    if libproc.proc_pidpath(grandparent,buf,len(buf)) <= 0:
        return False
    owner = Path(os.fsdecode(buf.value)).resolve()
    return owner == bundle/'Contents/MacOS/WorkBuddy' or (
        image == bundle/'Contents/MacOS/WorkBuddy' and owner in (Path('/sbin/launchd'),Path('/usr/libexec/launchd')))


def trusted_launcher(package, state):
    try:
        package, state = Path(package).resolve(), Path(state).resolve()
        if package.parts[-3:] != ('.workbuddy','skills','heideng-ops-agent-merchant'):
            return False
        directory = package.parents[1]
        install = json.loads((package/'.merchant-install.json').read_bytes())
        if Path(install['stateRoot']).resolve() != state:
            return False
        settings = json.loads((directory/'mcp.json').read_bytes())
        entry = settings['mcpServers']['heideng-fee']
        launch = ['-I','-B',str(package/'scripts/workbuddy_fee_mcp.py'),'--state',str(state)]
        if (entry.get('disabled') is True or entry.get('enabled') is False or entry.get('args') != launch
                or not Path(entry['command']).samefile(sys.executable)):
            return False
        if os.name == 'nt':
            return _possible_windows_launcher() and _windows_host(_windows_parents(),launch,directory.parent)
        if sys.platform == 'darwin':
            return _mac_host()
    except (AttributeError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        pass
    return False
