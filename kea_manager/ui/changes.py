"""Modal review of the exact target and configuration changes before saving."""

import tkinter as tk
from tkinter import ttk


class ChangesDialog(tk.Toplevel):
    def __init__(self, master, diff, explanation, action):
        super().__init__(master)
        self.title(_("Просмотр изменений"))
        self.geometry("850x580")
        self.minsize(580, 350)
        self.transient(master)
        self.result = False
        description = ttk.Label(self, text=explanation, wraplength=800, justify="left")
        description.pack(fill="x", padx=12, pady=10)
        description.bind("<Configure>", lambda event: description.configure(wraplength=max(100, event.width)))
        frame = ttk.Frame(self)
        self.text = tk.Text(frame, wrap="none", font="TkFixedFont")
        ybar = ttk.Scrollbar(frame, command=self.text.yview)
        xbar = ttk.Scrollbar(frame, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.text.tag_configure("added", foreground="#16733c")
        self.text.tag_configure("removed", foreground="#ad2323")
        self.text.tag_configure("location", foreground="#205ba7")
        for line in (diff or _("Изменений в содержимом конфигурации нет.")).splitlines(keepends=True):
            tag = "added" if line.startswith("+") else "removed" if line.startswith("-") else "location"
            self.text.insert("end", line, (tag,) if line[:1] in ("+", "-", "@") else ())
        self.text.configure(state="disabled")
        buttons = ttk.Frame(self)
        # Reserve button space before the expanding text area, even in a small window.
        buttons.pack(side="bottom", fill="x", padx=12, pady=10)
        self.confirm_button = ttk.Button(buttons, text=action, command=self._confirm)
        self.confirm_button.pack(side="right", padx=4)
        self.cancel_button = ttk.Button(buttons, text=_("Отмена"), command=self.destroy)
        self.cancel_button.pack(side="right", padx=4)
        frame.pack(fill="both", expand=True, padx=12)
        self.bind("<Escape>", lambda event: self.destroy())
        self.wait_visibility()
        self.grab_set()
        self.cancel_button.focus_set()

    def _confirm(self):
        self.result = True
        self.destroy()
