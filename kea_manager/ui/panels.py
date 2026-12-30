"""Панели редактирования правой части окна.

Каждая панель — это ttk.Frame, который умеет:
  - ``load(...)``  наполнить поля из модели;
  - ``apply()``    записать значения обратно в модель (с валидацией).

Панели не знают про дерево — они лишь получают ссылки на объекты модели и
вызывают колбэк ``on_change`` при успешном изменении, чтобы главное окно
могло обновить заголовки/дерево и пометить проект как изменённый.
"""

from __future__ import annotations

import ipaddress
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from typing import Any, Callable, Dict, Optional

from ..model import DhcpConfig
from ..model import options as opts
from ..model import leases as leasemod
from ..model import lease_actions
from ..model import ha as hamod
from ..model import classes as classmod
from ..model import hooks as hooksmod
from ..model import statistics as statmod
from ..util import settings
from ..util import validators as V
from ..util import ctrlsocket
from . import inputmask


PAD = {"padx": 6, "pady": 4}


class BasePanel(ttk.Frame):
    def __init__(self, master, on_change: Optional[Callable[[], None]] = None):
        super().__init__(master, padding=12)
        self.on_change = on_change or (lambda: None)

    def _notify(self):
        self.on_change()


class WelcomePanel(BasePanel):
    """Заставка, когда ничего не выбрано."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        ttk.Label(
            self,
            text="kea-manager",
            font=("TkDefaultFont", 16, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            self,
            text=_("Выберите узел в дереве слева, чтобы редактировать "
                 "конфигурацию.\n\nСервер → IPv4 / IPv6 → подсети и пулы."),
            justify="left",
        ).pack(anchor="w", pady=(8, 0))


class ServicePanel(BasePanel):
    """Общие (глобальные) настройки службы DHCPv4/DHCPv6."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None

        self.title_var = tk.StringVar()
        ttk.Label(self, textvariable=self.title_var,
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)

        self.vars: Dict[str, tk.StringVar] = {}
        rows = [
            ("valid-lifetime", _("Время аренды, сек (valid-lifetime):")),
            ("renew-timer", _("Renew timer, сек (T1):")),
            ("rebind-timer", _("Rebind timer, сек (T2):")),
        ]
        for i, (key, label) in enumerate(rows, start=1):
            ttk.Label(self, text=label).grid(row=i, column=0, sticky="w", **PAD)
            var = tk.StringVar()
            self.vars[key] = var
            ttk.Entry(self, textvariable=var, width=18).grid(
                row=i, column=1, sticky="w", **PAD)

        ttk.Label(self, text=_("Интерфейсы (через запятую):")).grid(
            row=4, column=0, sticky="w", **PAD)
        self.interfaces_var = tk.StringVar()
        ttk.Entry(self, textvariable=self.interfaces_var, width=32).grid(
            row=4, column=1, sticky="w", **PAD)

        ttk.Button(self, text=_("Применить"), command=self.apply).grid(
            row=5, column=0, sticky="w", **PAD)
        ttk.Button(self, text=_("Расширенные настройки…"), command=self._advanced).grid(
            row=5, column=1, sticky="w", **PAD)

    def _advanced(self):
        from .network_settings import NetworkSettingsDialog
        dialog = NetworkSettingsDialog(self, self.cfg, self.cfg.dhcp)
        self.wait_window(dialog)
        if dialog.result:
            self.load(self.cfg)
            self._notify()

    def load(self, cfg: DhcpConfig):
        self.cfg = cfg
        fam = "IPv4" if cfg.family == 4 else "IPv6"
        self.title_var.set(_("Общие настройки службы DHCP {}").format(fam))
        for key, var in self.vars.items():
            val = cfg.get_global(key)
            var.set("" if val is None else str(val))
        ic = cfg.get_global("interfaces-config", {}) or {}
        ifaces = ic.get("interfaces", []) if isinstance(ic, dict) else []
        self.interfaces_var.set(", ".join(ifaces))

    def apply(self):
        if self.cfg is None:
            return
        from ..model.network_settings import apply_settings
        try:
            warnings = apply_settings(self.cfg, self.cfg.dhcp, {k: v.get() for k, v in self.vars.items()})
        except ValueError as exc:
            messagebox.showerror(_("Ошибка"), str(exc))
            return
        raw = self.interfaces_var.get().strip()
        ifaces = [x.strip() for x in raw.split(",") if x.strip()]
        if ifaces:
            ic = self.cfg.get_global("interfaces-config")
            if not isinstance(ic, dict):
                ic = {}
            ic["interfaces"] = ifaces
            self.cfg.set_global("interfaces-config", ic)
        self._notify()
        if warnings:
            messagebox.showwarning(_("Предупреждение"), '\n'.join(warnings), parent=self)
        messagebox.showinfo(_("Готово"), _("Общие настройки применены."))


class SubnetPanel(BasePanel):
    """Редактор одной подсети: CIDR, id и список пулов."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None
        self.subnet: Optional[Dict[str, Any]] = None

        ttk.Label(self, text=_("Подсеть"), font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", **PAD)

        ttk.Label(self, text="ID:").grid(row=1, column=0, sticky="w", **PAD)
        self.id_var = tk.StringVar()
        ttk.Entry(self, textvariable=self.id_var, width=10).grid(
            row=1, column=1, sticky="w", **PAD)

        ttk.Label(self, text=_("Подсеть (CIDR):")).grid(row=2, column=0, sticky="w", **PAD)
        self.subnet_var = tk.StringVar()
        ttk.Entry(self, textvariable=self.subnet_var, width=28).grid(
            row=2, column=1, sticky="w", **PAD)
        ttk.Button(self, text=_("Применить"), command=self.apply).grid(
            row=2, column=2, sticky="w", **PAD)

        ttk.Button(self, text=_("Расширенные настройки…"), command=self._advanced).grid(
            row=5, column=0, columnspan=2, sticky="w", **PAD)
        # -- пулы
        ttk.Label(self, text=_("Пулы адресов:")).grid(
            row=3, column=0, sticky="w", **PAD)
        self.pool_list = tk.Listbox(self, height=8, width=44)
        self.pool_list.grid(row=4, column=0, columnspan=2, sticky="we", **PAD)

        btns = ttk.Frame(self)
        btns.grid(row=4, column=2, sticky="n", **PAD)
        ttk.Button(btns, text=_("Добавить…"), command=self._add_pool).pack(
            fill="x", pady=2)
        ttk.Button(btns, text=_("Удалить"), command=self._del_pool).pack(
            fill="x", pady=2)

    def load(self, cfg: DhcpConfig, subnet: Dict[str, Any]):
        self.cfg = cfg
        self.subnet = subnet
        self.id_var.set(str(subnet.get("id", "")))
        self.subnet_var.set(subnet.get("subnet", ""))
        self._refresh_pools()

    def _advanced(self):
        from .network_settings import NetworkSettingsDialog
        dialog = NetworkSettingsDialog(self, self.cfg, self.subnet)
        self.wait_window(dialog)
        if dialog.result:
            self._notify()

    def _refresh_pools(self):
        self.pool_list.delete(0, tk.END)
        if self.subnet is None:
            return
        for p in DhcpConfig.pools_of(self.subnet):
            label = p.get("pool", "?")
            if p.get("client-class"):
                label += f"   [class: {p['client-class']}]"
            self.pool_list.insert(tk.END, label)

    def apply(self):
        if self.subnet is None or self.cfg is None:
            return
        fam = self.cfg.family
        cidr = self.subnet_var.get().strip()
        ok, msg = V.validate_subnet(cidr, fam)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg)
            return
        id_raw = self.id_var.get().strip()
        try:
            new_id = int(id_raw)
        except ValueError:
            messagebox.showerror(_("Ошибка"), _("ID подсети должен быть целым числом"))
            return
        try:
            self.cfg.validate_subnet_id(new_id, current=self.subnet)
        except ValueError as exc:
            messagebox.showerror(_("Ошибка"), str(exc))
            return
        self.subnet["id"] = new_id
        self.subnet["subnet"] = cidr
        self._notify()
        messagebox.showinfo(_("Готово"), _("Подсеть сохранена."))

    def _add_pool(self):
        if self.subnet is None or self.cfg is None:
            return
        known = classmod.class_names(self.cfg.dhcp)
        dlg = PoolDialog(self, self.subnet.get("subnet", ""), self.cfg.family,
                         known_classes=known)
        self.wait_window(dlg)
        if dlg.result:
            DhcpConfig.add_pool(self.subnet, dlg.result["pool"],
                                dlg.result.get("client_class"))
            self._refresh_pools()
            self._notify()

    def _del_pool(self):
        if self.subnet is None:
            return
        sel = self.pool_list.curselection()
        if not sel:
            return
        DhcpConfig.remove_pool(self.subnet, sel[0])
        self._refresh_pools()
        self._notify()


class PoolDialog(tk.Toplevel):
    """Модальный диалог ввода пула с валидацией относительно подсети."""

    NO_CLASS = _("(без класса)")

    def __init__(self, master, subnet_cidr: str, family: int,
                 known_classes: Optional[list] = None):
        super().__init__(master)
        self.title(_("Добавить пул"))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.subnet_cidr = subnet_cidr
        self.family = family
        self.result: Optional[Dict[str, Any]] = None

        ttk.Label(self, text=_("Подсеть: {}").format(subnet_cidr)).pack(
            anchor="w", **PAD)
        ttk.Label(
            self,
            text=_("Диапазон 'A - B' или подсеть 'A/prefix':"),
        ).pack(anchor="w", **PAD)
        self.var = tk.StringVar()
        entry = ttk.Entry(self, textvariable=self.var, width=36)
        entry.pack(fill="x", **PAD)
        entry.focus_set()

        ttk.Label(self, text=_("Класс клиентов (client-class):")).pack(
            anchor="w", **PAD)
        self.class_var = tk.StringVar(value=self.NO_CLASS)
        values = [self.NO_CLASS] + list(known_classes or [])
        ttk.Combobox(self, textvariable=self.class_var, values=values,
                     state="readonly", width=34).pack(fill="x", **PAD)

        row = ttk.Frame(self)
        row.pack(fill="x", **PAD)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(side="right")
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def _ok(self):
        pool = self.var.get().strip()
        ok, msg = V.validate_pool(pool, self.family)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg, parent=self)
            return
        if self.subnet_cidr:
            ok, msg = V.validate_pool_in_subnet(pool, self.subnet_cidr)
            if not ok:
                messagebox.showerror(_("Ошибка"), msg, parent=self)
                return
        cc = self.class_var.get()
        client_class = None if cc == self.NO_CLASS else cc
        self.result = {"pool": pool, "client_class": client_class}
        self.destroy()


# ==========================================================================
# Этап 2: резервирования
# ==========================================================================

class ReservationsPanel(BasePanel):
    """Список резервирований подсети с добавлением/редактированием."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None
        self.subnet: Optional[Dict[str, Any]] = None

        ttk.Label(self, text=_("Резервирования адресов"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)
        self.subnet_label = ttk.Label(self, text="")
        self.subnet_label.grid(row=1, column=0, columnspan=2, sticky="w", **PAD)

        cols = ("hw", "ip", "host")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=10)
        self.tree.heading("hw", text=_("MAC-адрес"))
        self.tree.heading("ip", text=_("IP-адрес"))
        self.tree.heading("host", text=_("Имя хоста"))
        self.tree.column("hw", width=150)
        self.tree.column("ip", width=140)
        self.tree.column("host", width=140)
        self.tree.grid(row=2, column=0, sticky="nsew", **PAD)
        self.tree.bind("<Double-1>", lambda e: self._edit())

        btns = ttk.Frame(self)
        btns.grid(row=2, column=1, sticky="n", **PAD)
        ttk.Button(btns, text=_("Добавить…"), command=self._add).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Изменить…"), command=self._edit).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Удалить"), command=self._del).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("DHCP-опции…"), command=self._edit_reservation_options).pack(fill="x", pady=2)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

    def load(self, cfg: DhcpConfig, subnet: Dict[str, Any]):
        self.cfg = cfg
        self.subnet = subnet
        self.subnet_label.configure(text=(
            _("Глобальные резервирования: включите reservations-global в настройках службы или подсети")
            if subnet is cfg.dhcp else _("Подсеть: {} (id {})").format(subnet.get('subnet', '?'), subnet.get('id', '?'))))
        self.tree.heading("hw", text=_("Идентификатор"))
        self.tree.heading("ip", text=_("IPv6-адреса / префиксы")
                          if cfg.family == 6 else _("IP-адрес"))
        self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        if self.subnet is None:
            return
        for i, r in enumerate(DhcpConfig.reservations_of(self.subnet)):
            address_text = r.get("ip-address", "")
            if self.cfg.family == 6:
                addresses = r.get("ip-addresses", []) or ([address_text] if address_text else [])
                address_text = ", ".join(addresses + r.get("prefixes", []))
            self.tree.insert("", "end", iid=str(i), values=(
                next((k + ": " + r[k] for k in ("hw-address", "duid", "client-id", "circuit-id", "flex-id") if r.get(k)), ""),
                address_text,
                r.get("hostname", ""),
            ))

    def _selected_index(self) -> Optional[int]:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _add(self):
        if self.subnet is None or self.cfg is None:
            return
        dlg = ReservationDialog(self, self.subnet.get("subnet", ""), self.cfg.family)
        self.wait_window(dlg)
        if dlg.result:
            r = dlg.result
            try:
                self.cfg.add_reservation(self.subnet, **r)
            except ValueError as exc:
                messagebox.showerror(_("Ошибка"), str(exc), parent=self)
                return
            self._refresh()
            self._notify()

    def _edit(self):
        idx = self._selected_index()
        if idx is None or self.subnet is None or self.cfg is None:
            return
        cur = DhcpConfig.reservations_of(self.subnet)[idx]
        dlg = ReservationDialog(
            self, self.subnet.get("subnet", ""), self.cfg.family,
            initial=cur)
        self.wait_window(dlg)
        if dlg.result:
            r = dlg.result
            try:
                self.cfg.update_reservation(self.subnet, idx, **r)
            except ValueError as exc:
                messagebox.showerror(_("Ошибка"), str(exc), parent=self)
                return
            self._refresh()
            self._notify()

    def _edit_reservation_options(self):
        index = self._selected_index()
        if index is None:
            return
        entry = DhcpConfig.reservations_of(self.subnet)[index]
        dialog = ReservationOptionsDialog(self, self.cfg, entry)
        self.wait_window(dialog)
        if dialog.result:
            self._notify()

    def _del(self):
        idx = self._selected_index()
        if idx is None or self.subnet is None:
            return
        DhcpConfig.remove_reservation(self.subnet, idx)
        self._refresh()
        self._notify()


