"""Editors for IPv6 PD pools and paired reservation exclusions."""
import tkinter as tk
from tkinter import ttk, messagebox
from itertools import zip_longest
from ..model import prefix_delegation as pd
from ..model import network_settings


class PdPoolsPanel(ttk.Frame):
    def __init__(self, master, cfg, subnet, on_change):
        super().__init__(master, padding=12)
        self.cfg, self.subnet, self.on_change = cfg, subnet, on_change
        ttk.Label(self, text=_('Пулы делегирования IPv6-префиксов (PD)'),
                  font=('TkDefaultFont', 13, 'bold')).pack(anchor='w')
        ttk.Label(self, text=_('PD-префиксы могут находиться вне клиентской подсети. Пересечения внутри одной подсети запрещены.'),
                  wraplength=850).pack(anchor='w', pady=8)
        self.info = ttk.Label(self)
        self.info.pack(anchor='w', pady=4)
        self.error_label = ttk.Label(self, foreground='#a02020', wraplength=850)
        self.error_label.pack(anchor='w', pady=4)
        columns = ('prefix', 'delegated', 'count', 'excluded', 'class')
        self.tree = ttk.Treeview(self, columns=columns, show='headings', height=12)
        for key, label, width in zip(columns,
                (_('Префикс пула'), _('Выдаваемая длина'), _('Число префиксов'), _('Исключение'), _('Класс клиентов')),
                (230, 140, 140, 230, 150)):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=80)
        scroll = ttk.Scrollbar(self, orient='horizontal', command=self.tree.xview)
        self.tree.configure(xscrollcommand=scroll.set)
        self.tree.pack(fill='both', expand=True)
        scroll.pack(fill='x')
        self.tree.bind('<Double-1>', lambda e: self._edit())
        buttons = ttk.Frame(self)
        buttons.pack(fill='x', pady=8)
        self.buttons = []
        for label, callback in ((_('Добавить…'), self._add), (_('Изменить…'), self._edit), (_('Удалить'), self._delete)):
            button = ttk.Button(buttons, text=label, command=callback)
            button.pack(side='left', padx=4)
            self.buttons.append(button)
        self.reset_button = ttk.Button(buttons, text=_('Сбросить некорректный список…'), command=self._reset_invalid)
        self.refresh()

    def refresh(self):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        scope, parents = network_settings.context(self.cfg, self.subnet)
        allocator = network_settings.effective(self.subnet, parents, 6)['pd-allocator']
        self.info.configure(text=f"{self.subnet['subnet']} (id {self.subnet['id']}) — pd-allocator: {allocator}")
        pools = self.subnet.get('pd-pools', [])
        invalid_list = not isinstance(pools, list)
        for button in self.buttons:
            button.configure(state='disabled' if invalid_list else 'normal')
        self.reset_button.pack_forget()
        if invalid_list:
            self.error_label.configure(text=_('pd-pools должен быть массивом'))
            self.reset_button.pack(side='left', padx=4)
            return
        errors = []
        for index, entry in enumerate(pools):
            try:
                net = pd.pool_network(entry)
                count = str(1 << (entry['delegated-len'] - net.prefixlen))
            except ValueError as exc:
                errors.append(_('PD-пул {}: {}').format(index + 1, exc))
                count = '?'
            if not isinstance(entry, dict):
                self.tree.insert('', 'end', iid=str(index), values=(_('Некорректный PD-пул'), '', '?', '', ''))
                continue
            try:
                classes = ', '.join(pd.pool_classes(entry))
            except ValueError:
                classes = '?'
            excluded = (f"{entry.get('excluded-prefix', '?')}/{entry.get('excluded-prefix-len', '?')}"
                        if entry.get('excluded-prefix-len') else '')
            self.tree.insert('', 'end', iid=str(index), values=(
                f"{entry.get('prefix', '?')}/{entry.get('prefix-len', '?')}",
                f"/{entry.get('delegated-len', '?')}", count, excluded, classes))
        self.error_label.configure(text='\n'.join(errors[:3]) + (
            '\n' + _('Исправьте или удалите некорректные строки. Сохранение заблокировано.') if errors else ''))
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])

    def _selected(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else None

    def _add(self):
        self._show_dialog(None)

    def _edit(self):
        index = self._selected()
        if index is not None:
            self._show_dialog(index)

    def _show_dialog(self, index):
        if not isinstance(self.subnet.get('pd-pools', []), list):
            return
        dialog = PdPoolDialog(self, self.cfg, self.subnet, index)
        self.wait_window(dialog)
        if dialog.result is not None:
            try:
                pd.edit_pool(self.cfg, self.subnet, dialog.result, index)
            except ValueError as exc:
                messagebox.showerror(_('Ошибка'), str(exc), parent=self)
                return
            self.refresh()
            self.on_change()

    def _delete(self):
        index = self._selected()
        if index is not None and messagebox.askyesno(_('Подтверждение'), _('Удалить выбранный PD-пул из конфигурации?'), parent=self):
            pd.remove_pool(self.cfg, self.subnet, index)
            self.refresh()
            self.on_change()

    def _reset_invalid(self):
        if isinstance(self.subnet.get('pd-pools', []), list):
            return
        if messagebox.askyesno(_('Подтверждение'),
                               _('Удалить некорректное значение pd-pools? Затем можно добавить пулы заново.'), parent=self):
            self.subnet.pop('pd-pools', None)
            self.refresh()
            self.on_change()


class PdPoolDialog(tk.Toplevel):
    def __init__(self, master, cfg, subnet, index=None):
        super().__init__(master)
        self.title(_('PD-пул IPv6'))
        self.transient(master)
        self.cfg, self.subnet, self.index = cfg, subnet, index
        self.result = None
        self.vars = {}
        initial = subnet.get('pd-pools', [])[index] if index is not None else {}
        if not isinstance(initial, dict):
            initial = {}
        labels = (_('Префикс пула (IPv6-адрес):'), 'prefix-len', 'delegated-len',
                  'excluded-prefix', 'excluded-prefix-len', _('Классы клиентов (через запятую):'))
        for row, (key, label) in enumerate(zip(pd.POOL_KEYS, labels)):
            ttk.Label(self, text=label).grid(row=row, column=0, sticky='w', padx=8, pady=6)
            value = initial.get(key, '')
            if key == 'client-classes':
                try:
                    value = ', '.join(pd.pool_classes(initial))
                except ValueError:
                    # Show both formats for explicit repair of imported conflicts.
                    candidates = initial.get('client-classes', [])
                    candidates = candidates if isinstance(candidates, list) else []
                    candidates = candidates + [initial.get('client-class')]
                    value = ', '.join(dict.fromkeys(x for x in candidates if isinstance(x, str) and x.strip()))
            if key.startswith('excluded-') and not initial.get('excluded-prefix-len'):
                value = ''
            self.vars[key] = tk.StringVar(value=str(value))
            ttk.Entry(self, textvariable=self.vars[key], width=45).grid(row=row, column=1, padx=8, pady=6)
        ttk.Label(self, text=_('1 ≤ prefix-len ≤ delegated-len ≤ 128.\n'
                              'Исключение — более узкий префикс внутри первого выдаваемого префикса.\n'
                              'Оставьте оба поля excluded-* пустыми, чтобы отключить исключение.'),
                  wraplength=620).grid(row=6, column=0, columnspan=2, padx=8, pady=8)
        buttons = ttk.Frame(self)
        buttons.grid(row=7, column=0, columnspan=2, sticky='e', padx=8, pady=8)
        ttk.Button(buttons, text=_('Отмена'), command=self.destroy).pack(side='right')
        ttk.Button(buttons, text='OK', command=self._ok).pack(side='right', padx=6)
        self.bind('<Escape>', lambda e: self.destroy())
        self.bind('<Return>', lambda e: self._ok())
        self.wait_visibility()
        self.grab_set()

    def _ok(self):
        values = {key: var.get().strip() for key, var in self.vars.items()}
        try:
            for key in ('prefix-len', 'delegated-len', 'excluded-prefix-len'):
                raw = values[key]
                if not raw and key == 'excluded-prefix-len':
                    values[key] = None
                else:
                    try:
                        values[key] = int(raw)
                    except ValueError:
                        raise ValueError(_('{}: требуется целое число').format(key)) from None
            values['excluded-prefix'] = values['excluded-prefix'] or None
            raw_classes = values['client-classes']
            values['client-classes'] = [x.strip() for x in raw_classes.split(',')] if raw_classes else []
            pd.edit_pool(self.cfg, self.subnet, values, self.index, commit=False)
        except ValueError as exc:
            messagebox.showerror(_('Ошибка'), str(exc), parent=self)
            return
        self.result = values
        self.destroy()


class PrefixPairDialog(tk.Toplevel):
    def __init__(self, master, prefix='', excluded=''):
        super().__init__(master)
        self.title(_('Резервирование IPv6-префикса'))
        self.transient(master)
        self.result = None
        self.prefix = tk.StringVar(value=prefix)
        self.excluded = tk.StringVar(value=excluded)
        for row, (label, var) in enumerate(((_('Префикс CIDR:'), self.prefix), (_('Исключение CIDR (необязательно):'), self.excluded))):
            ttk.Label(self, text=label).grid(row=row, column=0, padx=8, pady=6)
            ttk.Entry(self, textvariable=var, width=45).grid(row=row, column=1, padx=8, pady=6)
        buttons = ttk.Frame(self)
        buttons.grid(row=2, column=0, columnspan=2, sticky='e', padx=8, pady=8)
        ttk.Button(buttons, text=_('Отмена'), command=self.destroy).pack(side='right')
        ttk.Button(buttons, text='OK', command=self._ok).pack(side='right', padx=6)
        self.bind('<Escape>', lambda e: self.destroy())
        self.wait_visibility()
        self.grab_set()

    def _ok(self):
        try:
            result = pd.reservation_fields([self.prefix.get().strip()], [self.excluded.get().strip()])
        except ValueError as exc:
            messagebox.showerror(_('Ошибка'), str(exc), parent=self)
            return
        self.result = (result['prefixes'][0], (result['excluded-prefixes'] or [''])[0])
        self.destroy()


class ReservedPrefixesDialog(tk.Toplevel):
    def __init__(self, master, prefixes, exclusions):
        super().__init__(master)
        self.title(_('Префиксы IPv6 и исключения'))
        self.transient(master)
        self.result = None
        self.rows = list(zip_longest(prefixes, exclusions, fillvalue=''))
        ttk.Label(self, text=_('Каждая строка: резервируемый префикс и его необязательное исключение.\n'
                              'Префикс не обязан входить в клиентскую подсеть или динамический PD-пул.'),
                  padding=8).pack(fill='x')
        self.tree = ttk.Treeview(self, columns=('prefix', 'excluded'), show='headings', height=8)
        self.tree.heading('prefix', text=_('Префикс'))
        self.tree.heading('excluded', text=_('Исключение'))
        for key in ('prefix', 'excluded'):
            self.tree.column(key, width=300)
        self.tree.pack(fill='both', expand=True, padx=8)
        self.tree.bind('<Double-1>', lambda e: self.edit())
        buttons = ttk.Frame(self, padding=8)
        buttons.pack(fill='x')
        for label, callback in ((_('Добавить…'), self.add), (_('Изменить…'), self.edit), (_('Удалить'), self.delete)):
            ttk.Button(buttons, text=label, command=callback).pack(side='left', padx=4)
        ttk.Button(buttons, text=_('Отмена'), command=self.destroy).pack(side='right')
        ttk.Button(buttons, text='OK', command=self._ok).pack(side='right', padx=4)
        self.bind('<Escape>', lambda e: self.destroy())
        self.refresh()
        self.wait_visibility()
        self.grab_set()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for i, row in enumerate(self.rows):
            self.tree.insert('', 'end', iid=str(i), values=row)

    def selected(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else None

    def add(self):
        self._edit(None)

    def edit(self):
        index = self.selected()
        if index is not None:
            self._edit(index)

    def _edit(self, index):
        dialog = PrefixPairDialog(self, *(self.rows[index] if index is not None else ('', '')))
        self.wait_window(dialog)
        self.grab_set()
        if dialog.result is not None:
            rows = self.rows.copy()
            if index is None:
                rows.append(dialog.result)
            else:
                rows[index] = dialog.result
            try:
                pd.reservation_fields([p for p, _ in rows], [x for _, x in rows])
            except ValueError as exc:
                messagebox.showerror(_('Ошибка'), str(exc), parent=self)
                return
            self.rows = rows
            self.refresh()

    def delete(self):
        index = self.selected()
        if index is not None:
            del self.rows[index]
            self.refresh()

    def _ok(self):
        try:
            self.result = pd.reservation_fields([p for p, _ in self.rows], [x for _, x in self.rows])
        except ValueError as exc:
            messagebox.showerror(_('Ошибка'), str(exc), parent=self)
            return
        self.destroy()
