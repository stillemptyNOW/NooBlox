import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from queue import Empty, Queue
from tkinter import ttk

from PIL import ImageTk

from nooblox.core import (DEFAULT, LANGUAGES, MODELS, PROFILES, RENDERERS, apply_graphics,
                          game_url, glossary_translation, parse_stats, player_settings, read_object, restore_graphics,
                          translate, translate_lines, write_object)
from nooblox.windows import (OCR_SCRIPTS, ScreenReader, capture, position_window, roblox_window,
                             use_physical_pixels)


THEMES = {
    "OLED": ("#000000", "#0b1110", "#151e1c", "#293834", "#f0fff9", "#a3b8b0", "#64f0b5", "#052419"),
    "Тёмная": ("#141b20", "#1a2329", "#253038", "#3c4b50", "#f0f9f8", "#adbec2", "#64f0b5", "#052419"),
    "Светлая": ("#eff5f2", "#ffffff", "#e2eeea", "#c3d6ce", "#142820", "#405c50", "#00694e", "#ffffff"),
}
PAGES = ("Главная", "Перевод", "Графика", "Статистика")
FULL = (0, 0, 1, 1)
KEY_COLOR = "#120f17"
SETTINGS = Path(os.environ["LOCALAPPDATA"]) / "NooBlox" / "settings.json"


class Job:
    def __init__(self):
        self.results = Queue()
        self.busy = False

    def start(self, task, callback):
        if self.busy:
            return
        self.busy = True

        def run():
            try:
                self.results.put((callback, task(), None))
            except Exception as error:
                self.results.put((callback, None, error))

        threading.Thread(target=run, daemon=True).start()

    def finish(self):
        try:
            callback, result, error = self.results.get_nowait()
        except Empty:
            return
        self.busy = False
        callback(result, error)


