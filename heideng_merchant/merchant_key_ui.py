"""Masked merchant input only on approved image execution; no business scheduler."""
from __future__ import annotations
import json, os
from pathlib import Path
from .safety import SafetyError
from .state import merchant_home
from .merchant_key_store import read_key, store_key


def _prompt_native_window(timeout=300, on_visible=None, *, beta=False):
    import tkinter as tk
    from tkinter import font, ttk

    root = tk.Tk()
    try:
        root.withdraw()
        root.title('黑灯商家内测 · 资格验证' if beta else '黑灯生图 · 安全输入')
        root.resizable(False, False)
        background = '#f6f8fc'
        root.configure(background=background)
        body_font = font.nametofont('TkDefaultFont', root=root)
        title_font = body_font.copy()
        title_font.configure(size=17, weight='bold')
        frame = tk.Frame(root, background=background, padx=26, pady=23)
        frame.pack(fill='both', expand=True)
        tk.Label(frame, text='验证内测资格' if beta else '输入生图密钥', font=title_font, background=background,
                 foreground='#18243a').pack(anchor='w')
        tk.Label(frame, text='请输入运营方分配给本商家的 LTS4AI 专用 Key。' if beta else '用你的 LTS4AI Key 继续已确认的商品生图。',
                 background=background, foreground='#44516a').pack(anchor='w', pady=(8, 18))
        tk.Label(frame, text='LTS4AI API Key', background=background, foreground='#18243a').pack(anchor='w')
        entry = ttk.Entry(frame, width=44, show='●')
        entry.pack(fill='x', ipady=5, pady=(6, 2))
        error = tk.StringVar(root)
        tk.Label(frame, textvariable=error, background=background, foreground='#a22929').pack(anchor='w')
        tk.Label(frame, text='提交后，Key 将保存到本机系统安全存储。',
                 background=background, foreground='#44516a').pack(anchor='w', pady=(4, 16))
        result = (None, False)

        def cancel(_event=None):
            entry.delete(0, tk.END)
            root.quit()

        def submit(_event=None):
            nonlocal result
            candidate = entry.get().strip()
            if not candidate or len(candidate.encode('utf-8')) > 8192:
                error.set('请输入有效的 LTS4AI Key。')
                entry.focus_set()
                return
            result = (candidate, True)
            cancel()

        buttons = tk.Frame(frame, background=background)
        buttons.pack(fill='x')
        ttk.Button(buttons, text='验证资格' if beta else '继续生图', command=submit).pack(side='right')
        ttk.Button(buttons, text='取消', command=cancel).pack(side='right', padx=(0, 8))
        root.bind('<Return>', submit)
        root.bind('<Escape>', cancel)
        root.protocol('WM_DELETE_WINDOW', cancel)
        root.update_idletasks()
        x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
        y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 2)
        root.geometry(f'+{x}+{y}')
        root.attributes('-topmost', True)
        root.deiconify()
        root.lift()
        root.after_idle(entry.focus_force)
        root.after(1800, lambda: root.attributes('-topmost', False))
        root.after(int(timeout * 1000), cancel)
        root.update_idletasks()
        if on_visible:
            on_visible()
        root.mainloop()
        return result
    finally:
        root.destroy()


def prompt_key(state=None):
    state = Path(state or merchant_home())
    def visible():
        print(json.dumps({'status':'awaiting_key_input', 'inputSurface':'native-window',
                          'businessExecuted':False}), flush=True)

    try:
        if os.name == 'nt':
            from .win_key_dialog import prompt_windows
            value, remember = prompt_windows(on_visible=visible)
        else:
            value, remember = _prompt_native_window(on_visible=visible)
    except Exception:
        # Never echo an input exception or ask for a secret over a less private channel.
        raise SafetyError('无法显示桌面原生密码窗口，本次生图暂停。禁止网页输入或在对话里发送密钥。') from None
    if value and remember:
        try:store_key(state,value.strip())
        except SafetyError:
            print(json.dumps({'notice':'merchant-secure-storage-unavailable','keyUsage':'this-process-only','nextAction':'系统安全存储不可用；本次仍仅在进程内使用，不保存明文。'},ensure_ascii=False))
    return value


def setup_key(state, *, interactive):
    """Check local persistence only. Never call the model or a shop during setup."""
    from .state import FileLock
    def receipt(status,configured=False):
        return dict(status=status,configured=configured,verifiedOnline=False,
                    businessExecuted=False,paidCalls=False)

    with FileLock(Path(state)/'key-setup.lock'):
        if read_key(state):
            return receipt('already-configured',True)
        if not interactive:
            return receipt('not-configured')
        value=prompt_key(state)
        if not value:
            return receipt('cancelled')
        if read_key(state)!=value.strip():
            return receipt('secure-storage-unavailable')
        return receipt('configured',True)


def with_key(action, *, state=None, preflight=None):
    state=Path(state or merchant_home())
    if preflight:preflight()  # No key prompt if interpreter/dependencies/bridge not usable.
    name='HEIDENG_MERCHANT_LTS4AI_API_KEY';previous=os.environ.get(name)
    try:value=previous or read_key(state)
    except SafetyError:value=None  # User can replace a no-longer-accessible OS secret via masked input.
    if not value:value=prompt_key(state)
    if value is None or not value.strip():
        print(json.dumps({'status':'cancelled','businessExecuted':False}));return 2
    try:
        os.environ[name]=value.strip()
        return action()
    finally:
        if previous is None:os.environ.pop(name,None)
        else:os.environ[name]=previous
        value=None
