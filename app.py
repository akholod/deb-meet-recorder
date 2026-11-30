"""Meet Recorder: record calls (mic + call app), transcribe locally, summarize with Claude."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLibUnix", "2.0")
import json, os, queue, re, shutil, signal, subprocess, sys, threading, time
from datetime import datetime
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, GLibUnix, Gtk

import autostart
from calls import CallsWatcher, mic_users, prompt_for
from projects import Projects, is_meeting_dir, list_meetings
from transcribe import engine_for
import clean
from templates import Templates, meeting_terms, project_for, title_for
from terms import merge as merge_terms, parse_terms
from retention import expired_audio, has_audio, parse_days, unique_meetings
from recorder import Recorder, cleanup, die_with_parent
from tray import Tray

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("MEETREC_DIR", Path.home() / "Meetings"))
VENV_PY = Path.home() / ".local/share/meet-rec/venv/bin/python"   # requirements.txt
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "meet-rec.json"
LANGS = ["ru", "uk", "en", "auto"]
SUMMARY_PROMPT = """Ниже транскрипт созвона. «Я» — владелец записи, «Собеседники» — остальные участники.
Транскрипт сделан автоматически и может содержать ошибки распознавания — исправляй их по смыслу.
Напиши на языке встречи в Markdown:
## Кратко
2–4 предложения.
## Обсудили
Ключевые темы списком.
## Решения
## Action items
- [ ] кто — что — срок (если звучал)
## Открытые вопросы
Пустые разделы опускай. Ничего не выдумывай."""


def atomic_write(path, text):
    """A crash or a full disk mid-write must not leave a half-written file behind."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def fmt_dur(sec):
    m = int(sec) // 60
    return f"{m // 60} ч {m % 60} мин" if m >= 60 else f"{m} мин"


