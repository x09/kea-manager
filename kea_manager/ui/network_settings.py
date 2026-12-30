"""Scope-aware settings form, shared by service, subnet and shared network."""
import tkinter as tk
from tkinter import ttk, messagebox
from ..model import network_settings as model


class NetworkSettingsDialog(tk.Toplevel):
    def __init__(self, master, cfg, target):
        super().__init__(master)
        self.title(_('Расширенные настройки сети'))
        self.transient(master)
        self.cfg, self.target = cfg, target
        self.result = False
        self.vars = {}
        scope, parents = model.context(cfg, target)
        ttk.Label(self, text=_('Пустое поле: наследовать; на уровне службы — использовать значение Kea.'),
                  wraplength=760, padding=8).pack(fill='x')
        book = ttk.Notebook(self)
        book.pack(fill='both', expand=True, padx=8)
        tabs = {}
        for name in (_('Аренда и таймеры'), _('Аллокаторы'), _('Relay и резервирования')):
            frame = ttk.Frame(book, padding=8)
            book.add(frame, text=name)
            tabs[name] = (frame, 0)
        for key, kind in model.fields(cfg.family, scope).items():
            tab = (_('Аллокаторы') if key in ('allocator', 'pd-allocator', 'adaptive-lease-time-threshold')
                   else _('Аренда и таймеры') if key in model.TIMERS + model.PREFERRED + ('calculate-tee-times', 't1-percent', 't2-percent')
                   else _('Relay и резервирования'))
            frame, row = tabs[tab]
            tabs[tab] = frame, row + 1
            value = target.get(key)
            var = tk.StringVar(value=self.format_value(value, kind))
            self.vars[key] = var
            ttk.Label(frame, text=key).grid(row=row, column=0, sticky='w', padx=4, pady=4)
            if kind == 'bool' or isinstance(kind, tuple):
                choices = ('', 'true', 'false') if kind == 'bool' else ('',) + kind
                widget = ttk.Combobox(frame, textvariable=var, values=choices, state='readonly', width=24)
            else:
                widget = ttk.Entry(frame, textvariable=var, width=30)
            widget.grid(row=row, column=1, sticky='ew', padx=4, pady=4)
            inherited, source = model.inherited(key, parents, cfg.family)
            hint = self.format_value(inherited, kind)
            ttk.Label(frame, text=(hint + ' — ' if hint else '') + source,
                      wraplength=260).grid(row=row, column=2, sticky='w', padx=6)
            frame.columnconfigure(1, weight=1)
        ttk.Label(self, text=_('T1/T2: явные и унаследованные таймеры имеют приоритет над процентами.\n'
                              'Адаптивная аренда: порог (0; 1), 1 — выключено; требуется FLQ и min-valid-lifetime < valid-lifetime.\n'
                              'IPv6: адаптация относится к PD. FLQ не подходит для общей БД аренд нескольких серверов.\n'
                              'Глобальные резервирования действуют при reservations-global=true в выбранной подсети.'),
                  wraplength=800, padding=8).pack(fill='x')
        ttk.Label(self, text=_('SFLQ (shared-flq) в Kea 3.2.1 — экспериментальный; не поддерживается для production.'),
                  wraplength=800, padding=(8, 0)).pack(fill='x')
        buttons = ttk.Frame(self, padding=8)
        buttons.pack(fill='x')
        ttk.Button(buttons, text=_('Отмена'), command=self.destroy).pack(side='right')
        ttk.Button(buttons, text=_('Применить'), command=self.apply).pack(side='right', padx=6)
        self.bind('<Escape>', lambda e: self.destroy())
        self.update_idletasks()
        self.wait_visibility()
        self.grab_set()

    @staticmethod
    def format_value(value, kind):
        if value is None:
            return ''
        if kind == 'bool':
            return str(value).lower()
        if kind == 'relay':
            return ', '.join(value.get('ip-addresses', []))
        if kind == 'identifiers':
            return ', '.join(value)
        return str(value)

    def apply(self):
        try:
            warnings = model.apply_settings(self.cfg, self.target, {key: var.get() for key, var in self.vars.items()})
        except ValueError as exc:
            messagebox.showerror(_('Ошибка'), str(exc), parent=self)
            return
        if warnings:
            messagebox.showwarning(_('Предупреждение'), '\n'.join(warnings), parent=self)
        self.result = True
        self.destroy()


class SharedNetworkPanel(ttk.Frame):
    def __init__(self, master, cfg, network, on_change):
        super().__init__(master, padding=12)
        ttk.Label(self, text=_('Общая сеть: {}').format(network['name']), font=('TkDefaultFont', 13, 'bold')).pack(anchor='w')
        ttk.Label(self, text=_('Параметры наследуются подсетями этой общей сети.'), padding=8).pack(anchor='w')
        def edit():
            dialog = NetworkSettingsDialog(self, cfg, network)
            self.wait_window(dialog)
            if dialog.result:
                on_change()
        ttk.Button(self, text=_('Расширенные настройки…'), command=edit).pack(anchor='w')