class ReservationDialog(tk.Toplevel):
    """Диалог создания/редактирования резервирования."""

    def __init__(self, master, subnet_cidr: str, family: int,
                 initial: Optional[Dict[str, Any]] = None):
        super().__init__(master)
        self.title(_("Резервирование"))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.subnet_cidr = subnet_cidr
        self.family = family
        self.result: Optional[Dict[str, Any]] = None
        initial = initial or {}
        self.initial = initial

        self.columnconfigure(0, weight=1)
        identifiers = ttk.LabelFrame(self)
        identifiers.configure(labelwidget=ttk.Label(
            identifiers, text=_("Идентификатор клиента *"), foreground="#b00020"))
        identifiers.grid(row=0, column=0, sticky="ew", **PAD)
        identifiers.columnconfigure(1, weight=1)
        ttk.Label(identifiers, text=_("* Обязательно: заполните одно из этих полей.\nДля выбора другого поля очистите заполненное."),
                  wraplength=520).grid(row=0, column=0, columnspan=2, sticky="w", **PAD)
        ttk.Label(identifiers, text=_("MAC-адрес (hw-address):")).grid(
            row=1, column=0, sticky="w", **PAD)
        self.hw_var = tk.StringVar(value=initial.get("hw-address", ""))
        e = inputmask.masked_entry(identifiers, self.hw_var, "mac", width=30)
        e.grid(row=1, column=1, sticky="ew", **PAD)
        self.identifier_vars = {"hw-address": self.hw_var}
        self.identifier_entries = {"hw-address": e}

        rownum = 2
        self.duid_var = tk.StringVar(value=initial.get("duid", ""))
        if family in (4, 6):
            ttk.Label(identifiers, text="DUID:").grid(
                row=rownum, column=0, sticky="w", **PAD)
            entry = ttk.Entry(identifiers, textvariable=self.duid_var, width=46)
            entry.grid(row=rownum, column=1, sticky="ew", **PAD)
            self.identifier_vars["duid"] = self.duid_var
            self.identifier_entries["duid"] = entry
            rownum += 1
        self.id_vars = {}
        for key in (("client-id", "circuit-id", "flex-id") if family == 4 else ("flex-id",)):
            var = tk.StringVar(value=initial.get(key, ""))
            self.id_vars[key] = var
            ttk.Label(identifiers, text=key).grid(row=rownum, column=0, sticky="w", **PAD)
            entry = ttk.Entry(identifiers, textvariable=var, width=46)
            entry.grid(row=rownum, column=1, sticky="ew", **PAD)
            self.identifier_vars[key] = var
            self.identifier_entries[key] = entry
            rownum += 1
        self._identifier_traces = [
            (var, var.trace_add("write", self._update_identifier_states))
            for var in self.identifier_vars.values()
        ]
        self._update_identifier_states()
        selected = next((key for key, var in self.identifier_vars.items() if var.get().strip()), "hw-address")
        self.identifier_entries[selected].focus_set()
        ttk.Label(identifiers, text=_("DUID и другие ID: hex 01:ab:cd или текст 'client'."),
                  wraplength=520).grid(row=rownum, column=0, columnspan=2, sticky="w", **PAD)

        optional = ttk.LabelFrame(self, text=_("Необязательные параметры"))
        optional.grid(row=1, column=0, sticky="ew", **PAD)
        optional.columnconfigure(1, weight=1)
        address_hint = (_("Для закрепления IPv6-адресов или префиксов укажите их ниже.") if family == 6
                        else _("Для закрепления конкретного IP-адреса укажите его ниже."))
        ttk.Label(optional, text=address_hint, wraplength=520).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)
        rownum = 1
        label = (_("IPv6-адреса через запятую (ip-addresses):") if family == 6
                 else _("IP-адрес (ip-address):"))
        ttk.Label(optional, text=label).grid(row=rownum, column=0, sticky="w", **PAD)
        addresses = initial.get("ip-addresses", [])
        value = (", ".join(addresses) if addresses else initial.get("ip-address", ""))
        self.ip_var = tk.StringVar(value=value)
        if family == 6:
            ip_entry = ttk.Entry(optional, textvariable=self.ip_var, width=46)
        else:
            ip_entry = inputmask.masked_entry(optional, self.ip_var, "ipv4", width=30)
        ip_entry.grid(row=rownum, column=1, sticky="ew", **PAD)
        rownum += 1

        ttk.Label(optional, text=_("Имя хоста (hostname):")).grid(
            row=rownum, column=0, sticky="w", **PAD)
        self.host_var = tk.StringVar(value=initial.get("hostname", ""))
        ttk.Entry(optional, textvariable=self.host_var, width=30).grid(
            row=rownum, column=1, sticky="ew", **PAD)
        rownum += 1
        self.pd_fields = None
        if family == 6:
            self.prefix_label = ttk.Label(optional, text=_("Префиксов: {}").format(len(initial.get("prefixes", []))))
            self.prefix_label.grid(row=rownum, column=0, sticky="w", **PAD)
            ttk.Button(optional, text=_("Префиксы IPv6…"), command=self._edit_prefixes).grid(
                row=rownum, column=1, sticky="w", **PAD)
            rownum += 1

        self.extra_vars = {}
        for key in (("next-server", "server-hostname", "boot-file-name", "client-classes") if family == 4 else ("client-classes",)):
            value = initial.get(key, "")
            if key == "client-classes":
                value = ", ".join(value)
            var = tk.StringVar(value=value)
            self.extra_vars[key] = var
            ttk.Label(optional, text=key).grid(row=rownum, column=0, sticky="w", **PAD)
            ttk.Entry(optional, textvariable=var, width=46).grid(
                row=rownum, column=1, sticky="ew", **PAD)
            rownum += 1
        row = ttk.Frame(self)
        row.grid(row=2, column=0, sticky="e", **PAD)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(side="right")
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def _update_identifier_states(self, *_):
        filled = {key for key, var in self.identifier_vars.items() if var.get().strip()}
        for key, entry in self.identifier_entries.items():
            # Keep all loaded nonempty fields editable so an invalid record can be repaired.
            entry.state(["readonly"] if filled and key not in filled else ["!readonly"])

    def destroy(self):
        for var, trace in getattr(self, "_identifier_traces", []):
            var.trace_remove("write", trace)
        self._identifier_traces = []
        super().destroy()

    def _edit_prefixes(self):
        from .prefix_delegation import ReservedPrefixesDialog
        source = self.pd_fields if self.pd_fields is not None else self.initial
        dialog = ReservedPrefixesDialog(self, source.get("prefixes") or [], source.get("excluded-prefixes") or [])
        self.wait_window(dialog)
        self.grab_set()
        if dialog.result is not None:
            self.pd_fields = dialog.result
            self.prefix_label.configure(text=_("Префиксов: {}").format(len(dialog.result["prefixes"] or [])))

    def _ok(self):
        hw = self.hw_var.get().strip()
        ip = self.ip_var.get().strip()
        host = self.host_var.get().strip()

        values = {"hw_address": hw, "hostname": host, "duid": self.duid_var.get().strip(),
                  "family": self.family}
        for key, var in self.id_vars.items():
            values[key.replace("-", "_")] = var.get().strip()
        for key, var in self.extra_vars.items():
            value = var.get().strip()
            values[key.replace("-", "_")] = value.replace(",", " ").split() if key == "client-classes" else value
        if self.family == 6:
            source = self.pd_fields if self.pd_fields is not None else self.initial
            if "prefixes" in source or "excluded-prefixes" in source:
                values["prefixes"] = source.get("prefixes") or []
                values["excluded_prefixes"] = source.get("excluded-prefixes") or []
            values["ip_addresses"] = ip.replace(",", " ").split()
        else:
            values["ip_address"] = ip
        try:
            DhcpConfig.reservation_fields({"subnet": self.subnet_cidr}, **values)
        except ValueError as exc:
            messagebox.showerror(_("Ошибка"), str(exc), parent=self)
            return
        self.result = values
        self.destroy()


# ==========================================================================
# Этап 3: DHCP-опции
# ==========================================================================