class Meeting:
    def __init__(self, path):
        self.path = path
        try:
            self.meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.meta = {}

    title = property(lambda s: s.meta.get("title") or "Без названия")
    transcript = property(lambda s: s.path / "transcript.md")
    summary = property(lambda s: s.path / "summary.md")
    clean = property(lambda s: s.path / "transcript.clean.md")   # Claude's corrected copy

    def save(self):
        atomic_write(self.path / "meta.json", json.dumps(self.meta, ensure_ascii=False, indent=1))

    def subtitle(self, job=None):
        try:
            started = datetime.fromisoformat(self.meta["started"])
        except (KeyError, TypeError, ValueError):   # a hand-edited date must not break the list
            started = None
        parts = [started.strftime("%d.%m.%Y %H:%M")] if started else []
        if "duration_s" in self.meta:
            parts.append(fmt_dur(self.meta["duration_s"]))
        if job:
            parts.append(job)
        elif self.summary.exists():
            parts.append("✓ саммари")
        elif self.transcript.exists():
            parts.append("✓ транскрипт")
        else:
            parts.append("нет транскрипта")
        if not has_audio(self.path):
            parts.append("аудио удалено" if self.meta.get("audio_deleted") else "нет аудио")
        return " · ".join(parts)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Meet Recorder", default_width=1000, default_height=700)
        self.cfg = self.load_cfg()
        # Copy an unreadable config before anything can save over it; keep deletion off even
        # after the next save rewrites the config.
        self.cfg_copy = self.keep_unreadable_cfg() if self.cfg_unreadable else None
        if self.cfg_unreadable:
            self.cfg["audio_days"] = 0
        self.projects = Projects(ROOT, self.cfg)
        self.templates = Templates(self.cfg.get("templates"), LANGS)
        self.templates.forget_default(self.projects.moved_from)
        self._applied_tpl = None   # name of the template the dropdowns were last set from
        self._filling_projects = False
        default = Path(self.projects.default)
        if not default.exists() and default.parent.is_dir():
            default.mkdir()   # first run; a missing parent = disk not mounted: stays unavailable
        self.recorder = self.rec_meeting = None
        self.rec_started = 0.0
        self.rows, self.job_text, self.pending, self.job_errors = {}, {}, {}, {}
        self.jobs, self.proc = queue.Queue(), None
        self.current = None
        self.tick_id = None
        self.quit_when_idle = False
        cleanup()   # streams left in our sink by a crashed run go back to the speakers
        threading.Thread(target=self.worker, daemon=True).start()
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):   # logout, kill, Ctrl+C
            GLibUnix.signal_add(GLib.PRIORITY_HIGH, sig, self.on_signal)

        self.toasts = Adw.ToastOverlay()
        self.split = Adw.NavigationSplitView(sidebar=self.build_sidebar(), content=self.build_content())
        self.toasts.set_child(self.split)
        self.set_content(self.toasts)
        self.connect("close-request", self.on_close)
        # A disk mounted or a folder fixed while hidden: re-check projects when the window shows.
        self.connect("notify::is-active", lambda w, _p: w.is_active() and w.fill_projects())
        conn = app.get_dbus_connection()
        self.tray = Tray(conn, lambda: self.on_record(None), self.show_window, self.quit_request) \
            if conn and Tray.available(conn) else None
        self.setup_call_detection(app)
        self.fill_projects()
        self.reload()
        # At start, then once per calendar day while living in the tray. Checked hourly: the
        # monotonic clock behind timeout_add_seconds stops while the laptop sleeps.
        self.cleanup_day = None
        if self.cfg_unreadable:
            GLib.idle_add(self.warn, f"Настройки {CONFIG} не прочитались — автоудаление аудио выключено"
                                     + (f"; прежний файл сохранён как {self.cfg_copy}" if self.cfg_copy else ""))
        GLib.idle_add(self.daily_cleanup)
        GLib.timeout_add_seconds(3600, self.daily_cleanup)

    # ---------- call detection ----------
    def setup_call_detection(self, app):
        self.watcher = CallsWatcher()
        detect = Gio.SimpleAction.new_stateful("detect-calls", None,
                                               GLib.Variant("b", self.cfg.get("detect_calls", True)))
        detect.connect("change-state", self.on_detect_toggle)
        app.add_action(detect)
        # Buttons of the call notifications.
        for name, cb in (("record-start", lambda *_: self.recorder or self.on_record(None)),
                         ("record-stop", lambda *_: self.recorder and self.stop_recording()),
                         ("call-dismiss", lambda *_: app.withdraw_notification("call"))):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            app.add_action(act)
        threading.Thread(target=self.poll_calls, daemon=True).start()

    def on_detect_toggle(self, act, value):
        act.set_state(value)
        self.cfg["detect_calls"] = value.get_boolean()
        self.watcher = CallsWatcher()   # start fresh when turned back on
        self.get_application().withdraw_notification("call")
        try:
            self.save_cfg()
        except OSError as e:
            self.toast(f"Настройка не сохранена: {e}")

    def poll_calls(self):
        while True:
            time.sleep(1)
            if not self.cfg.get("detect_calls", True):
                continue
            try:
                users = mic_users()
            except Exception:  # noqa: BLE001 — PipeWire hiccup: skip, don't read it as "call ended"
                continue
            GLib.idle_add(self.on_call_sample, users, time.monotonic())

    def on_call_sample(self, users, now):
        if not self.cfg.get("detect_calls", True) or self.quit_when_idle:   # asked to quit: no prompts
            return
        app = self.get_application()
        for event, name in self.watcher.update(users, now):
            action = prompt_for(event, bool(self.recorder), self.watcher.in_call())
            if action == "withdraw":
                app.withdraw_notification("call")
            elif action == "record":
                self.notify_call("Идёт звонок — записать?", f"{name} использует микрофон",
                                 ("Записать", "app.record-start"), ("Не сейчас", "app.call-dismiss"))
            elif action == "stop":
                self.notify_call("Звонок закончился — остановить запись?",
                                 f"{name} больше не использует микрофон",
                                 ("Остановить", "app.record-stop"), ("Продолжить", "app.call-dismiss"))

    def notify_call(self, title, body, *buttons):
        n = Gio.Notification.new(title)
        n.set_body(body)
        n.set_priority(Gio.NotificationPriority.HIGH)
        for label, action in buttons:
            n.add_button(label, action)
        self.get_application().send_notification("call", n)

    # ---------- UI ----------
    def build_sidebar(self):
        self.title_entry = Gtk.Entry(placeholder_text="Название встречи")
        self.title_entry.connect("changed", self.on_title_changed)
        self.lang = Gtk.DropDown.new_from_strings(LANGS)
        self.lang.set_selected(LANGS.index(self.cfg.get("lang", "ru")))
        self.lang.set_tooltip_text("Язык распознавания")
        self.rec_btn = Gtk.Button(label="● Записать", css_classes=["suggested-action", "pill"])
        self.rec_btn.connect("clicked", self.on_record)
        self.rec_status = Gtk.Label(css_classes=["dim-label", "caption"], wrap=True, xalign=0)

        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12,
                      margin_end=12, margin_top=6, margin_bottom=6)
        self.proj_drop = Gtk.DropDown(model=Gtk.StringList(), hexpand=True, tooltip_text="Проект")
        self.proj_drop.connect("notify::selected", self.on_project_selected)
        add_proj = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Добавить проект (папку)")
        add_proj.connect("clicked", self.on_add_project)
        proj_row = Gtk.Box(spacing=6)
        proj_row.append(self.proj_drop)
        proj_row.append(add_proj)
        top.append(proj_row)
        row = Gtk.Box(spacing=6)
        self.title_entry.set_hexpand(True)
        self.tpl_pop = Gtk.Popover()
        self.tpl_pop.connect("show", lambda *_: self.fill_templates())
        self.tpl_btn = tpl_btn = Gtk.MenuButton(icon_name="view-list-bullet-symbolic", tooltip_text="Шаблоны встреч",
                                 popover=self.tpl_pop)
        row.append(self.title_entry)
        row.append(tpl_btn)
        row.append(self.lang)
        top.append(row)
        top.append(self.rec_btn)
        top.append(self.rec_status)

        self.list = Gtk.ListBox(css_classes=["navigation-sidebar"])
        self.list.connect("row-selected", self.on_select)
        scroll = Gtk.ScrolledWindow(vexpand=True, child=self.list)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(top)
        box.append(scroll)

        tv = Adw.ToolbarView(content=box)
        menu = Gio.Menu()
        menu.append("Запускать при входе в систему (в трее)", "app.autostart")
        menu.append("Предлагать запись при начале звонка", "app.detect-calls")
        menu.append("Словарь терминов…", "win.terms")
        menu.append("Хранить аудио…", "win.retention")
        menu.append("Исправлять транскрипт через Claude", "win.clean")
        act = Gio.SimpleAction.new_stateful("clean", None, GLib.Variant("b", self.clean_on()))
        act.connect("change-state", self.on_clean_toggle)
        self.add_action(act)
        ru_menu = Gio.Menu()
        ru_menu.append("GigaAM-v3 — точнее и быстрее", "win.ru-model::gigaam")
        ru_menu.append("Whisper large-v3-turbo — словарь как подсказка", "win.ru-model::whisper")
        menu.append_submenu("Модель для русского", ru_menu)
        act = Gio.SimpleAction.new_stateful("ru-model", GLib.VariantType.new("s"),
                                            GLib.Variant("s", self.ru_model()))
        act.connect("change-state", self.on_ru_model)
        self.add_action(act)
        act = Gio.SimpleAction.new("retention", None)
        act.connect("activate", lambda *_: self.edit_retention())
        self.add_action(act)
        act = Gio.SimpleAction.new("terms", None)
        act.connect("activate", lambda *_: self.edit_terms(None))
        self.add_action(act)
        proj_menu = Gio.Menu()
        proj_menu.append("Переименовать проект…", "win.project-rename")
        proj_menu.append("Убрать проект из списка…", "win.project-remove")
        menu.append_section(None, proj_menu)
        for name, cb in (("project-rename", self.on_rename_project), ("project-remove", self.on_remove_project)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
        header = Adw.HeaderBar()
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Настройки"))
        tv.add_top_bar(header)
        return Adw.NavigationPage(title="Записи", child=tv)

    def text_view(self):
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=18,
                            right_margin=18, top_margin=12, bottom_margin=12, cursor_visible=False)
        buf = view.get_buffer()
        buf.create_tag("b", weight=700)
        buf.create_tag("h", weight=700, scale=1.25, pixels_above_lines=8)
        return view, Gtk.ScrolledWindow(child=view, vexpand=True)

    @staticmethod
    def set_md(view, text):
        """Show Markdown lightly: '# heading' and '**bold**'. Copy still gets the raw text."""
        buf = view.get_buffer()
        buf.set_text("")
        view.raw = text
        for line in text.splitlines(keepends=True):
            if line.startswith("#"):
                buf.insert_with_tags_by_name(buf.get_end_iter(), line.lstrip("# "), "h")
                continue
            for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", line)):
                if i % 2:
                    buf.insert_with_tags_by_name(buf.get_end_iter(), part, "b")
                else:
                    buf.insert(buf.get_end_iter(), part)

    def build_content(self):
        self.stack = Adw.ViewStack()
        self.tr_view, tr = self.text_view()
        self.sum_view, sm = self.text_view()
        self.stack.add_titled_with_icon(tr, "transcript", "Транскрипт", "document-edit-symbolic")
        self.stack.add_titled_with_icon(sm, "summary", "Саммари", "view-list-bullet-symbolic")
        self.stack.connect("notify::visible-child-name", lambda *_: self.update_variant())

        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.stack,
                                                             policy=Adw.ViewSwitcherPolicy.WIDE))
        for icon, tip, cb in (("user-trash-symbolic", "В корзину", self.on_delete),
                              ("folder-open-symbolic", "Открыть папку", self.on_open),
                              ("edit-copy-symbolic", "Копировать текст", self.on_copy)):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip)
            b.connect("clicked", cb)
            header.pack_end(b)

        self.tr_btn = Gtk.Button(label="Транскрибировать")
        self.tr_btn.connect("clicked", lambda *_: self.enqueue_transcribe(self.current))
        # Which transcript is shown: Claude's corrected copy or the recognizer's original.
        self.show_raw = False
        self.variant = Gtk.Box(css_classes=["linked"], visible=False)
        self.v_clean = Gtk.ToggleButton(label="Исправленный", tooltip_text="Исправлен Claude по контексту и словарю")
        self.v_raw = Gtk.ToggleButton(label="Исходный", group=self.v_clean,
                                      tooltip_text="Как распознала модель")
        self.v_clean.connect("toggled", self.on_variant)
        for b in (self.v_clean, self.v_raw):
            self.variant.append(b)
        self.clean_btn = Gtk.Button(label="Исправить", tooltip_text="Исправить транскрипт через Claude")
        self.clean_btn.connect("clicked", lambda *_: self.enqueue("clean", self.current))
        self.sum_btn = Gtk.Button(label="Сделать саммари")
        self.sum_btn.connect("clicked", lambda *_: self.enqueue("summary", self.current))
        self.progress = Gtk.ProgressBar(visible=False, hexpand=True, valign=Gtk.Align.CENTER)
        actions = Gtk.Box(spacing=6, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        for w in (self.tr_btn, self.clean_btn, self.sum_btn, self.variant, self.progress):
            actions.append(w)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(actions)
        body.append(self.stack)
        self.empty = Adw.StatusPage(icon_name="audio-input-microphone-symbolic",
                                    title="Нет выбранной записи",
                                    description="Начните звонок в Meet, Slack или Zoom и нажмите «Записать».\n"
                                                "С наушниками транскрипт чище.")
        self.content_stack = Gtk.Stack()
        self.content_stack.add_named(self.empty, "empty")
        self.content_stack.add_named(body, "body")

        tv = Adw.ToolbarView(content=self.content_stack)
        tv.add_top_bar(header)
        return Adw.NavigationPage(title="Запись", child=tv)

    # ---------- list ----------
    # ---------- projects ----------
    def project_dir(self):
        return Path(self.projects.current)

    def fill_projects(self):
        self._filling_projects = True
        model = self.proj_drop.get_model()
        model.splice(0, model.get_n_items(),
                     [p["name"] + ("" if Projects.available(p["path"]) else "  ⚠ недоступна")
                      for p in self.projects.items])
        self.proj_drop.set_selected(self.projects.paths().index(self.projects.current))
        self._filling_projects = False
        self.update_project_state()

    def update_project_state(self):
        """Recording into a missing folder is not allowed; say why under the button."""
        if self.recorder:
            return
        ok = Projects.available(self.projects.current)
        self.rec_btn.set_sensitive(ok)
        self.rec_status.set_label("" if ok else f"⚠ Папка проекта недоступна: {self.projects.current}")

    def projects_changed(self, switched=True):
        try:
            self.save_cfg()
        except OSError as e:
            self.toast(f"Проекты не сохранены: {e}")
        self.fill_projects()
        if switched:
            self.current = None
        self.reload()

    def busy_under(self, path):
        """A recording or a queued/running job lives in path (or below it)."""
        busy = list(self.pending) + ([self.rec_meeting.path] if self.rec_meeting else [])
        path = Path(path).resolve()   # a symlinked alias of the same folder is the same folder
        return any(Path(p).resolve().is_relative_to(path) for p in busy)

    def on_project_selected(self, drop, _pspec):
        i = drop.get_selected()
        if self._filling_projects or i >= len(self.projects.items):
            return
        self.projects.current = self.projects.items[i]["path"]
        self.projects_changed()

    def on_add_project(self, _btn):
        dlg = Gtk.FileDialog(title="Папка для записей проекта", modal=True)

        def done(d, res):
            try:
                folder = d.select_folder_finish(res)
            except GLib.Error:
                return   # cancelled
            if is_meeting_dir(folder.get_path()):
                return self.toast("Это папка одной записи — выберите папку, где будут лежать записи")
            before = self.projects.current
            self.projects.add(folder.get_path())
            self.projects_changed(switched=self.projects.current != before)
        dlg.select_folder(self, None, done)

    def on_rename_project(self, *_):
        p = self.projects.get(self.projects.current)
        entry = Gtk.Entry(text=p["name"], activates_default=True)
        dlg = Adw.AlertDialog(heading="Переименовать проект", body=p["path"], extra_child=entry)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Переименовать")
        dlg.set_default_response("ok")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def done(d, res):
            if d.choose_finish(res) != "ok":
                return
            try:
                self.projects.rename(p["path"], entry.get_text())
            except ValueError:
                return self.toast("Имя не может быть пустым")
            self.projects_changed(switched=False)   # keep the open meeting
        dlg.choose(self, None, done)

    def on_remove_project(self, *_):
        p = self.projects.get(self.projects.current)
        if p["path"] == self.projects.default:
            return self.toast("Проект по умолчанию нельзя убрать, только переименовать")
        if self.busy_under(Path(p["path"])):
            return self.toast("Сейчас нельзя: в этом проекте идёт запись или обработка")
        dlg = Adw.AlertDialog(heading=f"Убрать «{p['name']}» из списка?",
                              body=f"Папка и записи останутся на диске:\n{p['path']}")
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("remove", "Убрать")
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(d, res):
            if d.choose_finish(res) != "remove":
                return
            if self.busy_under(Path(p["path"])):   # started while the dialog was open
                return self.toast("Сейчас нельзя: в этом проекте идёт запись или обработка")
            self.projects.remove(p["path"])
            self.projects_changed()
        dlg.choose(self, None, done)

    # ---------- templates ----------
    def fill_templates(self):
        """Popover of the ▾ button: pick, rename or delete a template, or save the typed title."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6, width_request=340)
        if self.templates.items:
            lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            for t in self.templates.items:
                row = Adw.ActionRow(title=GLib.markup_escape_text(t["name"]), activatable=True,
                                    subtitle=GLib.markup_escape_text(
                                        f"{t['lang']} · {self.template_where(t)}"
                                        + (f" · терминов: {len(t['terms'])}" if t["terms"] else "")))
                row.connect("activated", lambda _r, t=t: self.pick_template(t))
                for icon, tip, cb in (("accessories-dictionary-symbolic", "Словарь шаблона", self.edit_terms),
                                      ("document-edit-symbolic", "Переименовать", self.rename_template),
                                      ("user-trash-symbolic", "Удалить", self.delete_template)):
                    b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER,
                                   css_classes=["flat"])
                    b.connect("clicked", lambda _b, t=t, cb=cb: cb(t))
                    row.add_suffix(b)
                lb.append(row)
            box.append(lb)
        else:
            box.append(Gtk.Label(label="Шаблонов пока нет.\nВведите название встречи и сохраните его.",
                                 css_classes=["dim-label"], justify=Gtk.Justification.CENTER))
        text = self.title_entry.get_text().strip()
        cur = self.templates.find(text)
        if text and not cur:
            btn = Gtk.Button(label=f"★ Сохранить «{text}» как шаблон", css_classes=["suggested-action"])
            btn.connect("clicked", lambda *_: self.save_template(text))
            box.append(btn)
        elif cur and (cur["lang"], cur["project"]) != (self.lang_code(), self.current_project_ref()):
            here = self.projects.get(self.projects.current)["name"]
            btn = Gtk.Button(label=f"Обновить «{cur['name']}»: {self.lang_code()} · {here}")
            btn.connect("clicked", lambda *_: self.save_template(cur["name"]))
            box.append(btn)
        self.tpl_pop.set_child(box)

    def current_project_ref(self):
        """How a template refers to the current project: None for the default one."""
        return None if self.projects.current == self.projects.default else self.projects.current

    def template_where(self, t):
        p = t["project"] or self.projects.default
        return self.projects.get(p)["name"] if p in self.projects.paths() else "⚠ проект убран"

    def apply_template(self, t):
        """Set language and project from the template; from then on the dropdowns decide
        (a change made after picking is respected)."""
        self._applied_tpl = t["name"].casefold()
        if t["lang"] in LANGS:
            self.lang.set_selected(LANGS.index(t["lang"]))
        path, warning = project_for(t, self.projects)
        if warning:
            self.toast(warning)
        elif path != self.projects.current:
            self.projects.current = path
            self.projects_changed()

    def on_title_changed(self, entry):
        """Typing a template's full name works like picking it, once per name. An empty field
        does not reset it: set_text() passes through "" before the new text."""
        text = entry.get_text().strip()
        t = self.templates.find(text)
        if not text:
            return
        if not t:
            self._applied_tpl = None
        elif t["name"].casefold() != self._applied_tpl:
            self.apply_template(t)

    def pick_template(self, t):
        self.tpl_pop.popdown()
        self._applied_tpl = None   # picking again re-applies, even if the name is already typed
        self.title_entry.set_text(t["name"])   # "changed" applies it
        if self._applied_tpl != t["name"].casefold():   # same text: no "changed" signal
            self.apply_template(t)

    def save_template(self, name):
        self.templates.add(name, self.lang_code(), self.current_project_ref())
        self._applied_tpl = name.strip().casefold()
        self.templates_changed(f"Шаблон «{name.strip()}» сохранён")

    def templates_changed(self, msg=None):
        if self.tpl_pop.get_visible():   # always: the popover must not show a stale list
            self.fill_templates()
        try:
            self.save_cfg()
        except OSError as e:
            return self.toast(f"Шаблоны не сохранены: {e}")
        if msg:
            self.toast(msg)

    def rename_template(self, t):
        self.tpl_pop.popdown()
        entry = Gtk.Entry(text=t["name"], activates_default=True)
        dlg = Adw.AlertDialog(heading="Переименовать шаблон", extra_child=entry)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Переименовать")
        dlg.set_default_response("ok")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def done(d, res):
            if d.choose_finish(res) != "ok":
                return
            try:
                self.templates.rename(t["name"], entry.get_text())
            except ValueError as e:
                return self.toast(f"Не переименован: {e}")
            self.templates_changed("Шаблон переименован")
        dlg.choose(self, None, done)

    def delete_template(self, t):
        pos = self.templates.items.index(t) if t in self.templates.items else len(self.templates.items)
        self.templates.remove(t["name"])
        self.templates_changed()
        toast = Adw.Toast(title=GLib.markup_escape_text(f"Шаблон «{t['name']}» удалён"),
                          button_label="Вернуть", timeout=6)
        toast.connect("button-clicked", lambda *_: self.restore_template(t, pos))
        self.toasts.add_toast(toast)

    def restore_template(self, t, pos):
        if not self.templates.find(t["name"]):
            self.templates.items.insert(min(pos, len(self.templates.items)), dict(t))
            self.templates_changed("Шаблон возвращён")

    # ---------- audio retention ----------
    def audio_days(self):
        return parse_days(self.cfg, self.cfg_unreadable)

    def cleanup_plan(self, days):
        """Audio files that a cleanup with this period would delete, across all projects."""
        dirs = unique_meetings(list_meetings(p["path"]) for p in self.projects.items
                               if Projects.available(p["path"]))
        return expired_audio(dirs, datetime.now(), days, busy=self.busy_under)

    def daily_cleanup(self):
        today = datetime.now().date()
        if today != self.cleanup_day:
            self.cleanup_day = today
            try:
                self.cleanup_audio()
            except Exception as e:  # noqa: BLE001 — keep the daily timer alive
                self.warn(f"Очистка аудио не удалась: {e}")
        return True

    def cleanup_audio(self):
        """Delete audio of transcribed recordings older than the retention period, in every
        available project. Text stays. Main thread, so busy state can't change under it."""
        freed, meetings, errors = 0, set(), []
        for f in self.cleanup_plan(self.audio_days()):
            try:
                size = f.stat().st_size
                f.unlink()
            except OSError as e:
                errors.append(f"{f.parent.name}/{f.name}: {e.strerror}")
                continue
            freed += size
            meetings.add(f.parent)
        for d in meetings:
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                meta["audio_deleted"] = datetime.now().isoformat(timespec="seconds")
                atomic_write(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))
            except (OSError, ValueError, TypeError):
                pass   # the audio is gone either way; the list shows "нет аудио"
            self.refresh(d)
        if meetings:   # warn(): also a notification when the app started hidden at login
            self.warn(f"Удалено аудио записей старше {self.audio_days()} дн.: {len(meetings)}, "
                      f"освобождено {freed / 1e6:.0f} МБ")
        if errors:
            self.warn("Не удалось удалить: " + "; ".join(errors[:3]))
        return False

    def edit_retention(self):
        spin = Gtk.SpinButton.new_with_range(0, 3650, 1)
        spin.set_value(self.audio_days())
        dlg = Adw.AlertDialog(heading="Сколько дней хранить аудио",
                              body="Аудио транскрибированных записей старше этого срока удаляется "
                                   "насовсем, чтобы освободить место. Транскрипт, саммари и данные записи "
                                   "остаются. Записи без транскрипта не трогаются. 0 — не удалять.",
                              extra_child=spin)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Сохранить")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def done(d, res):
            if d.choose_finish(res) != "ok":
                return
            spin.update()   # take typed text that was not committed yet
            days = int(spin.get_value())
            plan = self.cleanup_plan(days) if days else []
            if not plan:
                return self.set_audio_days(days)
            n = len({f.parent for f in plan})
            mb = sum(f.stat().st_size for f in plan if f.exists()) / 1e6
            ask = Adw.AlertDialog(heading=f"Удалить аудио старых записей ({n})?",
                                  body=f"С новым сроком {days} дн. сразу и насовсем удалится аудио записей: {n} "
                                       f"({mb:.0f} МБ). Транскрипты останутся.")
            ask.add_response("cancel", "Отмена")
            ask.add_response("delete", "Удалить аудио")
            ask.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            ask.choose(self, None, lambda a, r: a.choose_finish(r) == "delete" and self.set_audio_days(days))
        dlg.choose(self, None, done)

    def set_audio_days(self, days):
        old, had = self.cfg.get("audio_days"), "audio_days" in self.cfg
        self.cfg["audio_days"] = days
        try:
            self.save_cfg()
        except OSError as e:   # not saved -> not applied either
            if had:
                self.cfg["audio_days"] = old
            else:
                del self.cfg["audio_days"]
            return self.toast(f"Не сохранено: {e}")
        self.cfg_unreadable = False   # saved a valid config now
        self.toast("Аудио не удаляется" if not days else f"Аудио хранится {days} дн.")
        self.cleanup_audio()

    # ---------- dictionary ----------
    def terms_for(self, meta):
        return meeting_terms(meta, self.templates, self.cfg.get("terms") or [])

    def write_terms(self, meeting):
        """Main thread, before each (re)transcription: an edited dictionary applies next time.
        Never rewrites a meta.json it could not read (that would wipe title, date, language)."""
        f = meeting.path / "meta.json"
        if not meeting.path.is_dir():
            return   # gone: the worker skips it
        try:
            meta = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("не объект JSON")
        except (OSError, ValueError) as e:
            return self.toast(f"Словарь не передан, meta.json не читается: {e}")
        meta["terms"] = self.terms_for(meta)
        try:
            atomic_write(f, json.dumps(meta, ensure_ascii=False, indent=1))
        except OSError as e:
            self.toast(f"Словарь не передан: {e}")

    def warn(self, text):
        self.toast(text)
        if not self.get_visible():
            n = Gio.Notification.new("Meet Recorder")
            n.set_body(text)
            self.get_application().send_notification("warn", n)

    def edit_terms(self, template):
        """Dialog for the common dictionary (template None) or a template's own one."""
        self.tpl_pop.popdown()
        terms = template["terms"] if template else (self.cfg.get("terms") or [])
        view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                            left_margin=8, right_margin=8)
        view.get_buffer().set_text("\n".join(terms))
        scroll = Gtk.ScrolledWindow(child=view, min_content_height=220, min_content_width=360,
                                    css_classes=["card"])
        heading = f"Словарь шаблона «{template['name']}»" if template else "Общий словарь терминов"
        body = ("Имена, продукты, жаргон — чтобы они были написаны правильно. По одному на строку "
                "или через запятую. " + ("Добавляется к общему словарю. " if template else
                                         "Действует на все записи. ") +
                "Применяется при исправлении через Claude и подсказкой Whisper (у Whisper лимит "
                "~223 токена, примерно 20–40 русских терминов); GigaAM подсказок не принимает.")
        dlg = Adw.AlertDialog(heading=heading, body=body, extra_child=scroll)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("ok", "Сохранить")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def done(d, res):
            if d.choose_finish(res) != "ok":
                return
            buf = view.get_buffer()
            new = parse_terms(buf.get_text(*buf.get_bounds(), False))
            if template:
                try:
                    self.templates.set_terms(template["name"], new)
                except ValueError as e:
                    return self.toast(f"Словарь не сохранён: {e}")
                return self.templates_changed(f"Словарь шаблона: {len(new)} терминов")
            self.cfg["terms"] = new
            try:
                self.save_cfg()
            except OSError as e:
                return self.toast(f"Словарь не сохранён: {e}")
            self.toast(f"Общий словарь: {len(new)} терминов")
        dlg.choose(self, None, done)

    # ---------- list ----------
    def reload(self, select=None):
        select = select or (self.current.path if self.current else None)
        self.list.remove_all()
        self.rows.clear()
        for d in list_meetings(self.project_dir()):
            m = Meeting(d)
            row = Adw.ActionRow(title=GLib.markup_escape_text(m.title), subtitle=m.subtitle(self.job_text.get(d)))
            row.meeting = m
            self.rows[d] = row
            self.list.append(row)
            if d == select:
                self.list.select_row(row)
        if not self.list.get_selected_row():
            self.show(None)

    def refresh(self, path):
        if row := self.rows.get(path):
            row.meeting = Meeting(path)
            row.set_subtitle(row.meeting.subtitle(self.job_text.get(path)))
        if self.current and self.current.path == path:
            self.show(Meeting(path))

    def on_select(self, _lb, row):
        self.show_raw = False   # each meeting opens on its corrected copy
        self.show(row.meeting if row else None)
        if row:
            self.split.set_show_content(True)

    def show(self, m):
        self.current = m
        if not m:
            self.content_stack.set_visible_child_name("empty")
            return
        self.content_stack.set_visible_child_name("body")
        recording = self.rec_meeting and self.rec_meeting.path == m.path
        read = lambda p, alt: p.read_text(encoding="utf-8") if p.exists() else alt
        self.has_clean = has_clean = not recording and m.clean.exists()
        self.update_variant()
        (self.v_raw if self.show_raw else self.v_clean).set_active(True)
        shown = m.clean if has_clean and not self.show_raw else m.transcript
        self.set_md(self.tr_view, "Идёт запись…" if recording else read(shown, "Транскрипта пока нет."))
        self.set_md(self.sum_view, read(m.summary, "Саммари пока нет."))
        job = self.job_text.get(m.path)
        # After a (partial) audio cleanup a re-transcription would overwrite the full transcript.
        self.tr_btn.set_sensitive(not recording and not job and has_audio(m.path)
                                  and not m.meta.get("audio_deleted"))
        self.sum_btn.set_sensitive(not recording and not job and m.transcript.exists())
        self.clean_btn.set_sensitive(not recording and not job and m.transcript.exists())
        frac = re.search(r"(\d+)%", job or "")
        self.progress.set_visible(bool(job))
        self.progress.set_text(job or "")
        self.progress.set_show_text(True)
        if frac:
            self.progress.set_fraction(int(frac.group(1)) / 100)
        elif job:
            self.progress.pulse()

    # ---------- recording ----------
    def record_error(self, msg):
        self.toast(msg)
        if not self.get_visible():   # started from the tray or a notification
            n = Gio.Notification.new("Запись не началась")
            n.set_body(msg)
            self.get_application().send_notification("record-error", n)

    def on_record(self, _btn):
        if self.recorder:
            return self.stop_recording()
        now = datetime.now()
        title = self.title_entry.get_text().strip()
        tpl = self.templates.find(title)
        if tpl:   # language and project were applied when it was picked/typed; the dropdowns win now
            title = title_for(tpl["name"], now)
        if not Projects.available(self.projects.current):
            return self.record_error(f"Папка проекта недоступна: {self.projects.current}")
        slug = re.sub(r"[^\w-]+", "-", tpl["name"] if tpl else title).strip("-")[:40]
        path = self.project_dir() / (now.strftime("%Y-%m-%d_%H%M%S") + (f"_{slug}" if slug else ""))
        created = False
        try:
            path.mkdir(parents=True)   # inside try: a read-only folder must not fail silently
            created = True
            m = Meeting(path)
            m.meta = {"title": title, "started": now.isoformat(timespec="seconds"), "lang": self.lang_code()}
            if tpl:   # name for live lookup, snapshot for when it is renamed or deleted later
                m.meta["template"], m.meta["template_terms"] = tpl["name"], list(tpl["terms"])
            m.save()
            self.save_cfg()
            rec = Recorder(path)
            rec.start()   # undoes its own audio setup on failure
        except Exception as e:  # noqa: BLE001 — show any setup failure to the user
            if created:   # never remove a folder that was already there
                shutil.rmtree(path, ignore_errors=True)
            return self.record_error(f"Не удалось начать запись: {e}")
        self.recorder, self.rec_meeting, self.rec_started = rec, m, time.monotonic()
        self.rec_err = [None, 0, False]   # tick: current error, since (s), notified
        self.quit_when_idle = False   # a new recording outweighs an earlier «Выход»
        self.rec_btn.set_sensitive(True)   # Stop must work even if the folder looked unavailable before
        self.rec_btn.set_css_classes(["destructive-action", "pill"])
        self.title_entry.set_sensitive(False)
        self.tpl_btn.set_sensitive(False)   # a template switch mid-recording would only confuse
        self.reload(select=path)
        self.tick()
        self.tick_id = GLib.timeout_add_seconds(1, self.tick)
        self.get_application().withdraw_notification("call")   # "record?" prompt is answered

    def tick(self):
        if not self.recorder:
            return False
        el = int(time.monotonic() - self.rec_started)
        self.rec_btn.set_label(f"■ Стоп  {el // 3600:02}:{el // 60 % 60:02}:{el % 60:02}")
        if self.tray:
            self.tray.set_state(True, f"■ Остановить запись  {el // 3600:02}:{el // 60 % 60:02}:{el % 60:02}")
        n, err = self.recorder.routed, self.recorder.error
        # From the tray the window's warning is not seen: notify once an error has lasted 3 s
        # (a BT profile switch drops the mic for about a second).
        if err != self.rec_err[0]:
            self.rec_err = [err, el, False]
        elif err and not self.rec_err[2] and el - self.rec_err[1] >= 3 and not self.get_visible():
            self.rec_err[2] = True
            note = Gio.Notification.new("Проблема с записью")
            note.set_body(err)
            self.get_application().send_notification("record-problem", note)
        self.rec_status.set_label(f"⚠ {err}" if err else
                                  f"Звук звонка захвачен ({n} поток.) + микрофон" if n else
                                  "⚠ Звук звонка не найден — начните звонок; пишется только микрофон")
        return True

    def stop_recording(self):
        rec, m = self.recorder, self.rec_meeting
        self.recorder = self.rec_meeting = None
        self.get_application().withdraw_notification("call")   # "stop?" prompt is answered
        if self.tick_id:
            GLib.source_remove(self.tick_id)
            self.tick_id = None
        if self.tray:
            self.tray.set_state(False, "● Начать запись")
        m.meta["duration_s"] = round(time.monotonic() - self.rec_started)
        rec.stop()
        m.meta["mics"] = list(rec.mic_log)   # which mic "Я" came from, and when it switched
        m.save()
        empty = [n for n in ("me", "them") if not (m.path / f"{n}.ogg").exists()
                 or (m.path / f"{n}.ogg").stat().st_size < 1024]
        if empty:
            self.toast("Пустая дорожка: " + ", ".join("микрофон" if n == "me" else "звонок" for n in empty))
        self.rec_btn.set_label("● Записать")
        self.rec_btn.set_css_classes(["suggested-action", "pill"])
        self.rec_status.set_label("")
        self.update_project_state()
        self.title_entry.set_text("")
        self._applied_tpl = None   # the next meeting starts fresh
        self.title_entry.set_sensitive(True)
        self.tpl_btn.set_sensitive(True)
        chain = self.enqueue_transcribe(m)
        self.enqueue("summary", m, chain)

    # ---------- background jobs ----------
    # Main thread only: pending counts queued+running jobs per meeting; job_text is the label;
    # job_errors collects a meeting's errors for the notification sent when its jobs are done.
    def enqueue(self, kind, m, chain=None):
        """chain: jobs queued together; after a failed one the rest of its chain is skipped."""
        if m and (kind == "transcribe" or kind == "clean" and chain is None):   # the dictionary as it is
            self.write_terms(m)                                                   # now; once per chain
        if m:
            self.pending[m.path] = self.pending.get(m.path, 0) + 1
            self.job_text.setdefault(m.path, "в очереди")
            self.refresh(m.path)
            self.jobs.put((kind, m.path, chain))

    def enqueue_transcribe(self, m):
        """Transcribe, then the correction pass if it is on when its turn comes."""
        chain = object()
        self.enqueue("transcribe", m, chain)
        self.enqueue("clean", m, chain)
        return chain

    def set_job(self, path, text):
        if self.pending.get(path):
            self.job_text[path] = text
            self.refresh(path)

    def job_done(self, path, err):
        if err:
            self.job_errors.setdefault(path, []).append(err)
        self.pending[path] -= 1
        if self.pending[path]:
            self.job_text[path] = "в очереди"
        else:
            del self.pending[path]
            self.job_text.pop(path, None)
        self.refresh(path)
        if err:
            self.toast(f"{path.name}: {err}")
        if path not in self.pending:
            errors = self.job_errors.pop(path, [])
            if not self.get_visible():
                n = Gio.Notification.new("Ошибка обработки" if errors else "Запись обработана")
                n.set_body("; ".join(errors) or f"«{Meeting(path).title}»: транскрипт и саммари готовы")
                self.get_application().send_notification(f"done-{path.name}", n)
        if self.quit_when_idle and not self.pending and not self.recorder:
            self.get_application().quit()

    def worker(self):
        failed = set()   # chains with a failed job (worker thread only)
        while True:
            kind, path, chain = self.jobs.get()
            err = None
            try:
                if not path.exists() or chain in failed:
                    pass   # deleted while queued; or e.g. clean and summary of a failed transcription
                elif kind == "clean" and chain and not self.clean_on():
                    pass   # automatic pass, turned off meanwhile; the button runs it anyway
                elif kind == "transcribe":
                    self.run_transcribe(path)
                elif not ((t := path / "transcript.md").exists() and t.read_text(encoding="utf-8").strip()):
                    pass   # nothing recognized: nothing to correct or summarize
                elif kind == "clean":
                    self.run_clean(path)
                else:
                    self.run_summary(path)
            except Exception as e:  # noqa: BLE001
                err = str(e)
                if chain and kind == "transcribe":   # the correction is optional: the summary still runs
                    failed.add(chain)
            GLib.idle_add(self.job_done, path, err)

    def clean_on(self):
        return self.cfg.get("clean_transcript", True) is not False

    def on_clean_toggle(self, act, value):
        old = self.clean_on()
        self.cfg["clean_transcript"] = value.get_boolean()
        try:
            self.save_cfg()
        except OSError as e:
            self.cfg["clean_transcript"] = old
            return self.toast(f"Настройка не сохранена: {e}")
        act.set_state(value)

    def update_variant(self):   # the switch is about the transcript, not the summary tab
        self.variant.set_visible(getattr(self, "has_clean", False)
                                 and self.stack.get_visible_child_name() == "transcript")

    def on_variant(self, btn):
        raw = not btn.get_active()
        if raw != self.show_raw:
            self.show_raw = raw
            self.show(self.current)

    def ru_model(self):
        return "whisper" if self.cfg.get("ru_model") == "whisper" else "gigaam"

    def on_ru_model(self, act, value):
        old = self.ru_model()
        self.cfg["ru_model"] = value.get_string()
        try:
            self.save_cfg()
        except OSError as e:
            self.cfg["ru_model"] = old
            return self.toast(f"Настройка не сохранена: {e}")
        act.set_state(value)
        self.toast("Новые и повторные транскрипты на русском — " +
                   ("GigaAM-v3" if value.get_string() == "gigaam" else "Whisper"))

    def run_transcribe(self, path):
        lang = Meeting(path).meta.get("lang", "ru")
        engine = engine_for(lang, self.ru_model())
        if engine == "gigaam" and not self.clean_on() and Meeting(path).meta.get("terms"):
            GLib.idle_add(self.warn, f"{Meeting(path).title}: словарь не применён — GigaAM не принимает "
                                     "подсказок, а исправление через Claude выключено")
        GLib.idle_add(self.set_job, path, "загрузка модели…")
        # stderr to a file: a chatty model download must not fill a pipe and hang us.
        with open(path / "transcribe.log", "w") as log:
            self.proc = subprocess.Popen([str(VENV_PY), str(HERE / "transcribe.py"), str(path), "--lang", lang,
                                          "--engine", engine],
                                         stdout=subprocess.PIPE, stderr=log, text=True,
                                         preexec_fn=die_with_parent)
            for line in self.proc.stdout:
                if line.startswith("WARN "):
                    GLib.idle_add(self.warn, f"{Meeting(path).title}: {line[5:].strip()}")
                if line.startswith("PROGRESS "):
                    pct = int(float(line.split()[1]) * 100)
                    GLib.idle_add(self.set_job, path, f"транскрибирую {pct}%")
            code = self.proc.wait()
        if code:
            err = (path / "transcribe.log").read_text(errors="replace").strip()
            raise RuntimeError("транскрибация упала: " + (err.splitlines()[-1] if err else f"код {code}"))
        Meeting(path).clean.unlink(missing_ok=True)   # corrected the previous transcript, not this one

    def run_claude(self, path, prompt, text, what):
        # --setting-sources "": no user/project settings, so no hooks, plugins or CLAUDE.md of the
        # user's own setup — a hook reacting to a word said in the call would break the answer format.
        self.proc = subprocess.Popen(["claude", "-p", prompt, "--model", "sonnet", "--tools", "",
                                      "--no-session-persistence", "--disable-slash-commands",
                                      "--strict-mcp-config", "--setting-sources", ""], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, cwd=path, preexec_fn=die_with_parent)
        try:
            out, err = self.proc.communicate(text, timeout=900)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise RuntimeError(f"{what}: Claude не ответил за 15 минут")
        if self.proc.returncode or not out.strip():
            raise RuntimeError(f"{what} не получилось: " + (err or out).strip()[-200:])
        return out

    def run_clean(self, path):
        GLib.idle_add(self.set_job, path, "исправление (Claude)…")
        m = Meeting(path)
        raw = m.meta.get("terms")
        terms = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
        out, kept = [], 0
        try:
            parts = list(clean.batches(clean.parse(m.transcript.read_text(encoding="utf-8"))))
            for i, lines in enumerate(parts):
                if len(parts) > 1:
                    GLib.idle_add(self.set_job, path, f"исправление (Claude) {i * 100 // len(parts)}%")
                prompt, text = clean.request(lines, terms)
                fixed, k = clean.apply(lines, self.run_claude(path, prompt, text, "исправление"))
                out.append(fixed)
                kept += k
        except ValueError as e:
            raise RuntimeError(f"исправление не сохранено: {e}")
        atomic_write(m.clean, "\n".join(out))
        if kept:
            GLib.idle_add(self.warn, f"{m.title}: Claude переписал {kept} реплик сильнее, чем "
                                     "исправление, — там оставлен исходный текст")

    def run_summary(self, path):
        GLib.idle_add(self.set_job, path, "саммари (Claude)…")
        m = Meeting(path)
        text = (m.clean if m.clean.exists() else m.transcript).read_text(encoding="utf-8")
        out = self.run_claude(path, SUMMARY_PROMPT, text, "саммари")
        (path / "summary.md").write_text(out.strip() + "\n", encoding="utf-8")

    # ---------- actions ----------
    def on_open(self, *_):
        if self.current:
            Gio.AppInfo.launch_default_for_uri(self.current.path.as_uri(), None)

    def on_copy(self, *_):
        view = self.tr_view if self.stack.get_visible_child_name() == "transcript" else self.sum_view
        Gdk.Display.get_default().get_clipboard().set(getattr(view, "raw", ""))
        self.toast("Скопировано")

    def on_delete(self, *_):
        m = self.current
        if not m or self.busy_under(m.path):   # also a project nested inside this folder
            return self.toast("Сейчас нельзя: запись или обработка идёт")
        dlg = Adw.AlertDialog(heading="Удалить запись?", body=f"«{m.title}» будет перемещена в корзину.")
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("delete", "В корзину")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(d, res):
            if d.choose_finish(res) != "delete":
                return
            if self.busy_under(m.path):   # a job may have started while the dialog was open
                return self.toast("Сейчас нельзя: идёт запись или обработка")
            try:
                Gio.File.new_for_path(str(m.path)).trash(None)
            except GLib.Error as e:
                return self.toast(f"Не удалось удалить: {e.message}")
            self.current = None
            self.reload()
        dlg.choose(self, None, done)

    def show_window(self):
        self.quit_when_idle = False
        self.fill_projects()   # a disk may have been mounted while hidden
        self.present()

    def quit_request(self):
        """Tray «Выход»: finish the recording and its processing, then quit."""
        if self.recorder:
            self.stop_recording()
        if self.pending:
            self.quit_when_idle = True
            self.set_visible(False)
        else:
            self.get_application().quit()

    def on_close(self, *_):
        if self.tray:   # keep living in the tray; a recording continues
            self.set_visible(False)
            return True
        if self.recorder:
            self.stop_recording()
        if self.pending:
            # Hide and finish transcription/summary in the background; quit when done.
            self.quit_when_idle = True
            self.set_visible(False)
            return True
        return False

    def on_signal(self):
        if self.recorder:
            self.stop_recording()   # finalize the files; queued jobs die with the app
        self.get_application().quit()
        return GLib.SOURCE_REMOVE

    # ---------- misc ----------
    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=5))

    def lang_code(self):
        return LANGS[self.lang.get_selected()]

    def load_cfg(self):
        # A config that exists but can't be read turns audio deletion off for this run (parse_days).
        self.cfg_unreadable = False
        try:
            cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                self.cfg_unreadable = True
                return {}
            raw = cfg.get("terms")   # hand-edited: a string or junk must not become letters or crash
            cfg["terms"] = parse_terms("\n".join(x for x in raw if isinstance(x, str))) if isinstance(raw, list) else []
            return cfg
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            self.cfg_unreadable = True
            return {}

    def keep_unreadable_cfg(self):
        """The next save rewrites the config from defaults: keep the unreadable one (projects,
        templates, dictionary) as meet-rec.json.bad first. Returns the copy's name or None."""
        bad = CONFIG.with_name(CONFIG.name + ".bad")
        try:
            shutil.copy2(CONFIG, bad)
            return bad.name
        except OSError:
            return None

    def save_cfg(self):
        self.cfg["lang"] = self.lang_code()
        self.cfg.update(self.projects.to_dict())
        self.cfg["templates"] = self.templates.to_list()
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(CONFIG, json.dumps(self.cfg, ensure_ascii=False))   # a crash must not wipe projects


