"""Background HA status polling. Worker threads never access Tk widgets."""

import copy
import queue
import threading
import time

from ..model import ha_status
from ..util import ctrlsocket


class HaStatusMonitor:
    INTERVAL_MS = 5000

    def __init__(self, panel):
        self.panel = panel
        self.backend = None
        self.after_id = None
        self.generation = 0
        self.busy = False
        self.stopped = False

    def stop(self):
        self.stopped = True
        self.generation += 1
        self.busy = False
        if self.after_id is not None:
            self.panel.after_cancel(self.after_id)
            self.after_id = None

    def restart(self):
        self.stop()
        self.stopped = False
        self.refresh()

    def refresh(self):
        if self.stopped or self.busy:
            return
        if self.after_id is not None:
            self.panel.after_cancel(self.after_id)
            self.after_id = None
        panel = self.panel
        panel._render_status({})
        if panel.ha0 is None:
            panel.status_var.set(_("HA не настроена."))
            return
        cfg = panel.cfg
        if self.backend is not None:
            endpoint = self.backend.ep_v4 if cfg.family == 4 else self.backend.ep_v6
            if endpoint is None:
                panel.status_var.set(_("API-эндпоинт этой службы не задан."))
                return
            client = endpoint.client(timeout=5)
        else:
            path = ctrlsocket.guess_socket_path(cfg.dhcp)
            if not path:
                panel.status_var.set(_("Для состояния HA подключитесь по API или настройте локальный UNIX control-socket."))
                return
            client = ctrlsocket.KeaControlSocket(path, timeout=5)
        expected = copy.deepcopy(panel.ha0)
        family = cfg.family
        generation = self.generation
        self.busy = True
        panel.status_var.set(_("Получение состояния HA…"))
        results = queue.Queue()

        def worker():
            try:
                results.put((ha_status.read_status(client, family, expected,
                             cancelled=lambda: self.stopped or generation != self.generation), None))
            except Exception as exc:
                results.put(({}, str(exc)))

        def receive():
            self.after_id = None
            if self.stopped or generation != self.generation:
                return
            try:
                statuses, error = results.get_nowait()
            except queue.Empty:
                self.after_id = panel.after(50, receive)
                return
            self.busy = False
            if panel.ha0 != expected:
                self.restart()
                return
            panel._render_status(statuses)
            panel.status_var.set(
                _("Состояние HA неизвестно: {}").format(error) if error else
                _("Обновлено {}. Опрос каждые 5 с; связь с партнёром — по данным выбранного сервера.").format(time.strftime("%H:%M:%S")))
            self.after_id = panel.after(self.INTERVAL_MS, self.refresh)

        threading.Thread(target=worker, daemon=True).start()
        self.after_id = panel.after(50, receive)