class OptionsPanel(BasePanel):
    """Редактор option-data для контейнера (служба или подсеть)."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None
        self.container: Optional[Dict[str, Any]] = None
        self.scope_title = ""

        self.title_var = tk.StringVar()
        ttk.Label(self, textvariable=self.title_var,
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)

        cols = ("name", "space", "code", "data", "send")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=10)
        self.tree.heading("name", text=_("Опция"))
        self.tree.heading("space", text="space")
        self.tree.heading("code", text="code")
        self.tree.heading("data", text=_("Значение"))
        self.tree.heading("send", text="always-send")
        self.tree.column("name", width=170)
        self.tree.column("space", width=110)
        self.tree.column("code", width=60, anchor="center")
        self.tree.column("data", width=210)
        self.tree.column("send", width=90, anchor="center")
        self.tree.grid(row=1, column=0, sticky="nsew", **PAD)
        self.tree.bind("<Double-1>", lambda e: self._edit())

        btns = ttk.Frame(self)
        btns.grid(row=1, column=1, sticky="n", **PAD)
        ttk.Button(btns, text=_("Добавить…"), command=self._add).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Изменить…"), command=self._edit).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Удалить"), command=self._del).pack(fill="x", pady=2)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

    def load(self, cfg: DhcpConfig, container: Dict[str, Any], scope_title: str):
        self.cfg = cfg
        self.container = container
        self.scope_title = scope_title
        fam = "IPv4" if cfg.family == 4 else "IPv6"
        self.title_var.set(
            _("DHCP-опции {} — {}").format(fam, scope_title))
        self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        if self.container is None:
            return
        for i, o in enumerate(DhcpConfig.options_of(self.container)):
            self.tree.insert("", "end", iid=str(i), values=(
                o.get("name", ""),
                o.get("space", f"dhcp{self.cfg.family}"),
                o.get("code", ""),
                o.get("data", ""),
                _("да") if o.get("always-send") else "",
            ))

    def _selected_index(self) -> Optional[int]:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _option_dialog(self, **kwargs):
        owner = self.grab_current()
        status = owner.grab_status() if owner is not None else None
        try:
            dialog = OptionDialog(self, self.cfg.family, **kwargs)
            self.wait_window(dialog)
            return dialog
        finally:
            # Tk releases the child's grab on destruction, but does not restore
            # the reservation dialog's grab (including when the child cancels).
            if owner is not None:
                try:
                    if owner.winfo_exists():
                        owner.grab_set_global() if status == 'global' else owner.grab_set()
                except tk.TclError:
                    pass  # The parent/application was closed during wait_window.

    def _add(self):
        if self.container is None or self.cfg is None:
            return
        dlg = self._option_dialog()
        if dlg.result:
            r = dlg.result
            try:
                DhcpConfig.set_option(
                    self.container, r["name"], r["data"], r.get("always_send"),
                    family=self.cfg.family)
            except ValueError as exc:
                messagebox.showerror(_("Ошибка"), str(exc), parent=self)
                return
            self._refresh()
            self._notify()

    def _edit(self):
        idx = self._selected_index()
        if idx is None or self.container is None or self.cfg is None:
            return
        cur = DhcpConfig.options_of(self.container)[idx]
        dlg = self._option_dialog(initial={
            **cur,
            "name": cur.get("name", ""),
            "data": cur.get("data", ""),
            "always_send": bool(cur.get("always-send")),
        })
        if dlg.result:
            r = dlg.result
            DhcpConfig.update_option(
                self.container, idx, r["name"], r["data"], r.get("always_send"))
            self._refresh()
            self._notify()

    def _del(self):
        idx = self._selected_index()
        if idx is None or self.container is None:
            return
        DhcpConfig.remove_option(self.container, idx)
        self._refresh()
        self._notify()


class OptionDialog(tk.Toplevel):
    """Диалог добавления/редактирования одной DHCP-опции.

    Позволяет выбрать известную опцию из каталога или ввести произвольную
    (имя + значение). Для известных опций показывается подсказка по формату
    и выполняется проверка значения.
    """

    CUSTOM = _("— произвольная опция —")

    def __init__(self, master, family: int,
                 initial: Optional[Dict[str, Any]] = None):
        super().__init__(master)
        self.title(_("DHCP-опция"))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.family = family
        self.result: Optional[Dict[str, Any]] = None
        initial = initial or {}

        self.option_code = initial.get("code")
        standard_space = initial.get("space", f"dhcp{family}") == f"dhcp{family}"
        self.catalog = (opts.catalog(family) if standard_space
                        and initial.get("csv-format") is not False else [])
        labels = [o.label for o in self.catalog] + [self.CUSTOM]

        ttk.Label(self, text=_("Опция:")).grid(row=0, column=0, sticky="w", **PAD)
        self.choice_var = tk.StringVar()
        self.combo = ttk.Combobox(self, textvariable=self.choice_var,
                                   values=labels, state="readonly", width=40)
        self.combo.grid(row=0, column=1, **PAD)
        self.combo.bind("<<ComboboxSelected>>", self._on_choice)

        ttk.Label(self, text=_("Имя опции:")).grid(row=1, column=0, sticky="w", **PAD)
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(self, textvariable=self.name_var, width=42)
        self.name_entry.grid(row=1, column=1, **PAD)

        ttk.Label(self, text=_("Значение (data):")).grid(
            row=2, column=0, sticky="w", **PAD)
        self.data_var = tk.StringVar(value=initial.get("data", ""))
        ttk.Entry(self, textvariable=self.data_var, width=42).grid(
            row=2, column=1, **PAD)

        self.hint_var = tk.StringVar()
        ttk.Label(self, textvariable=self.hint_var, foreground="#546e7a",
                  wraplength=360, justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", **PAD)

        self.send_var = tk.BooleanVar(value=bool(initial.get("always_send")))
        ttk.Checkbutton(self, text=_("always-send (отправлять всегда)"),
                        variable=self.send_var).grid(
            row=4, column=0, columnspan=2, sticky="w", **PAD)

        row = ttk.Frame(self)
        row.grid(row=5, column=0, columnspan=2, sticky="e", **PAD)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(side="right")
        self.bind("<Escape>", lambda e: self.destroy())

        # начальное состояние
        init_name = initial.get("name", "")
        known = next((o for o in self.catalog if o.name == init_name), None)
        if known:
            self.choice_var.set(known.label)
        elif init_name or self.option_code is not None:
            self.choice_var.set(self.CUSTOM)
            self.name_var.set(init_name)
        else:
            self.choice_var.set(labels[0])
        self._on_choice()
        if init_name and not known:
            self.name_var.set(init_name)

    def _current_def(self) -> Optional[opts.OptionDef]:
        label = self.choice_var.get()
        for o in self.catalog:
            if o.label == label:
                return o
        return None

    def _on_choice(self, _event=None):
        odef = self._current_def()
        if odef is not None:
            self.name_var.set(odef.name)
            self.name_entry.configure(state="disabled")
            self.hint_var.set(odef.hint)
        else:
            # произвольная опция
            self.name_entry.configure(state="normal")
            self.hint_var.set(_("Введите имя опции Kea и значение вручную."))

    def _ok(self):
        odef = self._current_def()
        name = self.name_var.get().strip()
        data = self.data_var.get().strip()
        if not name and self.option_code is None:
            messagebox.showerror(_("Ошибка"), _("Не задано имя опции"), parent=self)
            return
        if not data:
            messagebox.showerror(_("Ошибка"), _("Не задано значение опции"), parent=self)
            return
        if odef is not None:
            ok, msg = opts.validate_option_data(odef.kind, data, self.family)
            if not ok:
                messagebox.showerror(_("Ошибка"), msg, parent=self)
                return
        self.result = {
            "name": name,
            "data": data,
            "always_send": self.send_var.get(),
        }
        self.destroy()


# ==========================================================================
# Этап 4: мониторинг и управление арендами
# ==========================================================================

class LeasesPanel(BasePanel):
    """Search, export and reserve from a lease snapshot; deletion uses live Kea."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg = None
        self.api_backend = None
        self.records = []
        self.visible_indices = []
        self._sort_column = "addr"
        self._sort_reverse = False
        self._poll_id = None
        self._cancel_load = None
        self._loading = False
        self._source_status = ""

        ttk.Label(self, text=_("Аренды адресов"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)
        self.lease_label = ttk.Label(self, text=_("Файл аренд (CSV):"))
        self.lease_label.grid(row=1, column=0, sticky="w", **PAD)
        self.lease_path_var = tk.StringVar()
        self.lease_entry = ttk.Entry(self, textvariable=self.lease_path_var, state="readonly")
        self.lease_entry.grid(row=1, column=1, sticky="ew", **PAD)
        self.socket_label = ttk.Label(self, text="Control-socket:")
        self.socket_label.grid(row=2, column=0, sticky="w", **PAD)
        self.socket_path_var = tk.StringVar()
        self.socket_entry = ttk.Entry(self, textvariable=self.socket_path_var, state="readonly")
        self.socket_entry.grid(row=2, column=1, sticky="ew", **PAD)

        search = ttk.Frame(self)
        search.grid(row=3, column=0, columnspan=2, sticky="ew", **PAD)
        ttk.Label(search, text=_("Поиск (IP/CIDR, MAC, DUID, client-id, имя):")).pack(anchor="w")
        self.search_var = tk.StringVar()
        ttk.Entry(search, textvariable=self.search_var).pack(fill="x", pady=(3, 0))
        filters = ttk.Frame(self)
        filters.grid(row=4, column=0, columnspan=2, sticky="ew", **PAD)
        ttk.Label(filters, text=_("Подсеть ID:")).pack(side="left")
        self.subnet_var = tk.StringVar(value=_("Все подсети"))
        self.subnet_filter = ttk.Combobox(filters, textvariable=self.subnet_var,
                                        state="readonly", width=14)
        self.subnet_filter.pack(side="left", padx=(4, 12))
        ttk.Label(filters, text=_("Состояние:")).pack(side="left")
        self._state_choices = {
            _("Все состояния"): "all", _("Активные"): "active",
            _("Истёкшие"): "expired", _("Отклонённые"): "1",
            _("Освобождённые (reclaimed)"): "2", _("Освобождённые (released)"): "3",
        }
        self.state_var = tk.StringVar(value=_("Активные"))
        ttk.Combobox(filters, textvariable=self.state_var, state="readonly", width=26,
                     values=list(self._state_choices)).pack(side="left", padx=4)
        for variable in (self.search_var, self.subnet_var, self.state_var):
            variable.trace_add("write", lambda *args: self._filter())

        table = ttk.Frame(self)
        table.grid(row=5, column=0, columnspan=2, sticky="nsew", **PAD)
        cols = ("addr", "id", "host", "subnet", "type", "expire", "remain", "state")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", height=12, selectmode="browse")
        headers = {
            "addr": (_("Адрес"), 140), "id": ("MAC / DUID / client-id", 180),
            "host": (_("Имя хоста"), 120), "subnet": (_("Подсеть ID"), 85),
            "type": (_("Тип аренды"), 85), "expire": (_("Истекает"), 145),
            "remain": (_("Осталось"), 85), "state": (_("Состояние"), 115),
        }
        for column, (title, width) in headers.items():
            self.tree.heading(column, text=title, command=lambda c=column: self._sort(c))
            self.tree.column(column, width=width, minwidth=60, stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar = ttk.Scrollbar(table, command=self.tree.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        xbar = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        buttons = ttk.Frame(self)
        buttons.grid(row=6, column=0, columnspan=2, sticky="ew", **PAD)
        self.refresh_button = ttk.Button(buttons, text=_("Обновить"), command=self.reload)
        self.refresh_button.pack(side="left", padx=(0, 4))
        self.reserve_button = ttk.Button(buttons, text=_("Создать резервирование…"), command=self._reserve)
        self.reserve_button.pack(side="left", padx=4)
        self.export_button = ttk.Button(buttons, text=_("Экспорт CSV…"), command=self._export)
        self.export_button.pack(side="left", padx=4)
        self.delete_button = ttk.Button(buttons, text=_("Удалить аренду…"), command=self._delete)
        self.delete_button.pack(side="left", padx=4)
        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var, foreground="#546e7a", wraplength=760).grid(
            row=7, column=0, columnspan=2, sticky="w", **PAD)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(5, weight=1)

    def load(self, cfg, api_backend=None):
        self.cfg, self.api_backend = cfg, api_backend
        self.tree.configure(displaycolumns=tuple(
            column for column in self.tree["columns"]
            if column != "type" or cfg.family == 6))
        self.lease_path_var.set(leasemod.guess_lease_path(cfg.dhcp, cfg.family) or "")
        self.socket_path_var.set(ctrlsocket.guess_socket_path(cfg.dhcp) or "")
        for widget in (self.lease_label, self.lease_entry, self.socket_label, self.socket_entry):
            widget.grid_remove() if api_backend is not None else widget.grid()
        self.reload()

    def _busy(self, busy):
        self._loading = busy
        for button in (self.refresh_button, self.reserve_button, self.export_button, self.delete_button):
            button.configure(state="disabled" if busy else "normal")

    def reload(self):
        if self.cfg is None:
            return
        self.stop_polling()
        self.records = []
        self._source_status = ""
        self._filter()
        self.status_var.set(_("Загрузка аренд…"))
        self._busy(True)
        family, api, path = self.cfg.family, self.api_backend, self.lease_path_var.get().strip()
        result_queue = queue.Queue()
        cancel = threading.Event()
        self._cancel_load = cancel

        def worker():
            # No Tk calls from a worker; all settings are captured above.
            try:
                if api is not None:
                    records = leasemod.read_leases_api(
                        api.lease_client(family), family, include_inactive=True,
                        cancelled=cancel.is_set)
                else:
                    if not path:
                        raise ValueError(_("Путь к файлу аренд не задан."))
                    records = leasemod.read_leases(path, family, include_inactive=True)
                result_queue.put((records, None))
            except Exception as exc:
                result_queue.put(([], exc))

        def receive():
            self._poll_id = None
            if cancel.is_set():
                return
            try:
                records, error = result_queue.get_nowait()
            except queue.Empty:
                self._poll_id = self.after(50, receive)
                return
            self._busy(False)
            self.records = records
            if isinstance(error, ctrlsocket.CommandError) and error.result == ctrlsocket.RESULT_UNSUPPORTED:
                self._source_status = _("lease{4,6}-get-page не поддерживается: загрузите hook libdhcp_lease_cmds.")
            elif error is not None:
                self._source_status = _("Ошибка загрузки аренд: {}").format(error)
            else:
                self._source_status = _("Источник: API") if api is not None else _("Источник: файл")
            subnets = sorted({str(record.subnet_id) for record in records})
            self.subnet_filter.configure(values=[_("Все подсети")] + subnets)
            self._filter()

        threading.Thread(target=worker, daemon=True).start()
        self._poll_id = self.after(50, receive)

    def stop_polling(self):
        if self._cancel_load is not None:
            self._cancel_load.set()
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None

    def destroy(self):
        self.stop_polling()
        super().destroy()

    def _sort(self, column):
        self._sort_reverse = not self._sort_reverse if column == self._sort_column else False
        self._sort_column = column
        self._filter()

    def _sort_key(self, index):
        record = self.records[index]
        column = self._sort_column
        if column == "addr":
            try:
                address = ipaddress.ip_address(record.address)
                return (0, address.version, int(address))
            except ValueError:
                return (1, record.address)
        if column in ("expire", "remain"):
            return record.expire
        if column == "subnet":
            return (0, int(record.subnet_id)) if str(record.subnet_id).isdigit() else (1, str(record.subnet_id))
        return {"id": record.identifier.casefold(), "host": record.hostname.casefold(),
                "type": str(record.lease_type), "state": record.state}[column]

    def _filter(self):
        if not hasattr(self, "tree"):
            return
        selected = self.tree.selection()
        subnet_id = self.subnet_var.get()
        if subnet_id == _("Все подсети"):
            subnet_id = ""
        self.visible_indices = lease_actions.filter_leases(
            self.records, self.search_var.get(), subnet_id,
            self._state_choices.get(self.state_var.get(), "all"))
        self.visible_indices.sort(key=self._sort_key, reverse=self._sort_reverse)
        self.tree.delete(*self.tree.get_children())
        for index in self.visible_indices:
            record = self.records[index]
            state = _("Истёкшие") if record.state == 0 and not record.is_active() else record.state_label
            self.tree.insert("", "end", iid=str(index), values=(
                record.address_label, record.identifier, record.hostname, record.subnet_id,
                record.lease_type, record.expire_str(), record.remaining_str(), state))
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
        self.status_var.set(_("Показано: {} из {}. {}").format(
            len(self.visible_indices), len(self.records), self._source_status))

    def _selected_record(self):
        selected = self.tree.selection()
        if self._loading or not selected:
            return None
        return self.records[int(selected[0])]

    def _export(self):
        if self._loading:
            return
        if not self.visible_indices:
            messagebox.showinfo(_("Экспорт"), _("Нет аренд для экспорта с текущими фильтрами."))
            return
        path = filedialog.asksaveasfilename(parent=self, title=_("Экспорт аренд"),
                                          defaultextension=".csv", initialfile="leases.csv",
                                          filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            lease_actions.export_leases(path, (self.records[i] for i in self.visible_indices))
        except OSError as exc:
            messagebox.showerror(_("Ошибка"), str(exc))
            return
        self.status_var.set(_("Экспортировано аренд: {}. Файл: {}").format(len(self.visible_indices), path))

    def _reserve(self):
        record = self._selected_record()
        if record is None:
            messagebox.showinfo(_("Резервирование"), _("Выберите аренду в таблице."))
            return
        try:
            subnet, initial = lease_actions.reservation_from_lease(self.cfg, record)
            dialog = ReservationDialog(self, subnet["subnet"], self.cfg.family, initial=initial)
            self.wait_window(dialog)
            if dialog.result is None:
                return
            lease_actions.add_lease_reservation(self.cfg, subnet, dialog.result)
        except ValueError as exc:
            messagebox.showerror(_("Резервирование"), str(exc))
            return
        self._notify()
        self.status_var.set(_("Резервирование добавлено в проект (подсеть ID {}). Сохраните, чтобы применить.").format(subnet["id"]))

    def _delete(self):
        if self.cfg is None:
            return
        rec = self._selected_record()
        if rec is None:
            messagebox.showinfo(_("Удаление"), _("Выберите аренду в таблице."))
            return
        api = getattr(self, "api_backend", None)
        if api is None:
            sock_path = self.socket_path_var.get().strip()
            if not sock_path:
                messagebox.showerror(
                    _("Удаление"),
                    _("Не задан путь к control-socket.\n"
                    "Он берётся из секции control-socket конфигурации службы."))
                return
        if not messagebox.askyesno(
                _("Подтверждение"),
                _("Принудительно удалить аренду {} ({})?\n\n"
                  "Операция затрагивает работающую службу Kea и требует "
                  "загруженной hook-библиотеки lease_cmds.").format(
                      rec.address, rec.identifier)):
            return

        try:
            if api is not None:
                client = api.lease_client(self.cfg.family)
            else:
                client = ctrlsocket.KeaControlSocket(sock_path)
            text = client.lease_del(self.cfg.family, rec.address,
                                    lease_type=rec.lease_type)
        except ctrlsocket.CommandError as exc:
            if exc.result == ctrlsocket.RESULT_UNSUPPORTED:
                messagebox.showerror(
                    _("Недоступно"),
                    _("Команда удаления аренды не поддерживается сервером.\n"
                    "Загрузите hook-библиотеку libdhcp_lease_cmds в Kea."))
            elif exc.result == ctrlsocket.RESULT_EMPTY:
                messagebox.showwarning(
                    _("Не найдено"),
                    _("Аренда {} не найдена на сервере "
                      "(возможно, файл устарел). Обновите список.").format(
                          rec.address))
            else:
                messagebox.showerror(_("Ошибка"), exc.text or str(exc))
            return
        except (ctrlsocket.ControlSocketError, ValueError) as exc:
            messagebox.showerror(_("Ошибка соединения"), str(exc))
            return

        messagebox.showinfo(_("Готово"), text or _("Аренда удалена."))
        self.reload()


# ==========================================================================
# Этап 5: High Availability (HA)
# ==========================================================================

class HaPanel(BasePanel):
    """Настройка режима HA и списка peers."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None
        self.ha0: Optional[Dict[str, Any]] = None

        ttk.Label(self, text=_("Высокая доступность (HA)"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", **PAD)

        self.enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text=_("Включить HA (libdhcp_ha.so)"),
                        variable=self.enabled_var,
                        command=self._toggle).grid(
            row=1, column=0, columnspan=2, sticky="w", **PAD)

        # контейнер параметров (управляется доступностью)
        self.body = ttk.Frame(self)
        self.body.grid(row=2, column=0, columnspan=3, sticky="nsew", **PAD)
        self.rowconfigure(2, weight=1)
        self.columnconfigure(0, weight=1)

        ttk.Label(self.body, text=_("Режим:")).grid(
            row=0, column=0, sticky="w", **PAD)
        self.mode_var = tk.StringVar()
        self.mode_combo = ttk.Combobox(
            self.body, textvariable=self.mode_var, values=hamod.MODES,
            state="readonly", width=20)
        self.mode_combo.grid(row=0, column=1, sticky="w", **PAD)
        self.mode_combo.bind("<<ComboboxSelected>>", lambda e: self._apply_meta())

        ttk.Label(self.body, text=_("Имя этого сервера (this-server-name):")).grid(
            row=1, column=0, sticky="w", **PAD)
        self.this_var = tk.StringVar()
        ttk.Entry(self.body, textvariable=self.this_var, width=24).grid(
            row=1, column=1, sticky="w", **PAD)

        ttk.Label(self.body, text=_("Партнёры (peers):")).grid(
            row=2, column=0, sticky="w", **PAD)
        cols = ("name", "url", "role", "af", "online", "ha_state", "age")
        self.tree = ttk.Treeview(self.body, columns=cols, show="headings",
                                 displaycolumns=("name", "online", "ha_state", "role", "age", "url", "af"),
                                 height=6)
        for c, (t, w) in {"name": (_("Имя"), 110), "url": ("URL", 200),
                          "role": (_("Роль"), 90),
                          "af": ("auto-failover", 100),
                          "online": ("Online", 130),
                          "ha_state": (_("Состояние HA"), 165),
                          "age": (_("Возраст, с"), 85)}.items():
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=False)
        self.tree.grid(row=3, column=0, columnspan=2, sticky="nsew", **PAD)
        self.tree.bind("<Double-1>", lambda e: self._edit_peer())

        pbtn = ttk.Frame(self.body)
        pbtn.grid(row=3, column=2, sticky="n", **PAD)
        ttk.Button(pbtn, text=_("Добавить…"), command=self._add_peer).pack(
            fill="x", pady=2)
        ttk.Button(pbtn, text=_("Изменить…"), command=self._edit_peer).pack(
            fill="x", pady=2)
        ttk.Button(pbtn, text=_("Удалить"), command=self._del_peer).pack(
            fill="x", pady=2)

        scrollbar = ttk.Scrollbar(self.body, orient="horizontal", command=self.tree.xview)
        scrollbar.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.tree.configure(xscrollcommand=scrollbar.set)
        for tag, color in (("online", "#237a38"), ("offline", "#b02b28"), ("unknown", "#65717c")):
            self.tree.tag_configure(tag, foreground=color)
        controls = ttk.Frame(self)
        controls.grid(row=3, column=0, columnspan=3, sticky="ew", **PAD)
        from .ha_status import HaStatusMonitor
        self.monitor = HaStatusMonitor(self)
        self.apply_button = ttk.Button(controls, text=_("Применить параметры HA"),
                                       command=self._apply_meta)
        self.apply_button.pack(side="left", padx=(0, 6))
        self.tls_button = ttk.Button(controls, text=_("Общие TLS-параметры HA…"),
                                     command=self._edit_tls)
        self.tls_button.pack(side="left", padx=(0, 6))
        ttk.Button(controls, text=_("Обновить состояние"),
                   command=self.monitor.refresh).pack(side="left")
        self.status_var = tk.StringVar()
        # A fixed-height text area prevents polling messages from resizing the table.
        status_frame = ttk.Frame(self)
        status_frame.grid(row=4, column=0, columnspan=3, sticky="ew", **PAD)
        status_frame.columnconfigure(0, weight=1)
        self.status_text = tk.Text(status_frame, height=3, width=1, wrap="word",
                                   font="TkDefaultFont", relief="flat", borderwidth=0,
                                   state="disabled", takefocus=False,
                                   background=ttk.Style(self).lookup("TFrame", "background") or "#d9d9d9")
        self.status_text.grid(row=0, column=0, sticky="ew")
        status_scroll = ttk.Scrollbar(status_frame, orient="vertical",
                                      command=self.status_text.yview)
        status_scroll.grid(row=0, column=1, sticky="ns")
        self.status_text.configure(yscrollcommand=status_scroll.set)
        self.status_var.trace_add("write", self._update_status_text)

        self.hint = ttk.Label(
            self.body,
            text=_("HA также требует загруженной библиотеки "
                 "libdhcp_lease_cmds.so для обмена арендами."),
            foreground="#546e7a", wraplength=460, justify="left")
        self.hint.grid(row=5, column=0, columnspan=3, sticky="w", **PAD)

        self.body.columnconfigure(1, weight=1)
        self.body.rowconfigure(3, weight=1)

    def _update_status_text(self, *_):
        self.status_text.configure(state="normal")
        self.status_text.delete("1.0", "end")
        self.status_text.insert("1.0", self.status_var.get())
        self.status_text.configure(state="disabled")
        self.status_text.yview_moveto(0)

    def load(self, cfg: DhcpConfig, api_backend=None):
        self.monitor.backend = api_backend
        self.cfg = cfg
        self.ha0 = hamod.get_ha_config(cfg.dhcp)
        enabled = self.ha0 is not None
        self.enabled_var.set(enabled)
        if enabled:
            self.mode_var.set(self.ha0.get("mode", hamod.MODE_HOT_STANDBY))
            self.this_var.set(self.ha0.get("this-server-name", ""))
        else:
            self.mode_var.set(hamod.MODE_HOT_STANDBY)
            self.this_var.set("")
        self._refresh_peers()
        self._update_state()

    def _update_state(self):
        state = "normal" if self.enabled_var.get() else "disabled"
        self.apply_button.configure(state=state)
        self.tls_button.configure(state=state)
        for child in self.body.winfo_children():
            try:
                child.configure(state=state)
            except tk.TclError:
                pass  # у Frame/Label нет state

    def _toggle(self):
        if self.cfg is None:
            return
        if self.enabled_var.get():
            self.ha0 = hamod.enable_ha(self.cfg.dhcp)
            self.mode_var.set(self.ha0.get("mode", hamod.MODE_HOT_STANDBY))
        else:
            if not messagebox.askyesno(
                    _("Отключить HA"),
                    _("Удалить конфигурацию HA (libdhcp_ha.so)?\n"
                    "Прочие hook-библиотеки останутся без изменений.")):
                self.enabled_var.set(True)
                return
            hamod.disable_ha(self.cfg.dhcp)
            self.ha0 = None
        self._refresh_peers()
        self._update_state()
        self._notify()

    def _refresh_peers(self):
        self.tree.delete(*self.tree.get_children())
        self.monitor.restart()
        if not self.ha0:
            return
        for i, p in enumerate(hamod.peers_of(self.ha0)):
            af = p.get("auto-failover")
            af_str = "" if af is None else (_("да") if af else _("нет"))
            self.tree.insert("", "end", iid=str(i), values=(
                p.get("name", ""), p.get("url", ""),
                p.get("role", ""), af_str, _("● Неизвестно"), "—", "—"), tags=("unknown",))

    def _apply_meta(self):
        if self.ha0 is None:
            return
        mode = self.mode_var.get()
        ok, msg = hamod.validate_mode(mode)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg)
            return
        self.ha0["mode"] = mode
        this_name = self.this_var.get().strip()
        if this_name:
            self.ha0["this-server-name"] = this_name
        else:
            self.ha0.pop("this-server-name", None)
        self.monitor.restart()
        self._notify()

    def _edit_tls(self):
        if self.ha0 is None:
            return
        dlg = HaTlsDialog(self, self.ha0)
        self.wait_window(dlg)
        if dlg.result is not None:
            hamod.set_peer_tls(self.ha0, dlg.result)
            self.monitor.restart()
            self._notify()

    def _selected(self) -> Optional[int]:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _add_peer(self):
        if self.ha0 is None:
            return
        dlg = PeerDialog(self, self.mode_var.get(), ha_config=self.ha0)
        self.wait_window(dlg)
        if dlg.result:
            r = dlg.result
            hamod.add_peer(self.ha0, r["name"], r["url"], r["role"],
                           r.get("auto_failover"), tls=r.get("tls"))
            self._refresh_peers()
            self._notify()

    def _edit_peer(self):
        idx = self._selected()
        if idx is None or self.ha0 is None:
            return
        cur = hamod.peers_of(self.ha0)[idx]
        dlg = PeerDialog(self, self.mode_var.get(), initial={
            "name": cur.get("name", ""), "url": cur.get("url", ""),
            "role": cur.get("role", ""),
            "auto_failover": cur.get("auto-failover"),
            "tls": {key: cur[key] for key in hamod.TLS_KEYS if key in cur},
        }, ha_config=self.ha0)
        self.wait_window(dlg)
        if dlg.result:
            r = dlg.result
            hamod.update_peer(self.ha0, idx, r["name"], r["url"], r["role"],
                              r.get("auto_failover"), tls=r.get("tls"))
            self._refresh_peers()
            self._notify()

    def _del_peer(self):
        idx = self._selected()
        if idx is None or self.ha0 is None:
            return
        hamod.remove_peer(self.ha0, idx)
        self._refresh_peers()
        self._notify()


    def _render_status(self, statuses):
        peers = self.ha0.get("peers", []) if self.ha0 else []
        for i, peer in enumerate(peers):
            if not self.tree.exists(str(i)):
                continue
            status = statuses.get(peer.get("name"))
            online = status.online if status else None
            label, tag = ((_("● Доступен"), "online") if online is True else
                          (_("● Нет связи"), "offline") if online is False else
                          (_("● Неизвестно"), "unknown"))
            state = status.state if status and status.state else "—"
            if status and status.state and status.historical:
                state += _(" (последнее)")
            self.tree.set(str(i), "online", label)
            self.tree.set(str(i), "ha_state", state)
            self.tree.set(str(i), "age", status.age if status and status.age is not None else "—")
            self.tree.item(str(i), tags=(tag,))

    def stop_polling(self):
        self.monitor.stop()

    def destroy(self):
        self.stop_polling()
        super().destroy()


class HaTlsDialog(tk.Toplevel):
    """Edit TLS defaults of the current HA relationship without changing peers."""

    def __init__(self, master, ha_config):
        super().__init__(master)
        self.title(_("Общие TLS-параметры HA"))
        self.transient(master)
        self.ha_config = ha_config
        self.result = None
        self.tls_vars = {}
        labels = (_("CA (trust-anchor):"), _("Сертификат (cert-file):"),
                  _("Закрытый ключ (key-file):"))
        for i, (key, label) in enumerate(zip(hamod.TLS_KEYS, labels)):
            ttk.Label(self, text=label).grid(row=i, column=0, sticky="w", **PAD)
            var = tk.StringVar(value=ha_config.get(key, ""))
            self.tls_vars[key] = var
            ttk.Entry(self, textvariable=var, width=48).grid(
                row=i, column=1, sticky="ew", **PAD)
        ttk.Label(self, text=_(
            "Значения для текущей HA-группы. Партнёры наследуют их, если не задали "
            "собственное значение. Пути относятся к настраиваемому серверу Kea: "
            "его сертификату и закрытому ключу. CA — файл или каталог. "
            "Файлы нужно подготовить заранее."), wraplength=560,
            justify="left").grid(row=3, column=0, columnspan=2, sticky="w", **PAD)
        ttk.Label(self, text=_(
            "Пустые поля удаляют общие значения. Настройки отдельных партнёров сохраняются."),
            wraplength=560, justify="left").grid(row=4, column=0, columnspan=2, sticky="w", **PAD)
        buttons = ttk.Frame(self)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", **PAD)
        ttk.Button(buttons, text=_("Отмена"), command=self.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="OK", command=self._ok).pack(side="left")
        self.columnconfigure(1, weight=1)
        self.bind("<Escape>", lambda event: self.destroy())
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass

    def _ok(self):
        values = {key: var.get().strip() for key, var in self.tls_vars.items()
                  if var.get().strip()}
        peers = self.ha_config.get("peers", [])
        # Validate effective values, including per-field overrides and explicit empties.
        for peer in peers or [{}]:
            missing = hamod.tls_missing(peer.get("url", ""), peer, values)
            if missing:
                messagebox.showerror(_("Ошибка"),
                    _("TLS: {}. Не заполнено: {}").format(
                        peer.get("name") or _("Общие TLS-параметры HA"), ", ".join(missing)),
                    parent=self)
                return
        self.result = values
        self.destroy()


class PeerDialog(tk.Toplevel):
    """Диалог добавления/редактирования peer HA."""

    def __init__(self, master, mode: str,
                 initial: Optional[Dict[str, Any]] = None,
                 ha_config: Optional[Dict[str, Any]] = None):
        super().__init__(master)
        self.title(_("Партнёр HA"))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.mode = mode
        self.result: Optional[Dict[str, Any]] = None
        initial = initial or {}
        self.ha_config = ha_config or {}

        ttk.Label(self, text=_("Имя (name):")).grid(row=0, column=0, sticky="w", **PAD)
        self.name_var = tk.StringVar(value=initial.get("name", ""))
        e = ttk.Entry(self, textvariable=self.name_var, width=28)
        e.grid(row=0, column=1, **PAD)
        e.focus_set()

        ttk.Label(self, text="URL:").grid(row=1, column=0, sticky="w", **PAD)
        self.url_var = tk.StringVar(
            value=initial.get("url", "http://127.0.0.1:8000/"))
        ttk.Entry(self, textvariable=self.url_var, width=28).grid(
            row=1, column=1, **PAD)

        ttk.Label(self, text=_("Роль (role):")).grid(row=2, column=0, sticky="w", **PAD)
        self.role_var = tk.StringVar(value=initial.get("role", ""))
        roles = hamod.ROLES_BY_MODE.get(mode, hamod.ALL_ROLES)
        ttk.Combobox(self, textvariable=self.role_var, values=roles,
                     state="readonly", width=25).grid(row=2, column=1, **PAD)

        self.af_var = tk.StringVar(value=self._af_to_str(
            initial.get("auto_failover")))
        ttk.Label(self, text="auto-failover:").grid(
            row=3, column=0, sticky="w", **PAD)
        ttk.Combobox(self, textvariable=self.af_var,
                     values=[_("(не задано)"), _("да"), _("нет")],
                     state="readonly", width=25).grid(row=3, column=1, **PAD)

        self.tls_frame = ttk.LabelFrame(self, text=_("TLS для HA"))
        self.tls_frame.grid(row=4, column=0, columnspan=2, sticky="ew", **PAD)
        self.tls_vars = {}
        self.tls_inherit = {}
        self.tls_entries = {}
        tls = initial.get("tls", {})
        labels = (_("CA (trust-anchor):"), _("Сертификат (cert-file):"),
                  _("Закрытый ключ (key-file):"))
        for i, (key, label) in enumerate(zip(hamod.TLS_KEYS, labels)):
            ttk.Label(self.tls_frame, text=label).grid(row=i, column=0, sticky="w", **PAD)
            self.tls_vars[key] = tk.StringVar(value=tls.get(key, ""))
            self.tls_inherit[key] = tk.BooleanVar(value=key not in tls)
            entry = ttk.Entry(self.tls_frame, textvariable=self.tls_vars[key], width=40)
            entry.grid(row=i, column=1, sticky="ew", **PAD)
            self.tls_entries[key] = entry
            ttk.Checkbutton(self.tls_frame, text=_("Наследовать из настроек HA"),
                            variable=self.tls_inherit[key],
                            command=self._update_tls).grid(row=i, column=2, **PAD)
        self.tls_frame.columnconfigure(1, weight=1)
        ttk.Label(self.tls_frame, text=_(
            "Пути на настраиваемом сервере Kea. Сертификат и ключ — этого сервера, "
            "не партнёра. Файлы должны быть созданы заранее; они не загружаются. "
            "CA может быть файлом или каталогом."),
            wraplength=580, justify="left").grid(row=3, column=0, columnspan=3, sticky="w", **PAD)
        self.tls_status = tk.StringVar()
        ttk.Label(self.tls_frame, textvariable=self.tls_status, wraplength=580,
                  justify="left").grid(row=4, column=0, columnspan=3, sticky="w", **PAD)
        self.url_var.trace_add("write", lambda *_: self._update_tls())
        for var in self.tls_vars.values():
            var.trace_add("write", lambda *_: self._update_tls_status())
        self._update_tls()
        self.columnconfigure(1, weight=1)

        row = ttk.Frame(self)
        row.grid(row=5, column=0, columnspan=2, sticky="e", **PAD)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(side="right")
        self.bind("<Escape>", lambda e: self.destroy())

    def _tls_values(self):
        return {key: self.tls_vars[key].get().strip() for key in hamod.TLS_KEYS
                if not self.tls_inherit[key].get()}

    def _update_tls(self):
        # Keep overrides when switching URL schemes; explicit empty values matter.
        for key in hamod.TLS_KEYS:
            inherited = self.tls_inherit[key].get()
            self.tls_entries[key].configure(state="disabled" if inherited else "normal")
        self._update_tls_status()

    def _update_tls_status(self):
        values = self._tls_values()
        missing = hamod.tls_missing(self.url_var.get().strip(), values, self.ha_config)
        inherited = ["{}: {}".format(key, self.ha_config.get(key) or _("(не задано)"))
                     for key in hamod.TLS_KEYS if self.tls_inherit[key].get()]
        text = _("Общие значения: {}").format("; ".join(inherited)) if inherited else ""
        if missing:
            text += "\n" + _("Для TLS заполните: {}").format(", ".join(missing))
        self.tls_status.set(text.strip())

    @staticmethod
    def _af_to_str(val):
        if val is None:
            return _("(не задано)")
        return _("да") if val else _("нет")

    def _af_from_str(self):
        v = self.af_var.get()
        if v == _("да"):
            return True
        if v == _("нет"):
            return False
        return None

    def _ok(self):
        name = self.name_var.get().strip()
        url = self.url_var.get().strip()
        role = self.role_var.get().strip()
        if not name:
            messagebox.showerror(_("Ошибка"), _("Не задано имя peer"), parent=self)
            return
        ok, msg = hamod.validate_url(url)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg, parent=self)
            return
        ok, msg = hamod.validate_role(role, self.mode)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg, parent=self)
            return
        tls = self._tls_values()
        missing = hamod.tls_missing(url, tls, self.ha_config)
        if missing:
            messagebox.showerror(_("Ошибка"),
                                 _("Для TLS заполните: {}").format(", ".join(missing)), parent=self)
            return
        self.result = {"name": name, "url": url, "role": role,
                       "auto_failover": self._af_from_str(), "tls": tls}
        self.destroy()


# ==========================================================================
# Этап 6: client-classes (политики DHCP)
# ==========================================================================

class ClassesPanel(BasePanel):
    """Список классов клиентов и переход к их редактированию."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None

        ttk.Label(self, text=_("Классы клиентов (client-classes)"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)

        cols = ("name", "test", "opts")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=10)
        self.tree.heading("name", text=_("Имя класса"))
        self.tree.heading("test", text=_("Условие (test)"))
        self.tree.heading("opts", text=_("Опций"))
        self.tree.column("name", width=150)
        self.tree.column("test", width=280)
        self.tree.column("opts", width=60, anchor="center")
        self.tree.grid(row=1, column=0, sticky="nsew", **PAD)
        self.tree.bind("<Double-1>", lambda e: self._edit())

        btns = ttk.Frame(self)
        btns.grid(row=1, column=1, sticky="n", **PAD)
        ttk.Button(btns, text=_("Добавить…"), command=self._add).pack(
            fill="x", pady=2)
        ttk.Button(btns, text=_("Изменить…"), command=self._edit).pack(
            fill="x", pady=2)
        ttk.Button(btns, text=_("Опции класса…"), command=self._edit_options).pack(
            fill="x", pady=2)
        ttk.Button(btns, text=_("Удалить"), command=self._del).pack(
            fill="x", pady=2)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

    def load(self, cfg: DhcpConfig):
        self.cfg = cfg
        self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        if self.cfg is None:
            return
        for i, c in enumerate(classmod.classes_of(self.cfg.dhcp)):
            n_opts = len(c.get("option-data", []) or [])
            self.tree.insert("", "end", iid=str(i), values=(
                c.get("name", ""), c.get("test", ""), n_opts))

    def _selected(self) -> Optional[int]:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _add(self):
        if self.cfg is None:
            return
        dlg = ClassDialog(self)
        self.wait_window(dlg)
        if dlg.result:
            try:
                classmod.add_class(self.cfg.dhcp, dlg.result["name"],
                                   dlg.result.get("test"))
            except ValueError as exc:
                messagebox.showerror(_("Ошибка"), str(exc))
                return
            self._refresh()
            self._notify()

    def _edit(self):
        idx = self._selected()
        if idx is None or self.cfg is None:
            return
        cur = classmod.classes_of(self.cfg.dhcp)[idx]
        dlg = ClassDialog(self, initial={
            "name": cur.get("name", ""), "test": cur.get("test", "")})
        self.wait_window(dlg)
        if dlg.result:
            try:
                classmod.update_class(self.cfg.dhcp, idx, dlg.result["name"],
                                      dlg.result.get("test"))
            except (ValueError, IndexError) as exc:
                messagebox.showerror(_("Ошибка"), str(exc))
                return
            self._refresh()
            self._notify()

    def _edit_options(self):
        idx = self._selected()
        if idx is None or self.cfg is None:
            return
        cur = classmod.classes_of(self.cfg.dhcp)[idx]
        dlg = ClassOptionsDialog(self, self.cfg, cur)
        self.wait_window(dlg)
        self._refresh()
        self._notify()

    def _del(self):
        idx = self._selected()
        if idx is None or self.cfg is None:
            return
        name = classmod.classes_of(self.cfg.dhcp)[idx].get("name", "")
        if not messagebox.askyesno(
                _("Удаление"), _("Удалить класс {!r}?").format(name)):
            return
        classmod.remove_class(self.cfg.dhcp, idx)
        self._refresh()
        self._notify()


class ClassDialog(tk.Toplevel):
    """Диалог имени и test-выражения класса."""

    def __init__(self, master, initial: Optional[Dict[str, str]] = None):
        super().__init__(master)
        self.title(_("Класс клиентов"))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.result: Optional[Dict[str, str]] = None
        initial = initial or {}

        ttk.Label(self, text=_("Имя класса (name):")).grid(
            row=0, column=0, sticky="w", **PAD)
        self.name_var = tk.StringVar(value=initial.get("name", ""))
        e = ttk.Entry(self, textvariable=self.name_var, width=36)
        e.grid(row=0, column=1, **PAD)
        e.focus_set()

        ttk.Label(self, text=_("Условие (test):")).grid(
            row=1, column=0, sticky="nw", **PAD)
        self.test_txt = tk.Text(self, width=44, height=4, wrap="word")
        self.test_txt.grid(row=1, column=1, **PAD)
        self.test_txt.insert("1.0", initial.get("test", ""))

        ttk.Label(
            self,
            text=_("Пример: option[60].text == 'CiscoIPPhone'"),
            foreground="#546e7a").grid(row=2, column=1, sticky="w", **PAD)

        row = ttk.Frame(self)
        row.grid(row=3, column=0, columnspan=2, sticky="e", **PAD)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(side="right")
        self.bind("<Escape>", lambda e: self.destroy())

    def _ok(self):
        name = self.name_var.get().strip()
        ok, msg = classmod.validate_class_name(name)
        if not ok:
            messagebox.showerror(_("Ошибка"), msg, parent=self)
            return
        test = self.test_txt.get("1.0", "end").strip()
        self.result = {"name": name, "test": test}
        self.destroy()


class ClassOptionsDialog(tk.Toplevel):
    """Редактор option-data внутри класса (переиспользует OptionsPanel)."""

    def __init__(self, master, cfg: DhcpConfig, class_entry: Dict[str, Any]):
        super().__init__(master)
        self.title(_("Опции класса: {}").format(class_entry.get('name', '')))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.geometry("640x420")

        panel = OptionsPanel(self, on_change=lambda: None)
        panel.pack(fill="both", expand=True)
        panel.load(cfg, class_entry,
                   _("класс {}").format(class_entry.get('name', '')))

        ttk.Button(self, text=_("Закрыть"), command=self.destroy).pack(
            side="bottom", anchor="e", padx=8, pady=6)
        self.bind("<Escape>", lambda e: self.destroy())


# ==========================================================================
# Hook-библиотеки
# ==========================================================================

class HooksPanel(BasePanel):
    """Управление hook-библиотеками: загрузка/выгрузка и параметры.

    Список = встроенный каталог Kea + пользовательские имена (из ini).
    Загрузка = наличие записи в hooks-libraries конфига. Существование
    .so-файла не проверяется (через API это невозможно).
    """

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None

        ttk.Label(self, text=_("Hook-библиотеки"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", **PAD)

        ttk.Label(
            self,
            text=_("Отметьте библиотеки для загрузки. Они должны быть "
                   "установлены в системе — наличие файлов не проверяется."),
            foreground="#546e7a", wraplength=560, justify="left").grid(
            row=1, column=0, columnspan=3, sticky="w", **PAD)

        # каталог хуков
        dirbar = ttk.Frame(self)
        dirbar.grid(row=2, column=0, columnspan=3, sticky="we", **PAD)
        ttk.Label(dirbar, text=_("Каталог библиотек:")).pack(side="left")
        self.dir_var = tk.StringVar()
        ttk.Entry(dirbar, textvariable=self.dir_var, width=40).pack(
            side="left", padx=4)
        ttk.Button(dirbar, text=_("Применить путь"),
                   command=self._apply_dir).pack(side="left")

        # таблица хуков
        cols = ("load", "name", "desc", "params")
        self.tree = ttk.Treeview(self, columns=cols, show="headings",
                                 height=14)
        self.tree.heading("load", text=_("Загрузить"))
        self.tree.heading("name", text=_("Библиотека"))
        self.tree.heading("desc", text=_("Назначение"))
        self.tree.heading("params", text=_("Параметры"))
        self.tree.column("load", width=80, anchor="center")
        self.tree.column("name", width=190)
        self.tree.column("desc", width=210)
        self.tree.column("params", width=220, anchor="w")
        self.tree.grid(row=3, column=0, columnspan=2, sticky="nsew", **PAD)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-1>", lambda e: self._edit_params())
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_requirements())
        self.tree.tag_configure("invalid", foreground="#b02b28")

        btns = ttk.Frame(self)
        btns.grid(row=3, column=2, sticky="n", **PAD)
        ttk.Button(btns, text=_("Параметры…"),
                   command=self._edit_params).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Добавить свой…"),
                   command=self._add_custom).pack(fill="x", pady=2)
        ttk.Button(btns, text=_("Удалить свой"),
                   command=self._del_custom).pack(fill="x", pady=2)

        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var,
                  foreground="#546e7a").grid(
            row=4, column=0, columnspan=3, sticky="w", **PAD)

        self.requirements_var = tk.StringVar()
        ttk.Label(self, textvariable=self.requirements_var, wraplength=620,
                  justify="left").grid(row=5, column=0, columnspan=3, sticky="w", **PAD)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

    # -- данные -----------------------------------------------------------

    def load(self, cfg: DhcpConfig):
        self.cfg = cfg
        self.dir_var.set(settings.get_hooks_dir())
        self._refresh()

    def _all_hook_names(self):
        """Имена хуков: встроенные + пользовательские + реально загруженные."""
        names = [h.filename for h in hooksmod.KNOWN_HOOKS]
        for n in settings.get_custom_hooks():
            if n not in names:
                names.append(n)
        # хуки, загруженные в конфиг, но неизвестные — тоже показать
        for n in hooksmod.loaded_hooks(self.cfg.dhcp):
            if n not in names:
                names.append(n)
        return names

    def _refresh(self):
        selected = self._selected()
        self.tree.delete(*self.tree.get_children())
        if self.cfg is None:
            return
        for name in self._all_hook_names():
            hd = hooksmod.known_by_name(name)
            loaded = hooksmod.is_loaded(self.cfg.dhcp, name)
            applicable = hd.dhcp_applicable if hd else True
            desc = hd.label if hd else _("пользовательская библиотека")
            check = "☑" if loaded else "☐"
            if not applicable:
                check = "—"  # неактивна (например, D2-хук)
            entry = hooksmod.find_entry(self.cfg.dhcp, name)
            issues = hooksmod.parameter_errors(name, entry) if loaded else []
            pstr = (_("Ошибка: {} ").format("; ".join(issues)) if issues else "") + hooksmod.parameter_requirement(name)
            self.tree.insert("", "end", iid=name,
                             values=(check, name, desc, pstr),
                             tags=("invalid",) if issues else ())
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
        self._show_requirements()
        self._update_status()

    def _show_requirements(self):
        name = self._selected()
        if not name:
            self.requirements_var.set("")
            return
        entry = hooksmod.find_entry(self.cfg.dhcp, name)
        issues = hooksmod.parameter_errors(name, entry) if entry else []
        self.requirements_var.set(name + ": " + hooksmod.parameter_requirement(name)
                                  + ("\n" + "; ".join(issues) if issues else ""))

    def _update_status(self):
        n = len(hooksmod.loaded_hooks(self.cfg.dhcp)) if self.cfg else 0
        self.status_var.set(_("Загружено библиотек: {}").format(n))

    # -- взаимодействие ---------------------------------------------------

    def _selected(self) -> Optional[str]:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _on_click(self, event):
        # клик по колонке «Загрузить» переключает состояние
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        name = self.tree.identify_row(event.y)
        if name:
            self._toggle(name)

    def _toggle(self, name: str):
        if self.cfg is None:
            return
        hd = hooksmod.known_by_name(name)
        if hd and not hd.dhcp_applicable:
            messagebox.showinfo(
                _("Недоступно"),
                _("Библиотека {} не настраивается в DHCP-сервере.\n{}")
                .format(name, hd.note))
            return
        if name == "libdhcp_ha.so":
            messagebox.showinfo(
                _("HA"),
                _("HA настраивается на вкладке «Высокая доступность (HA)»."))
            return
        if hooksmod.is_loaded(self.cfg.dhcp, name):
            hooksmod.disable(self.cfg.dhcp, name)
        else:
            hooksmod.enable(self.cfg.dhcp, name, self.dir_var.get().strip()
                            or hooksmod.DEFAULT_HOOKS_DIR)
            entry = hooksmod.find_entry(self.cfg.dhcp, name)
            issues = hooksmod.parameter_errors(name, entry)
            if issues:
                messagebox.showinfo(_("Параметры"),
                    _("{}: {}\nОткройте «Параметры…». До исправления конфигурация не будет сохранена.").format(
                        name, "; ".join(issues)))
        self._refresh()
        self._notify()

    def _apply_dir(self):
        directory = self.dir_var.get().strip()
        settings.set_hooks_dir(directory)
        # обновить путь у всех уже загруженных известных/пользовательских хуков
        if self.cfg is not None and directory:
            for name in hooksmod.loaded_hooks(self.cfg.dhcp):
                if name != "libdhcp_ha.so":
                    hooksmod.set_library_path(self.cfg.dhcp, name, directory)
            self._notify()
        messagebox.showinfo(_("Готово"), _("Путь к библиотекам сохранён."))

    def _edit_params(self):
        name = self._selected()
        if name is None or self.cfg is None:
            return
        if not hooksmod.is_loaded(self.cfg.dhcp, name):
            messagebox.showinfo(
                _("Параметры"),
                _("Сначала загрузите библиотеку (отметьте «Загрузить»)."))
            return
        if name == "libdhcp_ha.so":
            messagebox.showinfo(
                _("HA"),
                _("Параметры HA задаются на вкладке «Высокая доступность»."))
            return
        cur = hooksmod.get_parameters(self.cfg.dhcp, name) or {}
        dlg = HookParamsDialog(self, name, cur)
        self.wait_window(dlg)
        if dlg.result is not None:
            hooksmod.set_parameters(self.cfg.dhcp, name, dlg.result)
            self._refresh()
            self._notify()

    def _add_custom(self):
        from tkinter import simpledialog
        name = simpledialog.askstring(
            _("Своя библиотека"),
            _("Имя файла библиотеки (например, libdhcp_custom.so):"),
            parent=self)
        if not name:
            return
        name = name.strip()
        if not name.endswith(".so"):
            messagebox.showerror(_("Ошибка"),
                                 _("Имя должно оканчиваться на .so"))
            return
        custom = settings.get_custom_hooks()
        if name not in custom:
            custom.append(name)
            settings.set_custom_hooks(custom)
        self._refresh()

    def _del_custom(self):
        name = self._selected()
        if name is None:
            return
        if hooksmod.known_by_name(name) is not None:
            messagebox.showinfo(
                _("Удаление"),
                _("Встроенные библиотеки из списка не удаляются."))
            return
        custom = [n for n in settings.get_custom_hooks() if n != name]
        settings.set_custom_hooks(custom)
        # если была загружена — выгрузим из конфига
        if self.cfg is not None and hooksmod.is_loaded(self.cfg.dhcp, name):
            hooksmod.disable(self.cfg.dhcp, name)
            self._notify()
        self._refresh()


class HookParamsDialog(tk.Toplevel):
    """Редактор parameters хука в виде JSON-текста (generic)."""

    def __init__(self, master, name: str, params: Dict[str, Any]):
        super().__init__(master)
        self.title(_("Параметры: {}").format(name))
        self.transient(master)
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass
        self.result: Optional[Dict[str, Any]] = None
        self.hook_name = name

        ttk.Label(self, text=_("Параметры библиотеки в формате JSON:")).pack(
            anchor="w", padx=8, pady=(8, 2))
        self.txt = tk.Text(self, width=54, height=14, wrap="none")
        self.txt.pack(fill="both", expand=True, padx=8)
        import json as _json
        self.txt.insert("1.0", _json.dumps(params, ensure_ascii=False,
                                           indent=2) if params else "{\n}")

        ttk.Label(
            self,
            text=hooksmod.parameter_requirement(name),
            foreground="#546e7a", wraplength=420, justify="left").pack(
            anchor="w", padx=8, pady=2)

        row = ttk.Frame(self)
        row.pack(fill="x", padx=8, pady=6)
        ttk.Button(row, text="OK", command=self._ok).pack(side="right", padx=4)
        ttk.Button(row, text=_("Отмена"), command=self.destroy).pack(
            side="right")
        self.bind("<Escape>", lambda e: self.destroy())

    def _ok(self):
        import json as _json
        raw = self.txt.get("1.0", "end").strip()
        if not raw:
            raw = "{}"
        try:
            data = _json.loads(raw)
        except _json.JSONDecodeError as exc:
            messagebox.showerror(_("Ошибка"),
                                 _("Некорректный JSON: {}").format(exc),
                                 parent=self)
            return
        if not isinstance(data, dict):
            messagebox.showerror(_("Ошибка"),
                                 _("Параметры должны быть JSON-объектом {}"),
                                 parent=self)
            return
        issues = hooksmod.parameter_errors(self.hook_name, {"parameters": data})
        if issues:
            messagebox.showerror(_("Ошибка"), "\n".join(issues), parent=self)
            return
        self.result = data
        self.destroy()


# ==========================================================================
# Мониторинг (статистика)
# ==========================================================================

class MonitoringPanel(BasePanel):
    """Мониторинг метрик Kea в реальном времени.

    Dashboard с ключевыми показателями + детальная таблица всех метрик.
    Автообновление с настраиваемым интервалом (только пока панель активна).
    Только для API-режима.
    """

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.cfg: Optional[DhcpConfig] = None
        self.backend = None  # ApiBackend
        self._poll_id = None  # ID задачи after() для отмены
        self._result_after = None
        self._request_cancel = None
        self._loading = False
        self._active = False
        self._prev_snapshot: Optional[statmod.Snapshot] = None
        self._curr_snapshot: Optional[statmod.Snapshot] = None
        self._interval_sec = 10  # дефолтный интервал

        ttk.Label(self, text=_("Мониторинг"),
                  font=("TkDefaultFont", 13, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **PAD)

        # панель управления (интервал + кнопка обновить)
        controls = ttk.Frame(self)
        controls.grid(row=1, column=0, columnspan=2, sticky="we", **PAD)
        ttk.Label(controls, text=_("Интервал обновления:")).pack(side="left")
        self.interval_var = tk.StringVar(value="10 сек")
        intervals = ["5 сек", "10 сек", "30 сек", "1 мин", _("вручную")]
        combo = ttk.Combobox(controls, textvariable=self.interval_var,
                             values=intervals, state="readonly", width=12)
        combo.pack(side="left", padx=4)
        combo.bind("<<ComboboxSelected>>", lambda e: self._change_interval())
        self.refresh_button = ttk.Button(controls, text=_("Обновить сейчас"),
                                         command=self._refresh_now)
        self.refresh_button.pack(side="left", padx=4)
        self.status_var = tk.StringVar()
        ttk.Label(controls, textvariable=self.status_var,
                  foreground="#546e7a").pack(side="left", padx=8)

        # dashboard (верхняя часть с карточками)
        dash = ttk.LabelFrame(self, text=_("Ключевые показатели"))
        dash.grid(row=2, column=0, columnspan=2, sticky="we", **PAD)
        self._build_dashboard(dash)

        # детальная таблица (все метрики)
        table_frame = ttk.LabelFrame(self, text=_("Все метрики"))
        table_frame.grid(row=3, column=0, columnspan=2, sticky="nsew", **PAD)
        self._build_table(table_frame)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

    def _build_dashboard(self, parent):
        """Карточки с ключевыми показателями + мини-график."""
        # 4 карточки в ряд: пакеты, адреса, ошибки, топ-подсеть
        cards = ttk.Frame(parent)
        cards.pack(fill="x", padx=4, pady=4)
        for i in range(4):
            cards.columnconfigure(i, weight=1, uniform="card")

        self.card_packets = self._card(cards, _("Пакеты получено"), "—")
        self.card_packets.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)

        self.card_addresses = self._card(cards, _("Адресов выдано"), "—")
        self.card_addresses.grid(row=0, column=1, sticky="nsew", padx=2, pady=2)

        self.card_errors = self._card(cards, _("Ошибки (NAK)"), "—")
        self.card_errors.grid(row=0, column=2, sticky="nsew", padx=2, pady=2)

        self.card_top = self._card(cards, _("Топ-подсеть"), "—")
        self.card_top.grid(row=0, column=3, sticky="nsew", padx=2, pady=2)

        # мини-график динамики (пакеты/сек) — если доступен matplotlib
        self._chart_rates = []  # история значений rate
        self._chart = None
        self._chart_canvas = None
        self._init_chart(parent)

    def _init_chart(self, parent):
        """Инициализировать matplotlib-график (мягкая деградация)."""
        try:
            import matplotlib
            matplotlib.use("TkAgg")
            from matplotlib.figure import Figure
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        except Exception:  # noqa: BLE001 — matplotlib недоступен
            return
        fig = Figure(figsize=(6, 1.6), dpi=72)
        self._chart_ax = fig.add_subplot(111)
        self._chart_ax.set_title(_("Пакетов/сек"), fontsize=9)
        self._chart_ax.tick_params(labelsize=7)
        fig.tight_layout()
        canvas = FigureCanvasTkAgg(fig, master=parent)
        canvas.get_tk_widget().pack(fill="x", padx=4, pady=(0, 4))
        self._chart = fig
        self._chart_canvas = canvas

    def _update_chart(self, rate: Optional[float]):
        """Добавить точку в график и перерисовать."""
        if self._chart is None or rate is None:
            return
        self._chart_rates.append(rate)
        # держим последние 30 точек
        if len(self._chart_rates) > 30:
            self._chart_rates = self._chart_rates[-30:]
        self._chart_ax.clear()
        self._chart_ax.set_title(_("Пакетов/сек"), fontsize=9)
        self._chart_ax.tick_params(labelsize=7)
        self._chart_ax.plot(self._chart_rates, color="#1565c0", linewidth=1.5)
        self._chart_ax.fill_between(
            range(len(self._chart_rates)), self._chart_rates,
            color="#1565c0", alpha=0.15)
        self._chart_ax.set_ylim(bottom=0)
        try:
            self._chart_canvas.draw_idle()
        except Exception:  # noqa: BLE001
            pass

    def _card(self, parent, title: str, value: str) -> ttk.Frame:
        """Создать карточку dashboard."""
        frame = ttk.Frame(parent, relief="solid", borderwidth=1)
        ttk.Label(frame, text=title, font=("TkDefaultFont", 9),
                  foreground="#546e7a").pack(anchor="w", padx=4, pady=(4, 0))
        lbl = ttk.Label(frame, text=value, font=("TkDefaultFont", 14, "bold"))
        lbl.pack(anchor="w", padx=4, pady=(0, 4))
        frame._value_label = lbl  # сохраним ссылку для обновления
        return frame

    def _build_table(self, parent):
        """Детальная таблица метрик."""
        # фильтр по имени
        filter_frame = ttk.Frame(parent)
        filter_frame.pack(fill="x", padx=4, pady=2)
        ttk.Label(filter_frame, text=_("Фильтр:")).pack(side="left")
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self._apply_filter())
        ttk.Entry(filter_frame, textvariable=self.filter_var, width=30).pack(
            side="left", padx=4)

        cols = ("name", "value", "timestamp")
        self.tree = ttk.Treeview(parent, columns=cols, show="tree headings",
                                 height=12)
        self.tree.heading("#0", text=_("Группа"))
        self.tree.heading("name", text=_("Метрика"))
        self.tree.heading("value", text=_("Значение"))
        self.tree.heading("timestamp", text=_("Обновлено"))
        self.tree.column("#0", width=120)
        self.tree.column("name", width=280)
        self.tree.column("value", width=100, anchor="e")
        self.tree.column("timestamp", width=100)
        self.tree.pack(fill="both", expand=True, padx=4, pady=2)

    # -- данные -----------------------------------------------------------

    def load(self, cfg: DhcpConfig, backend):
        self.stop_polling()
        self.cfg = cfg
        self.backend = backend
        self._prev_snapshot = self._curr_snapshot = None
        self._chart_rates.clear()
        if self._chart is not None:
            self._chart_ax.clear()
            self._chart_ax.set_title(_("Пакетов/сек"), fontsize=9)
            self._chart_canvas.draw_idle()
        self.tree.delete(*self.tree.get_children())
        for card in (self.card_packets, self.card_addresses, self.card_errors, self.card_top):
            card._value_label.config(text="—", foreground="")
        # проверка режима API
        if not hasattr(backend, "kind") or backend.kind != "api":
            self._show_not_available()
            return
        self._active = True
        self._refresh_now()

    def _show_not_available(self):
        """Заглушка для файлового режима."""
        self.status_var.set(_("Доступно только при подключении к API"))
        for w in (self.card_packets, self.card_addresses, self.card_errors,
                  self.card_top):
            w._value_label.config(text="—", foreground="#9e9e9e")

    def _refresh_now(self):
        """Start one request; only the Tk thread consumes its result."""
        if not self._active or self._loading or self.backend is None or self.cfg is None:
            return
        ep = self.backend.ep_v4 if self.cfg.family == 4 else self.backend.ep_v6
        if ep is None:
            self.status_var.set(_("Служба не подключена"))
            return
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        self._loading = True
        self.refresh_button.configure(state="disabled")
        self.status_var.set(_("Получение статистики…"))
        result_queue = queue.Queue(maxsize=1)
        cancel = threading.Event()
        self._request_cancel = cancel

        def worker():
            if cancel.is_set():
                return
            try:
                import time
                resp = ep.client(timeout=8).send_command("statistic-get-all")
                snapshot = statmod.Snapshot(time.time(), statmod.parse_stat_response(resp))
                result_queue.put((snapshot, None))
            except Exception as exc:
                result_queue.put((None, exc))

        def receive():
            if cancel.is_set() or self._request_cancel is not cancel:
                return
            self._result_after = None
            try:
                snapshot, error = result_queue.get_nowait()
            except queue.Empty:
                self._result_after = self.after(50, receive)
                return
            self._loading = False
            self._request_cancel = None
            self.refresh_button.configure(state="normal")
            import time
            try:
                if error is not None:
                    raise error
                self._prev_snapshot = self._curr_snapshot
                self._curr_snapshot = snapshot
                self._update_ui()
                self.status_var.set(_("Обновлено: {}").format(time.strftime("%H:%M:%S")))
            except Exception as exc:
                self.status_var.set(_("Ошибка: {}").format(str(exc)[:60]))
            self._schedule_poll()

        threading.Thread(target=worker, daemon=True).start()
        self._result_after = self.after(50, receive)

    def _update_ui(self):
        """Обновить dashboard и таблицу на основе текущего снимка."""
        if self._curr_snapshot is None:
            return
        snap = self._curr_snapshot
        m = snap.metrics

        # карточка: пакеты получено
        key_pkt = "pkt4-received" if self.cfg.family == 4 else "pkt6-received"
        total_pkt = snap.get(key_pkt, 0)
        rate_pkt = statmod.compute_rate(self._prev_snapshot, snap, key_pkt)
        if rate_pkt is not None:
            self.card_packets._value_label.config(
                text=f"{total_pkt} (↑{rate_pkt:.1f}/сек)")
        else:
            self.card_packets._value_label.config(text=str(total_pkt))
        # обновляем мини-график динамики пакетов
        self._update_chart(rate_pkt)

        # карточка: адреса
        assigned = snap.get("assigned-addresses", 0)
        total_addr = snap.get("total-addresses", 0)
        if total_addr > 0:
            pct = (float(assigned) / float(total_addr)) * 100
            self.card_addresses._value_label.config(
                text=f"{assigned}/{total_addr} ({pct:.1f}%)")
        else:
            self.card_addresses._value_label.config(text=str(assigned))

        # карточка: ошибки (NAK)
        nak_key = "pkt4-nak-sent" if self.cfg.family == 4 else "pkt6-reply-sent"
        nak = snap.get(nak_key, 0)
        self.card_errors._value_label.config(text=str(nak))

        # карточка: топ-подсеть
        top = statmod.top_subnet_by_usage(m)
        if top:
            sid, pct = top
            self.card_top._value_label.config(
                text=f"subnet[{sid}] {pct:.1f}%")
        else:
            self.card_top._value_label.config(text="—")

        # таблица
        self._refresh_table()

    def _refresh_table(self):
        """Обновить детальную таблицу метрик."""
        self.tree.delete(*self.tree.get_children())
        if self._curr_snapshot is None:
            return
        snap = self._curr_snapshot
        groups = statmod.group_metrics(snap.metrics)
        filt = self.filter_var.get().strip().lower()

        for gname, items in [("Пакеты", groups["packets"]),
                             ("Адреса", groups["addresses"]),
                             ("Подсети", groups["subnets"]),
                             ("Прочее", groups["other"])]:
            if not items:
                continue
            gid = self.tree.insert("", "end", text=gname, open=True)
            for name, val in items:
                if filt and filt not in name.lower():
                    continue
                self.tree.insert(gid, "end", values=(name, val, ""))

    def _apply_filter(self):
        """Применить фильтр по имени метрики."""
        self._refresh_table()

    # -- автообновление ---------------------------------------------------

    def _change_interval(self):
        """Изменить интервал обновления."""
        txt = self.interval_var.get()
        if "5" in txt:
            self._interval_sec = 5
        elif "10" in txt:
            self._interval_sec = 10
        elif "30" in txt:
            self._interval_sec = 30
        elif "1" in txt or "мин" in txt.lower():
            self._interval_sec = 60
        else:
            self._interval_sec = 0  # вручную
        self._schedule_poll()

    def _schedule_poll(self):
        """Запланировать следующий опрос."""
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        if self._active and not self._loading and self._interval_sec > 0:
            self._poll_id = self.after(self._interval_sec * 1000,
                                       self._do_poll)

    def _do_poll(self):
        """Callback автообновления."""
        self._poll_id = None
        self._refresh_now()

    def stop_polling(self):
        """Остановить автообновление (вызывается при переключении панели)."""
        self._active = False
        if self._request_cancel is not None:
            self._request_cancel.set()
            self._request_cancel = None
        if self._result_after is not None:
            self.after_cancel(self._result_after)
            self._result_after = None
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        self._loading = False
        self.refresh_button.configure(state="normal")

    def destroy(self):
        self.stop_polling()
        super().destroy()


class ReservationOptionsDialog(tk.Toplevel):
    """Edit a private copy; cancel never changes the reservation."""
    def __init__(self, master, cfg, entry):
        import copy
        super().__init__(master)
        self.title(_("DHCP-опции резервирования"))
        self.transient(master)
        self.result = False
        self.entry = entry
        self.pending = copy.deepcopy(entry)
        self.geometry("860x440")
        self.panel = OptionsPanel(self)
        self.panel.pack(fill="both", expand=True)
        self.panel.load(cfg, self.pending, _("резервирование"))
        buttons = ttk.Frame(self, padding=8)
        buttons.pack(fill="x")
        ttk.Button(buttons, text=_("Отмена"), command=self.destroy).pack(side="right")
        ttk.Button(buttons, text=_("Применить"), command=self.apply).pack(side="right", padx=6)
        self.bind("<Escape>", lambda e: self.destroy())
        self.wait_visibility()
        self.grab_set()

    def apply(self):
        self.entry["option-data"] = self.pending.get("option-data", [])
        self.result = True
        self.destroy()