class Overlay:
    def __init__(self, root):
        self.window = tk.Toplevel(root, bg=KEY_COLOR)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-transparentcolor", KEY_COLOR)
        self.surface = tk.Canvas(self.window, bg=KEY_COLOR, highlightthickness=0, borderwidth=0)
        self.surface.pack(fill="both", expand=True)
        self.bounds = None
        self.fonts = {}

    def hide(self):
        if self.bounds is not None:
            self.window.withdraw()
            self.bounds = None

    def draw(self, bounds, frame, cache, stats_anchor, stats, notice=""):
        if not (frame or stats_anchor or notice):
            self.hide()
            return
        if self.bounds != bounds:
            position_window(self.window, bounds, overlay=True)
            self.window.deiconify()
            position_window(self.window, bounds, overlay=True)
            self.bounds = bounds
        canvas = self.surface
        canvas.delete("all")
        for source, (x1, y1, x2, y2), color in frame:
            translated = cache.get(source)
            if not translated or translated == source:
                continue
            translated = " ".join(translated.splitlines())
            background = "#%02x%02x%02x" % color
            if background == KEY_COLOR:
                background = "#131018"
            ink = "#101513" if sum(a * b for a, b in zip(color, (0.2126, 0.7152, 0.0722))) > 145 else "#f5fff9"
            height, width = y2 - y1, x2 - x1
            for size in range(max(9, min(64, round(height * .85))), 7, -1):
                if size not in self.fonts:
                    self.fonts[size] = tkfont.Font(family="Segoe UI", size=-size, weight="normal")
                font = self.fonts[size]
                if font.measure(translated) <= width + 10:
                    break
            room = bounds[2] - bounds[0] - x1 - 4
            if room < 12:
                continue
            limit = min(room, max(width * 2, 180))
            line_id = canvas.create_text(x1, y1, anchor="nw", fill=ink, text=translated, font=font, width=limit)
            _, _, text_right, text_bottom = canvas.bbox(line_id)
            overflow = max(0, text_bottom - (bounds[3] - bounds[1]))
            canvas.move(line_id, 0, -overflow)
            box = canvas.create_rectangle(x1 - 2, max(0, y1 - overflow - 1), max(x2 + 1, text_right),
                                          max(y2 + 1, text_bottom - overflow), fill=background, outline="")
            canvas.tag_lower(box, line_id)
        if stats_anchor:
            fps, ping = stats
            label = f"{fps or '—'} FPS     {ping or '—'} ms"
            x = max(0, bounds[2] - bounds[0] - 190)
            y = 12 if stats_anchor == "top" else max(0, bounds[3] - bounds[1] - 44)
            canvas.create_rectangle(x, y, x + 178, y + 32, fill="#0b1712", outline="")
            canvas.create_text(x + 89, y + 16, fill="#64f0b5", text=label, font=("Segoe UI", 10, "bold"))
        if notice:
            y = max(25, bounds[3] - bounds[1] - 48)
            width = max(100, bounds[2] - bounds[0] - 24)
            item = canvas.create_text(18, y, anchor="w", width=width - 30, fill="#f3fff7", text=notice,
                                      font=("Segoe UI", 10))
            x1, y1, x2, y2 = canvas.bbox(item)
            box = canvas.create_rectangle(x1 - 8, y1 - 6, x2 + 8, y2 + 6, fill="#0b1712", outline="")
            canvas.tag_lower(box, item)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("NooBlox")
        self.root.geometry("1020x690")
        self.root.minsize(800, 640)
        try:
            self.saved = read_object(SETTINGS)
        except (ValueError, OSError):
            self.saved = {}
        self.theme = self.option("theme", tuple(THEMES), "OLED")
        self.target = self.option("target", LANGUAGES, "Русский")
        self.script = self.option("script", tuple(OCR_SCRIPTS), "Латиница")
        self.model = self.option("model", MODELS, MODELS[0])
        self.msaa = self.option("msaa", (DEFAULT, "1", "2", "4"), DEFAULT)
        self.texture = self.option("texture", (DEFAULT, "0", "1", "2", "3"), DEFAULT)
        self.renderer = self.option("renderer", (DEFAULT, *RENDERERS), DEFAULT)
        self.game = tk.StringVar()
        self.page = PAGES[0]
        self.status = tk.StringVar(value="Готов к запуску")
        self.translation_status = tk.StringVar(value="Перевод выключен")
        self.stats_status = tk.StringVar(value="Выберите область с показателями Roblox")
        self.stats_text = tk.StringVar(value="— FPS     — ms")
        self.manual_input = ""
        self.manual_output = tk.StringVar()
        self.translate_job, self.read_job, self.stats_job = Job(), Job(), Job()
        self.reader, self.stats_reader = ScreenReader(), ScreenReader()
        self.overlay = Overlay(root)
        self.active = False
        self.picking = False
        self.stats_active = False
        self.region = FULL
        self.stats_region = None
        self.window = None
        self.frame = []
        self.stats = (None, None)
        self.cache = {}
        self.capture_after = self.stats_after = self.retry_after = 0
        self.epoch = 0
        self.overlay_dirty = False
        self.notice = ""
        self.layout()
        self.root.after(125, self.tick)

    def option(self, key, values, fallback):
        value = self.saved.get(key)
        return tk.StringVar(value=value if value in values else fallback)

    def save(self):
        values = {key: var.get() for key, var in (
            ("theme", self.theme), ("target", self.target), ("script", self.script), ("model", self.model),
            ("msaa", self.msaa), ("texture", self.texture), ("renderer", self.renderer))}
        try:
            write_object(SETTINGS, values)
        except OSError as error:
            self.status.set(f"Не удалось сохранить настройки: {error}")

    def layout(self):
        for child in list(self.root.winfo_children()):
            if isinstance(child, tk.Frame):
                child.destroy()
        (self.bg, self.card, self.field, self.border, self.ink, self.muted, self.accent, self.accent_ink) = THEMES[self.theme.get()]
        self.root.configure(bg=self.bg)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("NooBlox.TCombobox", fieldbackground=self.field, background=self.field,
                        foreground=self.ink, arrowcolor=self.ink, bordercolor=self.border,
                        selectbackground=self.field, selectforeground=self.ink, padding=8)
        style.map("NooBlox.TCombobox", fieldbackground=[("readonly", self.field)],
                  foreground=[("readonly", self.ink)])
        self.root.option_add("*TCombobox*Listbox.background", self.field)
        self.root.option_add("*TCombobox*Listbox.foreground", self.ink)
        self.root.option_add("*TCombobox*Listbox.selectBackground", self.accent)
        self.root.option_add("*TCombobox*Listbox.selectForeground", self.accent_ink)
        nav = tk.Frame(self.root, bg=self.card, width=178)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        self.label(nav, "NooBlox", 23, bold=True, color=self.accent).pack(anchor="w", padx=20, pady=(29, 34))
        for page in PAGES:
            self.button(nav, page, lambda page=page: self.show(page), primary=page == self.page, anchor="w").pack(
                fill="x", padx=12, pady=4)
        theme = self.select(nav, self.theme, tuple(THEMES), self.change_theme)
        theme.pack(side="bottom", fill="x", padx=14, pady=(0, 21))
        self.label(nav, "Внешний вид", 10, color=self.muted).pack(side="bottom", anchor="w", padx=18, pady=(0, 3))
        body = tk.Frame(self.root, bg=self.bg)
        body.pack(side="left", fill="both", expand=True, padx=28, pady=24)
        self.label(body, "", 10, color=self.muted, var=self.status).pack(side="bottom", anchor="w", pady=(12, 0))
        render = dict(zip(PAGES, (self.home, self.translation, self.graphics, self.performance)))
        render[self.page](body)

    def label(self, parent, text, size=11, *, bold=False, color=None, var=None, wrap=565):
        return tk.Label(parent, text=text, textvariable=var, bg=parent.cget("bg"), fg=color or self.ink,
                        font=("Segoe UI", size, "bold" if bold else "normal"), anchor="w", justify="left",
                        wraplength=wrap, padx=0, pady=0)

    def button(self, parent, text, callback, *, primary=False, anchor="center"):
        bg, ink = (self.accent, self.accent_ink) if primary else (self.field, self.ink)
        return tk.Button(parent, text=text, command=callback, anchor=anchor, bg=bg, fg=ink,
                         activebackground=self.border if not primary else bg,
                         activeforeground=self.ink if not primary else ink, relief="flat",
                         font=("Segoe UI", 10, "bold"), cursor="hand2", padx=12, pady=8,
                         highlightthickness=1, highlightbackground=parent.cget("bg"), highlightcolor=self.accent)

    def select(self, parent, var, values, callback):
        field = ttk.Combobox(parent, state="readonly", style="NooBlox.TCombobox", textvariable=var, values=values)
        field.bind("<<ComboboxSelected>>", lambda _: callback())
        return field

    def title(self, body, title, caption):
        self.label(body, title, 30, bold=True).pack(anchor="w")
        self.label(body, caption, 10, color=self.muted).pack(anchor="w", pady=(2, 18))

    def panel(self, parent):
        frame = tk.Frame(parent, bg=self.card, highlightthickness=1, highlightbackground=self.border, padx=16, pady=13)
        frame.pack(fill="x", pady=(0, 11))
        return frame

    def row(self, parent):
        frame = tk.Frame(parent, bg=parent.cget("bg"))
        frame.pack(fill="x", pady=4)
        return frame

    def option_row(self, parent, title, var, values, callback=None):
        row = self.row(parent)
        self.label(row, title).pack(side="left")
        self.select(row, var, values, callback or self.save).pack(side="right")

    def show(self, page):
        if self.page == "Перевод":
            self.manual_input = self.input.get("1.0", "end-1c")
        self.page = page
        self.layout()

    def change_theme(self):
        self.save()
        self.show(self.page)

    def home(self, body):
        self.title(body, "Играть в Roblox", "Откройте игру по ссылке или ID. Запуском управляет Roblox Player.")
        play = self.panel(body)
        self.label(play, "Ссылка на игру или Place ID", bold=True).pack(anchor="w", pady=(0, 8))
        actions = self.row(play)
        entry = tk.Entry(actions, textvariable=self.game, bg=self.field, fg=self.ink, insertbackground=self.ink,
                         font=("Segoe UI", 12), relief="flat", highlightthickness=1,
                         highlightbackground=self.border, highlightcolor=self.accent)
        entry.pack(side="left", fill="both", expand=True, padx=(0, 8), ipady=5)
        entry.bind("<Return>", lambda _: self.launch())
        self.button(actions, "Открыть игру", self.launch, primary=True).pack(side="right")
        self.button(play, "Каталог Roblox ↗", lambda: webbrowser.open("https://www.roblox.com/discover")).pack(anchor="w", pady=(8, 0))
        quick = self.panel(body)
        self.label(quick, "Поверх игры", 15, bold=True).pack(anchor="w")
        self.label(quick, "", color=self.muted, var=self.translation_status).pack(anchor="w", pady=(4, 8))
        row = self.row(quick)
        self.button(row, "Перевод всего окна", self.start_full).pack(side="left", padx=(0, 8))
        self.button(row, "Выключить перевод", self.stop_translation).pack(side="left")
        self.label(quick, "", 16, bold=True, var=self.stats_text, color=self.accent).pack(anchor="w", pady=(10, 0))

    def launch(self):
        try:
            url = game_url(self.game.get())
            if not webbrowser.open(url):
                raise OSError("Windows не открыла браузер.")
            self.status.set("Страница игры открыта. Нажмите Play на Roblox.")
        except (ValueError, OSError) as error:
            self.status.set(str(error))

    def translation(self, body):
        self.title(body, "Перевод на экране", "Перевод видимых строк прямо поверх Roblox. Снимки не сохраняются.")
        config = self.panel(body)
        self.option_row(config, "Язык перевода", self.target, LANGUAGES, self.change_translation)
        self.option_row(config, "Письменность на экране", self.script, tuple(OCR_SCRIPTS), self.change_translation)
        self.option_row(config, "Модель Ollama", self.model, MODELS, self.change_translation)
        options = self.panel(body)
        self.label(options, "", color=self.muted, var=self.translation_status).pack(anchor="w", pady=(0, 6))
        row = self.row(options)
        self.button(row, "Всё окно", self.start_full, primary=True).pack(side="left", padx=(0, 8))
        self.button(row, "Выбрать область", lambda: self.select_region("translation")).pack(side="left", padx=(0, 8))
        self.button(row, "Стоп", self.stop_translation).pack(side="left")
        self.label(options, f"Для новых фраз запустите Ollama и загрузите {self.model.get()}.", 9,
                   color=self.muted).pack(anchor="w", pady=(5, 0))
        manual = self.panel(body)
        self.label(manual, "Перевод вручную", 11, bold=True).pack(anchor="w")
        self.input = tk.Text(manual, height=2, bg=self.field, fg=self.ink, insertbackground=self.ink,
                             font=("Segoe UI", 11), relief="flat", wrap="word")
        self.input.pack(fill="x", pady=(6, 2))
        self.input.insert("1.0", self.manual_input)
        self.button(manual, "Перевести текст", self.translate_manual).pack(anchor="w")
        self.label(manual, "", var=self.manual_output).pack(anchor="w", pady=(4, 0))

    def change_translation(self):
        self.save()
        self.reset_translation()
        self.show(self.page)

    def translate_manual(self):
        source = self.input.get("1.0", "end-1c").strip()
        if not source or len(source) > 4000:
            self.manual_output.set("Введите текст длиной от 1 до 4000 знаков.")
            return
        if self.translate_job.busy:
            self.manual_output.set("Дождитесь текущего перевода.")
            return
        target, model = self.target.get(), self.model.get()
        self.manual_output.set("Перевожу…")
        self.translate_job.start(lambda: translate(source, target, model),
                                 lambda result, error: self.manual_output.set(str(error) if error else result))

    def graphics(self, body):
        self.title(body, "Графика", "Текстуры, сглаживание и рендерер. Изменения вступят в силу после перезапуска Roblox.")
        config = self.panel(body)
        self.label(config, "Профили", 13, bold=True).pack(anchor="w")
        row = self.row(config)
        for profile in PROFILES:
            self.button(row, profile, lambda profile=profile: self.preset(profile)).pack(side="left", padx=(0, 6))
        self.option_row(config, "Сглаживание MSAA", self.msaa, (DEFAULT, "1", "2", "4"))
        self.option_row(config, "Детализация текстур", self.texture, (DEFAULT, "0", "1", "2", "3"))
        self.option_row(config, "Предпочитаемый рендерер", self.renderer, (DEFAULT, *RENDERERS))
        row = self.row(config)
        self.button(row, "Применить", self.apply, primary=True).pack(side="left", padx=(0, 8))
        self.button(row, "Восстановить исходные", self.restore).pack(side="left")
        summary = self.panel(body)
        self.label(summary, "Качество графики и лимит FPS", 13, bold=True).pack(anchor="w")
        self.label(summary, "Меняются в меню Esc → Settings внутри Roblox. NooBlox сохраняет профиль отдельно.",
                   10, color=self.muted).pack(anchor="w", pady=(6, 0))

    def preset(self, profile):
        for var, value in zip((self.msaa, self.texture, self.renderer), PROFILES[profile]):
            var.set(value)
        self.save()

    def apply(self):
        try:
            apply_graphics(player_settings(), self.msaa.get(), self.texture.get(), self.renderer.get())
            self.save()
            self.status.set("Профиль записан. Перезапустите Roblox Player.")
        except (ValueError, OSError) as error:
            self.status.set(str(error))

    def restore(self):
        try:
            restore_graphics(player_settings())
            self.status.set("Исходные значения восстановлены. Перезапустите Roblox Player.")
        except (ValueError, OSError) as error:
            self.status.set(str(error))

    def performance(self, body):
        self.title(body, "Статистика", "FPS и задержка считываются с панели Roblox на экране.")
        card = self.panel(body)
        self.label(card, "", 27, bold=True, color=self.accent, var=self.stats_text).pack(anchor="w", pady=(4, 8))
        self.label(card, "", color=self.muted, var=self.stats_status).pack(anchor="w", pady=(0, 5))
        self.label(card, "В игре включите Performance Stats для Ping и попробуйте Shift+F5 для FPS. "
                         "Выделите часть экрана, где видны подписи и числа.", 10, color=self.muted).pack(anchor="w")
        row = self.row(card)
        self.button(row, "Выбрать область", lambda: self.select_region("stats"), primary=True).pack(side="left", padx=(0, 8))
        self.button(row, "Выключить", self.stop_stats).pack(side="left")

    def reset_translation(self):
        self.epoch += 1
        self.cache.clear()
        self.frame = []
        self.notice = ""
        self.retry_after = 0
        self.capture_after = 0
        self.overlay_dirty = True

    def start_full(self):
        self.start_translation(FULL)

    def start_translation(self, region):
        self.reset_translation()
        self.region = region
        self.active = True
        self.translation_status.set("Переключитесь в окно Roblox, чтобы начать перевод.")
        self.status.set("Перевод включён. Переключитесь в Roblox.")

    def stop_translation(self):
        self.active = False
        self.reset_translation()
        self.translation_status.set("Перевод выключен")

    def stop_stats(self):
        self.stats_active = False
        self.stats = (None, None)
        self.stats_text.set("— FPS     — ms")
        self.stats_status.set("Статистика выключена")
        self.overlay_dirty = True

    def select_region(self, feature):
        if self.picking:
            return
        self.picking = True
        self.overlay.hide()
        self.status.set("Переключитесь в Roblox за 4 секунды, затем выделите область мышью.")
        self.root.after(4000, lambda: self.pick_region(feature))

    def pick_region(self, feature):
        try:
            shot = capture(roblox_window(), FULL)
        except OSError:
            shot = None
        if not shot:
            self.picking = False
            self.status.set("Окно Roblox Player должно быть на переднем плане. Повторите выбор.")
            return
        image, bounds = shot
        picker = tk.Toplevel(self.root)
        picker.overrideredirect(True)
        picker.attributes("-topmost", True)
        canvas = tk.Canvas(picker, highlightthickness=0, cursor="crosshair", width=image.width, height=image.height)
        canvas.pack(fill="both", expand=True)
        photo = ImageTk.PhotoImage(image)
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas.create_text(12, 12, anchor="nw", fill="white", text="Выделите область • Esc для отмены",
                           font=("Segoe UI", 13, "bold"))
        box = canvas.create_rectangle(0, 0, 0, 0, outline="#64f0b5", width=3)
        origin = []

        def close(region=None):
            # Retain the screenshot until the selection window is destroyed.
            if photo.width():
                picker.destroy()
            self.picking = False
            if region is None:
                self.status.set("Выбор области отменён")
            elif feature == "translation":
                self.start_translation(region)
            else:
                self.stats_region = region
                self.stats_active = True
                self.stats_after = 0
                self.stats_status.set("Переключитесь в Roblox для чтения FPS и Ping.")
                self.status.set("Статистика включена")

        def drag(event):
            if origin:
                canvas.coords(box, *origin, event.x, event.y)

        def finish(event):
            if not origin:
                return
            x1, x2 = sorted((origin[0], event.x))
            y1, y2 = sorted((origin[1], event.y))
            x1, x2 = max(0, x1), min(image.width, x2)
            y1, y2 = max(0, y1), min(image.height, y2)
            if x2 - x1 >= 30 and y2 - y1 >= 20:
                close((x1 / image.width, y1 / image.height, x2 / image.width, y2 / image.height))

        canvas.bind("<ButtonPress-1>", lambda event: origin.__setitem__(slice(None), [event.x, event.y]))
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", finish)
        picker.bind("<Escape>", lambda _: close())
        position_window(picker, bounds)
        picker.focus_force()

    def screen_done(self, epoch, window, result, error):
        if epoch != self.epoch or window != self.window or not self.active:
            return
        if error:
            self.frame.clear()
            self.notice = f"Ошибка распознавания: {str(error)[:160]}"
            self.translation_status.set(self.notice)
            self.capture_after = time.monotonic() + 8
        elif result is not None:
            lines, box = result
            if self.notice.startswith("Ошибка распознавания:"):
                self.notice = ""
            offset_x, offset_y = box[0] - window[1][0], box[1] - window[1][1]
            self.frame = [(source, (a + offset_x, b + offset_y, c + offset_x, d + offset_y), rgb)
                          for source, (a, b, c, d), rgb in lines]
            if not lines:
                self.translation_status.set("В выбранной области пока нет распознанного текста.")
            else:
                target = self.target.get()
                for source, _, _ in self.frame:
                    known = glossary_translation(source, target)
                    if known:
                        self.cache[source] = known
        self.overlay_dirty = True

    def translation_done(self, epoch, keys, result, error):
        if epoch != self.epoch or not self.active:
            return
        if error:
            self.notice = str(error)[:160]
            self.translation_status.set(self.notice)
            self.retry_after = time.monotonic() + 6
        else:
            self.cache.update(zip(keys, result))
            if len(self.cache) > 4096:
                self.cache = dict(list(self.cache.items())[-2500:])
            self.notice = ""
            self.translation_status.set("Перевод включён")
        self.overlay_dirty = True

    def stats_done(self, window, region, result, error):
        if window != self.window or region != self.stats_region or not self.stats_active:
            return
        self.stats = result if result and not error else (None, None)
        fps, ping = self.stats
        self.stats_text.set(f"{fps or '—'} FPS     {ping or '—'} ms")
        self.stats_status.set(f"Ошибка OCR: {error}" if error else
                              "Данные с панели Roblox" if any(self.stats) else "FPS и Ping не распознаны.")
        self.overlay_dirty = True

    def tick(self):
        window = roblox_window() if (self.active or self.stats_active) and not self.picking else None
        if window != self.window:
            self.window = window
            self.frame.clear()
            self.stats = (None, None)
            self.stats_text.set("— FPS     — ms")
            self.overlay_dirty = True
        for job in (self.read_job, self.translate_job, self.stats_job):
            job.finish()
        if window:
            self.refresh(window)
        else:
            self.overlay.hide()
        self.root.after(125, self.tick)

    def refresh(self, window):
        now = time.monotonic()
        if self.active and not self.read_job.busy and now >= self.capture_after:
            epoch, region, script = self.epoch, self.region, self.script.get()
            self.capture_after = now + (1.0 if region == FULL else 0.55)

            def read_screen():
                shot = capture(window, region)
                return (self.reader.read(shot[0], script), shot[1]) if shot else None

            self.read_job.start(read_screen, lambda result, error: self.screen_done(epoch, window, result, error))
        if self.active and not self.translate_job.busy and now >= self.retry_after:
            pending = list(dict.fromkeys(source for source, _, _ in self.frame if source not in self.cache
                                         and any(char.isalpha() for char in source)))[:16]
            if pending:
                epoch, target, model = self.epoch, self.target.get(), self.model.get()
                self.translate_job.start(lambda: translate_lines(pending, target, model),
                                         lambda result, error: self.translation_done(epoch, pending, result, error))
        if self.stats_active and not self.stats_job.busy and now >= self.stats_after:
            stats_region = self.stats_region
            self.stats_after = now + 1.5

            def read_stats():
                shot = capture(window, stats_region)
                lines = self.stats_reader.read(shot[0], "Латиница", stats=True) if shot else []
                return parse_stats("\n".join(line[0] for line in lines))

            self.stats_job.start(read_stats, lambda result, error: self.stats_done(window, stats_region, result, error))
        if self.overlay_dirty:
            anchor = ("top" if self.stats_region[1] > .45 else "bottom") if self.stats_active else None
            self.overlay.draw(window[1], self.frame, self.cache, anchor, self.stats, self.notice)
            self.overlay_dirty = False


def main():
    use_physical_pixels()
    root = tk.Tk()
    App(root)
    root.mainloop()