class App(Adw.Application):
    """`meet-rec` opens the window; `meet-rec --hidden` (login autostart) stays in the tray.
    A second launch is forwarded to the running instance."""

    def __init__(self):
        super().__init__(application_id="local.MeetRec", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        act = Gio.SimpleAction.new_stateful("autostart", None, GLib.Variant("b", autostart.is_enabled()))
        act.connect("change-state", self.on_autostart)
        self.add_action(act)

    def on_autostart(self, act, value):
        try:
            autostart.set_enabled(value.get_boolean(), HERE / "meet-rec")
            act.set_state(value)
        except OSError as e:
            if self.get_windows():
                self.get_windows()[0].toast(f"Автозапуск не изменён: {e}")

    def do_command_line(self, cmd):
        self.show(hidden="--hidden" in cmd.get_arguments()[1:])
        return 0

    def do_activate(self):   # D-Bus activation, e.g. a click on a notification
        self.show(hidden=False)

    def do_shutdown(self):
        self.withdraw_notification("call")   # its buttons would point at a dead process
        Adw.Application.do_shutdown(self)

    def show(self, hidden):
        try:
            win = self.get_windows()[0] if self.get_windows() else Window(self)
        except Exception as e:  # noqa: BLE001 — never hang as an invisible process
            n = Gio.Notification.new("Meet Recorder не запустился")
            n.set_body(f"{type(e).__name__}: {e}")
            self.send_notification("startup-error", n)
            import traceback
            traceback.print_exc()
            self.quit()
            return
        if hidden and win.tray:   # without a tray, hidden would mean invisible
            return
        win.show_window()


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
