"""brandon's rekordbox utils

A small home screen of cards; each card opens a tool:
  save from sc / save from yt  - download a track or playlist as tagged mp3s
  save from slsk               - search soulseek, pick a result, download it
  spotify track analysis       - load a streaming playlist onto rekordbox's decks so it gets analysed
"""
import json
import math
import os
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from PIL import Image, ImageDraw, ImageFont

import analyze
import media
import slsk

TITLE = "brandon's rekordbox utils"

W, H = 560, 420          # window size
DARK, WHITE, LABEL, LINE, DIM = "#333333", "#ffffff", "#b4b4b4", "#8a8a8a", "#6f6f6f"
CARD, CARD_HOVER = "#3f3f3f", "#4b4b4b"
BUTTONS = {"close": (W - 28, 26), "min": (W - 62, 26)}   # centres of the window buttons
HIT = 15                 # half-size of a window button's clickable area
FILL_SECS = 3.0          # how long the water takes to rise
WAVE = 18                # wave amplitude in px
FADE_SECS = 0.6          # title fade-out once the screen is full
SLIDE = 16               # how far (px) each thing travels as it cascades in
STAGGER = 30             # ms between one thing and the next in a cascade
GLIDE = 0.26             # seconds each thing takes to slide into place
UI_FONTS = ("Bahnschrift", "Segoe UI Variable Text", "Segoe UI")   # first one installed wins
MARGIN = 30
BACK_X = W - 62 - 15 - 14 - 44       # the back button sits just left of the window buttons

if getattr(sys, "frozen", False):
    LOG = Path(tempfile.gettempdir()) / "brandons-rekordbox-utils-error.log"
else:
    LOG = Path(__file__).with_name("error.log")


SLSK_LOG = LOG.with_name(LOG.name.replace("error.log", "slsk.log"))   # what save from slsk did
_slsk_log_lock = threading.Lock()


def read_tags(path):
    """(artist, title) from a downloaded file's own tags; blanks if it has none."""
    try:
        import mutagen
        tags = mutagen.File(path, easy=True)
        first = lambda key: str((tags.get(key) or [""])[0]).strip()
        return first("artist"), first("title")
    except Exception:
        return "", ""


def slsk_log(entry):
    """Add one entry (a dict, see slsk.batch) to slsk.log, one JSON object per line. A saved
    track gets the sharer's file name plus the artist and title from the file's tags."""
    entry = dict(entry, t=time.strftime("%Y-%m-%d %H:%M:%S"))
    item = entry.pop("item", None)
    if item:
        rate = f", {item['bitrate']}k" if item["bitrate"] else ""
        entry.update(file=item["name"], user=item["user"],
                     info=f"{item['size'] / 1048576:.1f}mb{rate}")
    if entry.get("path"):
        entry["artist"], entry["title"] = read_tags(entry["path"])
    try:
        with _slsk_log_lock, open(SLSK_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def log_error(text):
    try:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + text + "\n")
    except OSError:
        pass


# ------------------------------------------------------------ splash drawing
def load_font(size):
    try:  # Bahnschrift ships with Windows 10/11; it is a variable font, so pick a weight
        font = ImageFont.truetype("bahnschrift.ttf", size)
        try:
            for name in font.get_variation_names():
                if (name.decode() if isinstance(name, bytes) else name) == "SemiBold":
                    font.set_variation_by_name(name)
        except Exception:
            pass
        return font
    except OSError:
        pass
    for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def fitted_font():
    """The biggest title font (up to 34) that still fits the window."""
    for size in range(34, 17, -1):
        font = load_font(size)
        if font.getlength(TITLE) <= W - 100:
            break
    return font


def glyph(kind):
    """Small anti-aliased mask for a window button: a dash (minimise) or a cross (close)."""
    s, size, r = 4, 24, 5
    mask = Image.new("L", (size * s, size * s), 0)
    draw = ImageDraw.Draw(mask)
    c, r, w = size * s / 2, r * s, round(1.5 * s)
    if kind == "close":
        draw.line([(c - r, c - r), (c + r, c + r)], fill=255, width=w)
        draw.line([(c - r, c + r), (c + r, c - r)], fill=255, width=w)
    else:
        draw.line([(c - r, c), (c + r, c)], fill=255, width=w)
    return mask.resize((size, size), Image.LANCZOS)


FONT = fitted_font()
SMALL = load_font(14)                 # the name in the top-left corner
GLYPHS = {kind: glyph(kind) for kind in BUTTONS}


def mix(a, b, e):
    """Blend two #rrggbb colours: e=0 gives a, e=1 gives b."""
    pa, pb = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (a, b))
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * e) for x, y in zip(pa, pb))


def draw_buttons(img, colour, hover=None):
    for kind, (cx, cy) in BUTTONS.items():
        shade = colour if kind != hover else ("#ff6b6b" if kind == "close" else LINE)
        img.paste(shade, (cx - 12, cy - 12), GLYPHS[kind])


def title_layer(bg, fg):
    img = Image.new("RGB", (W, H), bg)
    ImageDraw.Draw(img).text((W / 2, H / 2), TITLE, font=FONT, fill=fg, anchor="mm")
    draw_buttons(img, fg)
    return img


def render_fill(progress, t, normal, inverted):
    """White screen with dark text; dark 'water' with a wavy top rises from the
    bottom, and the text shows white wherever the water covers it."""
    level = (H + WAVE + 4) - progress * (H + 2 * WAVE + 8)
    s = 2  # draw the water mask at 2x and scale down for a smooth edge
    pts = [(x * s, (level + WAVE * 0.7 * math.sin(x / 95 + t * 2.3)
                    + WAVE * 0.3 * math.sin(x / 52 - t * 3.1 + 1.0)) * s)
           for x in range(-6, W + 12, 6)]
    pts += [(W * s + 12, H * s), (-12, H * s)]
    mask = Image.new("L", (W * s, H * s), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    mask = mask.resize((W, H), Image.BILINEAR)
    return Image.composite(inverted, normal, mask)


def render_title_fade(e):
    """Fully dark screen with the white title fading away (e: 0 -> 1)."""
    img = Image.new("RGB", (W, H), DARK)
    draw = ImageDraw.Draw(img)
    draw.text((W / 2, H / 2), TITLE, font=FONT, fill=mix(WHITE, DARK, e), anchor="mm")
    draw.text((MARGIN, BUTTONS["close"][1]), TITLE, font=SMALL, fill=mix(DARK, WHITE, e), anchor="lm")
    draw_buttons(img, WHITE)
    return img


def render_backdrop(hover=None):
    """What sits behind every page: plain dark, plus the two window buttons."""
    img = Image.new("RGB", (W, H), DARK)
    ImageDraw.Draw(img).text((MARGIN, BUTTONS["close"][1]), TITLE, font=SMALL, fill=WHITE, anchor="lm")
    draw_buttons(img, WHITE, hover)
    return img


# ------------------------------------------------------------ page building
class Part:
    """One widget on a page. It slides up from a small offset and fades in when shown."""

    def __init__(self, app, widget, x, y, w, h, tint):
        self.app, self.widget, self.tint = app, widget, tint
        self.x, self.y, self.w, self.h = x, y, w, h

    def hide(self):
        self.widget.place_forget()

    def show(self, delay, gen):
        self.app.after(delay, lambda: self.step(gen, time.perf_counter()))
        return delay + STAGGER

    def step(self, gen, t0):
        if gen != self.app.gen:              # the page changed while this was animating
            return
        k = min((time.perf_counter() - t0) / GLIDE, 1)
        e = 1 - (1 - k) ** 3
        self.tint(e)
        self.widget.place(x=self.x, y=self.y + round(SLIDE * (1 - e)), width=self.w, height=self.h)
        if k < 1:
            self.app.after(5, lambda: self.step(gen, t0))


class CardRow(tk.Canvas):
    """A row of cards. Centred when they fit; scrolls sideways (wheel or drag) when they don't.

    Square-cornered cards sitting GAP px apart; the block of rows is centred in the window.
    """
    CW, CH, GAP, TOP = 180, 110, 10, 0
    DROP = min(SLIDE, GAP)                # how far a card travels as it cascades in

    @classmethod
    def row_y(cls, index, rows):
        """Top of row `index` when `rows` rows are stacked and centred vertically."""
        return (H - rows * cls.CH - (rows - 1) * cls.GAP) / 2 + index * (cls.CH + cls.GAP)

    def __init__(self, app, y, cards):
        super().__init__(app, width=W, height=self.CH + self.DROP, bg=DARK,
                         highlightthickness=0, bd=0)
        self.app, self.y = app, y
        total = len(cards) * self.CW + (len(cards) - 1) * self.GAP
        self.max_scroll = max(total + 2 * self.GAP - W, 0)
        x0 = self.GAP if self.max_scroll else (W - total) / 2
        self.cards = []
        for i, (title, blurb, command) in enumerate(cards):
            x, tag = x0 + i * (self.CW + self.GAP), f"card{i}"
            rect = self.create_rectangle(x, self.TOP, x + self.CW, self.TOP + self.CH,
                                         fill=DARK, outline="", tags=(tag, "cards"))
            head = self.create_text(x + 16, self.TOP + 14, anchor="nw", text=title, fill=DARK,
                                    font=(app.ui, 12), width=self.CW - 32, tags=(tag, "cards"))
            box = self.bbox(head)                         # the title may wrap onto two lines
            below = (box[3] if box else self.TOP + 34) + 5
            body = self.create_text(x + 16, below, anchor="nw", text=blurb, fill=DARK,
                                    font=(app.ui, 9), width=self.CW - 32, tags=(tag, "cards"))
            self.cards.append({"tag": tag, "rect": rect, "head": head, "body": body, "x": x,
                               "command": command, "e": 0.0, "dy": 0, "hover": False})
        self.pos = self.target = 0.0          # sideways scroll offset
        self.scrolling = False
        self.press = None
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<Motion>", self.on_move)
        self.bind("<Leave>", lambda e: self.set_hover(None))
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Shift-MouseWheel>", self.on_wheel)

    # reveal / hide
    def paint(self, card):
        e = card["e"]
        self.itemconfig(card["rect"], fill=mix(DARK, CARD_HOVER if card["hover"] else CARD, e))
        self.itemconfig(card["head"], fill=mix(DARK, WHITE, e))
        self.itemconfig(card["body"], fill=mix(DARK, LABEL, e))

    def reveal(self, card, e):
        dy = round(self.DROP * (1 - e))
        self.move(card["tag"], 0, dy - card["dy"])
        card["dy"], card["e"] = dy, e
        self.paint(card)

    def hide(self):
        self.place_forget()

    def show(self, delay, gen):
        self.scroll_to(0)
        self.target = 0.0
        for card in self.cards:
            card["hover"] = False
            self.reveal(card, 0)
        self.place(x=0, y=self.y)
        for i, card in enumerate(self.cards):
            self.app.after(delay, lambda c=card: self.step(c, gen, time.perf_counter()))
            delay += STAGGER
        return delay

    def step(self, card, gen, t0):
        if gen != self.app.gen:
            return
        k = min((time.perf_counter() - t0) / GLIDE, 1)
        e = 1 - (1 - k) ** 3
        self.reveal(card, e)
        if k < 1:
            self.app.after(5, lambda: self.step(card, gen, t0))

    # pointer
    def card_at(self, event):
        x = event.x + self.pos
        for card in self.cards:
            if card["x"] <= x <= card["x"] + self.CW and self.TOP <= event.y <= self.TOP + self.CH:
                return card
        return None

    def set_hover(self, card):
        for other in self.cards:
            if other["hover"] != (other is card):
                other["hover"] = other is card
                self.paint(other)
        self.config(cursor="hand2" if card else "")

    def on_move(self, event):
        self.set_hover(self.card_at(event))

    def on_press(self, event):
        self.press = {"x": event.x_root, "pos": self.pos, "moved": False}
        self.app.begin_drag(event)

    def on_drag(self, event):
        if not self.press:
            return
        dx = event.x_root - self.press["x"]
        if abs(dx) > 4:
            self.press["moved"] = True
        if self.max_scroll:                               # drag the row sideways
            self.scroll_to(self.press["pos"] - dx)
            self.target = self.pos
        elif self.press["moved"] or not self.card_at(event):
            self.press["moved"] = True
            self.app.on_drag(event)                       # nothing to scroll: move the window

    def on_release(self, event):
        card = self.card_at(event)
        if self.press and not self.press["moved"] and card:
            card["command"]()
        self.press = None

    def on_wheel(self, event):
        if not self.max_scroll:
            return
        self.target = min(max(self.target - event.delta / 120 * 110, 0), self.max_scroll)
        if not self.scrolling:
            self.scrolling = True
            self.glide(time.perf_counter())

    def glide(self, last):
        now = time.perf_counter()
        gap = self.target - self.pos
        if abs(gap) < 0.5:
            self.scroll_to(self.target)
            self.scrolling = False
            return
        self.scroll_to(self.pos + gap * min((now - last) * 12, 1))
        self.after(5, lambda: self.glide(now))

    def scroll_to(self, pos):
        pos = min(max(pos, 0), self.max_scroll)
        self.move("cards", self.pos - pos, 0)
        self.pos = pos


# ---------------------------------------------------------------------- app
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        from PIL import ImageTk
        self.ImageTk = ImageTk
        self.title(TITLE)
        self.configure(bg=WHITE)
        self.resizable(False, False)
        x = (self.winfo_screenwidth() - W) // 2
        y = (self.winfo_screenheight() - H) // 2
        self.geometry(f"{W}x{H}+{x}+{max(y - 30, 0)}")
        families = set(tkfont.families())
        self.ui = next((f for f in UI_FONTS if f in families), "TkDefaultFont")
        self.make_borderless()

        self.canvas = tk.Canvas(self, width=W, height=H, bg=WHITE, highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0)
        self.image_id = self.canvas.create_image(0, 0, anchor="nw")
        self.ready = False                # True once the intro has finished
        self.hover = self.pressed = None
        self.grab = (0, 0)
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<Motion>", self.on_hover)
        self.canvas.bind("<Leave>", lambda e: self.on_hover(None))
        self.normal = title_layer(WHITE, DARK)
        self.inverted = title_layer(DARK, WHITE)
        self.photo = None

        self.gen = 0                      # bumped on every page change; stale animations stop
        self.page = None
        self.tools = {"sc": Saver(self, "sc"), "yt": Saver(self, "yt"), "slsk": Seeker(self),
                      "spotify": Analyzer(self)}
        self.pages = {name: tool.parts for name, tool in self.tools.items()}
        self.pages["slsklog"] = self.tools["slsk"].log_parts
        self.pages["home"] = [
            CardRow(self, CardRow.row_y(0, 2), [
                ("save from sc", "a soundcloud track or playlist, as tagged mp3s",
                 lambda: self.show_page("sc")),
                ("save from yt", "a youtube track or playlist, as tagged mp3s",
                 lambda: self.show_page("yt")),
            ]),
            CardRow(self, CardRow.row_y(1, 2), [
                ("save from slsk", "search soulseek, pick a file, save it",
                 lambda: self.show_page("slsk")),
                ("spotify track analysis", "load a streaming playlist onto the decks so it gets analyzed",
                 lambda: self.show_page("spotify")),
            ]),
        ]

        self.show(render_fill(0, 0, self.normal, self.inverted))
        self.update()
        self.t0 = time.perf_counter() + 0.3
        self.after(300, self.fill_step)

    def report_callback_exception(self, exc, value, tb):
        log_error("".join(traceback.format_exception(exc, value, tb)))

    # ---- custom top bar: no native title bar, just two buttons drawn on the background
    def make_borderless(self):
        self.hwnd = None
        if sys.platform != "win32":
            return
        import ctypes
        self.overrideredirect(True)
        self.update_idletasks()
        user32 = ctypes.windll.user32
        self.hwnd = user32.GetParent(self.winfo_id())
        style = user32.GetWindowLongW(self.hwnd, -20)             # extended window style
        user32.SetWindowLongW(self.hwnd, -20, (style & ~0x80) | 0x40000)  # keep a taskbar button
        self.withdraw()
        self.after(10, self.deiconify)
        self.after(60, self.focus_force)

    def hit(self, event):
        for kind, (cx, cy) in BUTTONS.items():
            if abs(event.x - cx) <= HIT and abs(event.y - cy) <= HIT:
                return kind
        return None

    def begin_drag(self, event):
        self.pressed = None
        self.grab = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def on_press(self, event):
        self.canvas.focus_set()
        self.begin_drag(event)
        self.pressed = self.hit(event)

    def on_drag(self, event):          # drag anywhere on the background to move the window
        if not self.pressed:
            self.geometry(f"+{event.x_root - self.grab[0]}+{event.y_root - self.grab[1]}")

    def on_release(self, event):
        if self.pressed and self.hit(event) == self.pressed:
            if self.pressed == "close":
                self.close()
            elif self.hwnd:
                import ctypes
                ctypes.windll.user32.ShowWindow(self.hwnd, 6)     # minimise
            else:
                self.iconify()
        self.pressed = None

    def on_hover(self, event):
        over = self.hit(event) if event else None
        if self.ready and over != self.hover:
            self.hover = over
            self.show(render_backdrop(over))
        self.canvas.config(cursor="hand2" if over else "")

    def close(self):
        for tool in self.tools.values():
            tool.shutdown()
        media.cleanup()                   # unsaved downloads are thrown away
        self.destroy()

    # ---- intro animation: water rises -> title fades -> home cards cascade in
    def show(self, image):
        if self.photo is None:
            self.photo = self.ImageTk.PhotoImage(image)
            self.canvas.itemconfig(self.image_id, image=self.photo)
        else:
            self.photo.paste(image)              # reuse one image: much faster per frame
        self.update_idletasks()

    def fill_step(self):
        # position depends only on the clock, so uneven frame timing can't cause jumps
        t = max(time.perf_counter() - self.t0, 0)
        k = min(t / FILL_SECS, 1)
        progress = 0.5 - 0.5 * math.cos(math.pi * k)     # gentle ease in and out
        if k >= 1:
            self.t0 = time.perf_counter()
            self.show(render_title_fade(0))
            self.after(250, self.fade_step)
            return
        self.show(render_fill(progress, t, self.normal, self.inverted))
        self.after(1, self.fill_step)

    def fade_step(self):
        k = min(max((time.perf_counter() - self.t0 - 0.25) / FADE_SECS, 0), 1)
        self.show(render_title_fade(k * k * (3 - 2 * k)))
        if k < 1:
            self.after(1, self.fade_step)
            return
        self.configure(bg=DARK)
        self.show(render_backdrop())
        self.ready = True
        self.show_page("home")
        # warm the download libraries up once the cards are in
        self.after(900, lambda: threading.Thread(target=self.warm_up, daemon=True).start())

    @staticmethod
    def warm_up():
        try:
            media.cleanup()               # leftovers from a previous run
            media.load()
        except Exception:
            log_error(traceback.format_exc())

    def show_page(self, name):
        self.gen += 1
        for part in self.pages.get(self.page, []):
            part.hide()
        self.page = name
        delay = 40
        for part in self.pages[name]:
            delay = part.show(delay, self.gen)

    def run_bg(self, work, done, fail):
        """Run work() off the UI thread, then done(result) or fail(error) back on it."""
        def runner():
            try:
                result = work()
            except Exception as exc:
                if not isinstance(exc, media.Cancelled):
                    log_error(traceback.format_exc())
                self.post(lambda e=exc: fail(e))
            else:
                self.post(lambda: done(result))
        threading.Thread(target=runner, daemon=True).start()

    def post(self, callback):
        try:
            self.after(0, callback)
        except (RuntimeError, tk.TclError):
            pass                          # the window has been closed

    # ---- widgets (everything starts dark-on-dark, i.e. invisible, and is tinted in)
    def field(self, page, label, var, x, y, w):
        """A label, a borderless text entry and an underline beneath it."""
        frame = tk.Frame(self, bg=DARK)
        lab = tk.Label(frame, text=label, bg=DARK, fg=DARK, font=(self.ui, 9), anchor="w",
                       padx=0, bd=0)
        lab.place(x=0, y=0, width=w, height=16)
        entry = tk.Entry(frame, textvariable=var, relief="flat", bd=0, bg=DARK, fg=DARK,
                         insertbackground=WHITE, selectbackground="#666666",
                         selectforeground=WHITE, disabledbackground=DARK,
                         disabledforeground=DIM, font=(self.ui, 11), highlightthickness=0)
        entry.place(x=0, y=19, width=w, height=24)
        line = tk.Frame(frame, bg=DARK)
        line.place(x=0, y=46, width=w, height=1)
        entry.bind("<FocusIn>", lambda e: line.config(bg=WHITE))
        entry.bind("<FocusOut>", lambda e: line.config(bg=LINE))

        def tint(e):
            lab.config(fg=mix(DARK, LABEL, e))
            entry.config(fg=mix(DARK, WHITE, e))
            line.config(bg=mix(DARK, LINE, e))
        page.append(Part(self, frame, x, y, w, 48, tint))
        return entry

    def choice(self, page, label, options, x, y, w):
        """Like a field, but clicking cycles through fixed options. Returns a getter."""
        frame = tk.Frame(self, bg=DARK, cursor="hand2")
        lab = tk.Label(frame, text=label, bg=DARK, fg=DARK, font=(self.ui, 9), anchor="w",
                       padx=0, bd=0)
        lab.place(x=0, y=0, width=w, height=16)
        value = tk.Label(frame, text=options[0] if options else "", bg=DARK, fg=DARK, font=(self.ui, 11),
                         anchor="w", padx=0, bd=0)
        value.place(x=0, y=19, width=w, height=24)
        line = tk.Frame(frame, bg=DARK)
        line.place(x=0, y=46, width=w, height=1)
        options = list(options)
        state = {"i": 0}

        def get():
            return options[state["i"]] if options else ""

        def cycle(_event):
            if options:
                state["i"] = (state["i"] + 1) % len(options)
                value.config(text=get())

        def set_options(new, select=None):
            """Swap the list of options (keeps the current pick if it is still there)."""
            keep = select if select in new else get()
            options[:] = list(new)
            state["i"] = options.index(keep) if keep in options else 0
            value.config(text=get())
        get.set_options = set_options

        def tint(e):
            lab.config(fg=mix(DARK, LABEL, e))
            value.config(fg=mix(DARK, WHITE, e))
            line.config(bg=mix(DARK, LINE, e))
        for widget in (frame, lab, value, line):
            widget.bind("<Button-1>", cycle)
        page.append(Part(self, frame, x, y, w, 48, tint))
        return get

    def button(self, page, text, command, x, y, w, h=28):
        """Text with an underline. Returns a function that enables/disables it."""
        frame = tk.Frame(self, bg=DARK, cursor="hand2")
        lab = tk.Label(frame, text=text, bg=DARK, fg=DARK, font=(self.ui, 10), bd=0)
        lab.place(x=0, y=0, width=w, height=h - 2)
        line = tk.Frame(frame, bg=DARK)
        line.place(x=0, y=h - 1, width=w, height=1)
        state = {"on": True, "hover": False, "e": 0.0}

        def paint():
            fg = WHITE if state["on"] else DIM
            under = (WHITE if state["hover"] else LINE) if state["on"] else "#555555"
            lab.config(fg=mix(DARK, fg, state["e"]))
            line.config(bg=mix(DARK, under, state["e"]))

        def set_hover(value):
            state["hover"] = value
            paint()

        def set_enabled(value):
            state["on"] = bool(value)
            for widget in (frame, lab, line):
                widget.config(cursor="hand2" if value else "")
            paint()

        def tint(e):
            state["e"] = e
            paint()

        def click(_event):
            if state["on"]:
                command()

        for widget in (frame, lab, line):
            widget.bind("<Button-1>", click)
            widget.bind("<Enter>", lambda e: set_hover(True))
            widget.bind("<Leave>", lambda e: set_hover(False))
        page.append(Part(self, frame, x, y, w, h, tint))
        return set_enabled

    def note(self, page, text, x, y, w, h, colour=LABEL):
        """Plain wrapped text. `text` is a string or a StringVar."""
        options = {"textvariable": text} if isinstance(text, tk.StringVar) else {"text": text}
        lab = tk.Label(self, bg=DARK, fg=DARK, font=(self.ui, 9), wraplength=w, justify="left",
                       anchor="nw" if h > 40 else "w", padx=0, bd=0, **options)
        page.append(Part(self, lab, x, y, w, h, lambda e: lab.config(fg=mix(DARK, colour, e))))

    def error(self, exc):
        messagebox.showerror(TITLE, media.friendly(exc), parent=self)


class StatusBox(tk.Toplevel):
    """A small always-on-top box in the corner of the screen. It never takes keyboard
    focus, so it can sit over rekordbox while keys are being sent to it. Click it to stop."""
    BW, BH = 290, 74

    def __init__(self, app, heading, status, on_click):
        super().__init__(app)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#5c5c5c")                       # shows through as a 1 px border
        x = self.winfo_screenwidth() - self.BW - 24
        y = self.winfo_screenheight() - self.BH - 72       # clear of the taskbar
        self.geometry(f"{self.BW}x{self.BH}+{x}+{y}")
        inner = tk.Frame(self, bg=DARK)
        inner.place(x=1, y=1, width=self.BW - 2, height=self.BH - 2)
        head = tk.Label(inner, text=heading, bg=DARK, fg=LABEL, font=(app.ui, 9), anchor="w",
                        padx=0, bd=0)
        head.place(x=12, y=8, width=150, height=16)
        hint = tk.Label(inner, text="click to stop", bg=DARK, fg=DIM, font=(app.ui, 9),
                        anchor="e", padx=0, bd=0)
        hint.place(x=self.BW - 2 - 12 - 100, y=8, width=100, height=16)
        body = tk.Label(inner, textvariable=status, bg=DARK, fg=WHITE, font=(app.ui, 10),
                        wraplength=self.BW - 26, justify="left", anchor="nw", padx=0, bd=0)
        body.place(x=12, y=30, width=self.BW - 26, height=self.BH - 38)
        for widget in (self, inner, head, hint, body):
            widget.bind("<Button-1>", lambda e: on_click())
        self.update_idletasks()
        if sys.platform == "win32":
            try:   # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW: clicking it doesn't pull focus off rekordbox
                import ctypes
                user32 = ctypes.windll.user32
                hwnd = user32.GetParent(self.winfo_id())
                user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x80)
            except Exception:
                pass


# -------------------------------------------------------------------- tools
class Saver:
    """save from sc / save from yt: fetch details, download to a temp folder, then save.

    Download and save are separate so the details can be edited while the audio downloads.
    Fetching a different link before saving throws the unsaved download away.
    """

    def __init__(self, app, source):
        self.app, self.source = app, source
        self.job = None                   # the current link: info, temp folder, downloaded items
        self.busy_saving = False
        self.parts = p = []
        m, step, y = MARGIN, 58, 54
        name = media.NAMES[source].lower()
        self.url = tk.StringVar()
        self.folder = tk.StringVar(value=str(media.MUSIC_DIR / media.NAMES[source]))
        self.vars = {f: tk.StringVar() for f in media.FIELDS}
        self.status = tk.StringVar()

        app.button(p, "back", lambda: app.show_page("home"), BACK_X, 14, 44, 24)
        app.field(p, f"{name} link (track or playlist)", self.url, m, y, 414)
        self.fetch_enable = app.button(p, "fetch", self.on_fetch, m + 432, y + 19, 68)
        y += step
        self.title_entry = app.field(p, "title", self.vars["Title"], m, y, 296)
        app.field(p, "artist", self.vars["Artist"], m + 314, y, 186)
        y += step
        app.field(p, "album", self.vars["Album"], m, y, 240)
        app.field(p, "genre", self.vars["Genre"], m + 258, y, 150)
        app.field(p, "year", self.vars["Year"], m + 426, y, 74)
        y += step
        if source == "yt":
            app.field(p, "comment", self.vars["Comment"], m, y, 330)
            self.browser = app.choice(p, "youtube sign-in (click to change)", media.BROWSERS,
                                      m + 348, y, 152)
        else:
            app.field(p, "comment", self.vars["Comment"], m, y, 500)
            self.browser = lambda: "none"
        y += step
        app.field(p, "save to", self.folder, m, y, 414)
        app.button(p, "browse", self.on_browse, m + 432, y + 19, 68)
        y += step + 12
        app.note(p, self.status, m, y, 300, 34)
        self.download_enable = app.button(p, "download", self.on_download, m + 318, y + 3, 92)
        self.save_enable = app.button(p, "save", self.on_save, m + 428, y + 3, 72)
        self.save_enable(False)           # greyed out until something has been downloaded

    # ---- job bookkeeping
    def drop_job(self):
        """Forget the current link. An unsaved download (finished or in flight) is deleted."""
        job, self.job = self.job, None
        if job:
            job["cancel"].set()
            if not job["downloading"]:
                media.discard(job["folder"])   # an in-flight download deletes itself when it stops
        self.save_enable(False)
        self.download_enable(True)
        self.title_entry.config(state="normal")

    def shutdown(self):
        if self.job:
            self.job["cancel"].set()

    def on_browse(self):
        chosen = filedialog.askdirectory(initialdir=self.folder.get(), parent=self.app)
        if chosen:
            self.folder.set(chosen)

    # ---- fetch
    def on_fetch(self, then_download=False):
        url = self.url.get().strip()
        if not url or self.busy_saving:
            return
        self.drop_job()
        job = self.job = {"url": url, "info": None, "folder": None, "items": None,
                          "downloading": False, "cancel": threading.Event()}
        browser = self.browser()
        self.fetch_enable(False)
        self.download_enable(False)
        self.status.set("fetching details…")

        def done(info):
            if job is not self.job:
                return
            job["info"] = info
            for field, value in info["details"].items():
                self.vars[field].set(value)
            self.fetch_enable(True)
            self.download_enable(True)
            if info["playlist"]:
                self.title_entry.config(state="disabled")
                self.status.set(f"playlist: {info['count']} tracks. each keeps its own details; "
                                "anything you fill in here applies to all.")
            else:
                self.status.set("details loaded. download whenever you like.")
            if then_download:
                self.start_download()

        def fail(exc):
            if job is not self.job:
                return
            self.job = None
            self.fetch_enable(True)
            self.download_enable(True)
            self.status.set("couldn't fetch that link.")
            self.app.error(exc)
        self.app.run_bg(lambda: media.fetch(url, browser), done, fail)

    # ---- download (into a temp folder)
    def on_download(self):
        url = self.url.get().strip()
        if not url or self.busy_saving:
            return
        if not self.job or self.job["url"] != url or not self.job["info"]:
            self.on_fetch(then_download=True)       # new link: look it up first
        else:
            self.start_download()

    def start_download(self):
        job = self.job
        if not job or job["downloading"] or job["items"]:
            return
        job["folder"] = media.TEMP_ROOT / uuid.uuid4().hex
        job["downloading"] = True
        playlist = job["info"]["playlist"]
        browser = self.browser()
        self.download_enable(False)
        self.status.set("downloading… you can edit the details meanwhile.")
        last = [0.0]

        def progress(fraction, index, count):       # called from the download thread
            now = time.monotonic()
            if now - last[0] < 0.2 or job is not self.job:
                return
            last[0] = now
            pct = f" {fraction:.0%}" if fraction is not None else ""
            where = f" track {index} of {count}" if playlist and index and count else ""
            self.app.post(lambda: job is self.job and self.status.set(f"downloading{where}…{pct}"))

        def done(items):
            job["downloading"] = False
            if job is not self.job:                 # a new link was fetched meanwhile
                media.discard(job["folder"])
                return
            job["items"] = items
            self.save_enable(True)
            count = f"{len(items)} tracks" if playlist else "track"
            self.status.set(f"{count} downloaded. save when the details look right.")

        def fail(exc):
            job["downloading"] = False
            media.discard(job["folder"])
            if job is not self.job:
                return
            self.download_enable(True)
            if not isinstance(exc, media.Cancelled):
                self.status.set("download failed.")
                self.app.error(exc)
        self.app.run_bg(lambda: media.download(job["url"], job["folder"], browser, progress,
                                               job["cancel"].is_set, playlist), done, fail)

    # ---- save (tag + move into the music folder)
    def on_save(self):
        job = self.job
        if not job or not job["items"] or self.busy_saving:
            return
        form = {f: v.get().strip() for f, v in self.vars.items()}
        playlist = job["info"]["name"] if job["info"]["playlist"] else None
        if not playlist and not form["Title"]:
            messagebox.showinfo(TITLE, "give the track a title first.", parent=self.app)
            return
        folder = self.folder.get().strip()
        items = job["items"]
        self.busy_saving = True
        self.save_enable(False)
        self.fetch_enable(False)
        self.status.set("saving…")

        def finish():
            self.busy_saving = False
            self.fetch_enable(True)

        def done(result):
            target, saved = result
            finish()
            media.discard(job["folder"])
            job["items"] = None
            if job is self.job:
                self.download_enable(True)
            what = f"{len(saved)} tracks" if playlist else saved[0].name
            self.status.set(f"saved {what} to {target}")

        def fail(exc):
            finish()
            self.save_enable(True)
            self.status.set("couldn't save.")
            self.app.error(exc)
        self.app.run_bg(lambda: media.save(items, form, folder, playlist, self.source == "yt"),
                        done, fail)


class Analyzer:
    """spotify track analysis: drives rekordbox with key presses (see analyze.py)."""

    HELP = ("rekordbox only analyzes a streaming track once it's on a deck. this loads a playlist "
            "onto the decks for you and skips tracks that are already analyzed.\n"
            "in rekordbox (performance mode): open the playlist picked below, sort it by key so "
            "the tracks with no key are at the top, click the top track, then press start. a small "
            "box in the corner of the screen shows progress. switching to another window stops it.")
    LOAD_KEYS = {"shift + arrows": "shift-arrows", "ctrl + numbers": "ctrl-numbers"}
    BLIND = "another list (sort by #; loads every row from the one you click)"

    def __init__(self, app):
        self.app = app
        self.stop = threading.Event()
        self.box = None
        self.picked_id = None             # playlist id used last time (None = no choice made yet)
        self.parts = p = []
        m = MARGIN
        defaults = analyze.Settings()
        self.vars = {key: tk.StringVar(value=f"{getattr(defaults, key):g}") for key in (
            "decks", "total_tracks", "seconds_per_track", "track_timeout", "batch_size",
            "batch_pause_seconds", "limit_cooldown_seconds")}
        self.playlist_ids = {}            # label shown in the picker -> rekordbox playlist id
        self.status = tk.StringVar()

        app.button(p, "back", lambda: app.show_page("home"), BACK_X, 14, 44, 24)
        app.note(p, self.HELP, m, 52, 500, 84)
        y = 140
        self.playlist = app.choice(p, "playlist (click to change)", [self.BLIND], m, y, 500)
        y += 58
        app.field(p, "decks", self.vars["decks"], m, y, 60)
        app.field(p, "tracks to load", self.vars["total_tracks"], m + 78, y, 100)
        app.field(p, "seconds between loads", self.vars["seconds_per_track"], m + 196, y, 150)
        app.field(p, "wait after a pass (sec)", self.vars["track_timeout"], m + 364, y, 136)
        y += 58
        app.field(p, "tracks per batch", self.vars["batch_size"], m, y, 110)
        app.field(p, "batch pause (sec)", self.vars["batch_pause_seconds"], m + 128, y, 120)
        app.field(p, "limit wait (sec)", self.vars["limit_cooldown_seconds"], m + 266, y, 110)
        self.load_keys = app.choice(p, "load keys", list(self.LOAD_KEYS), m + 394, y, 106)
        p.append(self)                    # so show() below runs whenever this page opens
        y = 356
        app.note(p, self.status, m, y, 320, 34)
        self.start_enable = app.button(p, "start", self.on_start, m + 338, y + 3, 72)
        self.stop_enable = app.button(p, "stop", self.stop.set, m + 428, y + 3, 72)
        self.stop_enable(False)

    def shutdown(self):
        self.stop.set()

    # this object sits in its own page list: opening the page re-reads rekordbox's library
    def hide(self):
        pass

    def show(self, delay, gen):
        self.refresh()
        return delay

    def refresh(self):
        """List rekordbox's playlists with how many tracks each still has to analyze."""
        def work():
            import rbdb
            return rbdb.playlists()

        def done(found):
            label = lambda p: f"{p['name']}  ({p['left']} of {p['total']} left to analyze)"
            self.playlist_ids = {label(p): p["id"] for p in found}
            if self.picked_id == "":                       # "another list" was used last time
                pick = self.BLIND
            else:                                          # same playlist as last time, else the
                pick = next((label(p) for p in found if p["id"] == self.picked_id), None) \
                    or next((label(p) for p in found if p["left"]), None)   # first with work left
            self.playlist.set_options(list(self.playlist_ids) + [self.BLIND], pick)

        def fail(exc):
            self.playlist_ids = {}
            self.playlist.set_options([self.BLIND])
            self.status.set(f"couldn't read rekordbox's library, so nothing can be skipped. {exc}")
        self.app.run_bg(work, done, fail)

    def close_box(self, box=None):
        box = box or self.box
        if box is not None:
            try:
                box.destroy()
            except tk.TclError:
                pass
            if box is self.box:
                self.box = None

    def on_start(self):
        try:
            values = {key: float(var.get()) for key, var in self.vars.items()}
            settings = analyze.Settings(
                total_tracks=int(values["total_tracks"]), decks=int(values["decks"]),
                batch_size=int(values["batch_size"]), seconds_per_track=values["seconds_per_track"],
                batch_pause_seconds=values["batch_pause_seconds"],
                limit_cooldown_seconds=values["limit_cooldown_seconds"],
                track_timeout=values["track_timeout"],
                load_keys=self.LOAD_KEYS[self.load_keys()],
                playlist_id=self.playlist_ids.get(self.playlist(), ""))
            if settings.total_tracks < 1 or settings.seconds_per_track < 1:
                raise ValueError
        except ValueError:
            messagebox.showinfo(TITLE, "those settings need to be numbers (at least 1 track, "
                                       "at least 1 second per track).", parent=self.app)
            return
        self.picked_id = settings.playlist_id
        self.stop.clear()
        self.start_enable(False)
        self.stop_enable(True)
        self.status.set("looking for rekordbox…")
        self.close_box()
        self.box = StatusBox(self.app, "track analysis", self.status, self.stop.set)
        last = [None]

        def log(message):                           # called from the worker thread
            if message != last[0]:
                last[0] = message
                self.app.post(lambda: self.status.set(message))

        def finish(message):
            self.start_enable(True)
            self.stop_enable(False)
            self.status.set(message)
            self.app.lift()
            if self.app.page == "spotify":
                self.refresh()                     # update the "left to analyze" counts
            self.app.after(6000, lambda box=self.box: self.close_box(box))   # leave the result up briefly

        self.app.run_bg(lambda: analyze.run(settings, log, self.stop.is_set),
                        finish, lambda exc: finish(str(exc)))


def mono_font():
    families = set(tkfont.families())
    return next((f for f in ("Cascadia Mono", "Consolas") if f in families), "TkFixedFont")


class LogView:
    """The page behind save from slsk's "log" button: slsk.log as a table that updates live.
    One row per track: what was wanted, what the downloaded file says it is, and who it came
    from. Tracks that weren't found are in red. The last column searches for that track by
    hand ("search" for a missing one, "replace" for one that was saved)."""

    ALL, MISSES = "everything", "not found only"
    ROWS = 600                            # how much of the end of the log is shown
    RED = "#ff6b6b"
    COLUMNS = (("time", "time", 42), ("status", "status", 76), ("want", "wanted", 130),
               ("got", "downloaded (artist - title)", 156), ("user", "from", 50), ("act", "", 46))
    BAD = ("not found", "failed")
    TRACK = ("saved", "replaced", "already there", "not found", "failed")

    def __init__(self, app, back, on_find):
        self.app, self.on_find = app, on_find
        self.seen = None                  # (file size, file time, filter) currently on screen
        self.open = False
        self.rows = {}                    # row id -> its log entry
        self.detail = tk.StringVar()
        self.parts = p = []
        m = MARGIN
        app.button(p, "back", lambda: app.show_page(back), BACK_X, 14, 44, 24)

        self.style = style = ttk.Style(app)
        try:
            style.theme_use("clam")       # the one built-in theme whose colours can all be set
        except tk.TclError:
            pass
        style.layout("Log.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])   # no border
        style.configure("Log.Treeview", background=DARK, fieldbackground=DARK, foreground=DARK,
                        borderwidth=0, rowheight=20, font=(app.ui, 9))
        style.configure("Log.Treeview.Heading", background=DARK, foreground=DARK, borderwidth=0,
                        relief="flat", font=(app.ui, 9))
        style.map("Log.Treeview", background=[("selected", "#666666")],
                  foreground=[("selected", WHITE)])
        style.map("Log.Treeview.Heading", background=[("active", DARK)])
        self.tree = tree = ttk.Treeview(app, style="Log.Treeview", show="headings",
                                        selectmode="browse", columns=[c[0] for c in self.COLUMNS])
        for key, heading, width in self.COLUMNS:
            tree.heading(key, text=heading, anchor="w")
            tree.column(key, width=width, minwidth=30, stretch=False, anchor="w")
        tree.bind("<<TreeviewSelect>>", lambda e: self.describe())
        tree.bind("<ButtonRelease-1>", self.on_click)
        tree.bind("<Motion>", self.on_motion)

        def tint(e):
            style.configure("Log.Treeview", background=mix(DARK, CARD, e),
                            fieldbackground=mix(DARK, CARD, e), foreground=mix(DARK, WHITE, e))
            style.configure("Log.Treeview.Heading", foreground=mix(DARK, LABEL, e))
            tree.tag_configure("miss", foreground=mix(DARK, self.RED, e))
            tree.tag_configure("dim", foreground=mix(DARK, LABEL, e))
        p.append(Part(app, tree, m, 54, 500, 244, tint))
        app.note(p, self.detail, m, 302, 500, 46)
        self.which = app.choice(p, "show (click to change)", [self.ALL, self.MISSES], m, 350, 200)
        app.button(p, "clear", self.on_clear, m + 428, 359, 72)
        p.append(self)                    # so show()/hide() below run with the page

    def hide(self):
        self.open = False

    def show(self, delay, gen):
        self.open, self.seen = True, None
        self.app.after(delay, lambda: self.poll(gen))
        return delay

    def on_clear(self):
        try:
            with _slsk_log_lock:
                SLSK_LOG.write_text("", encoding="utf-8")
        except OSError:
            pass

    def poll(self, gen):
        if not self.open or gen != self.app.gen:
            return
        try:
            stat = SLSK_LOG.stat()
            key = (stat.st_size, stat.st_mtime, self.which())
        except OSError:
            key = (0, 0, self.which())
        if key != self.seen:
            self.seen = key
            self.redraw(key[2] == self.MISSES)
        self.app.after(700, lambda: self.poll(gen))

    # ---- what a log entry looks like as a row
    @staticmethod
    def got(entry):
        """What the downloaded file says it is: its tags if it has them, else its file name."""
        named = " - ".join(x for x in (entry.get("artist"), entry.get("title")) if x)
        return named or entry.get("file", "")

    @classmethod
    def action(cls, entry):
        if not entry.get("folder") or not entry.get("want") or entry.get("status") not in cls.TRACK:
            return ""
        return "search" if entry["status"] in cls.BAD else "replace"

    @classmethod
    def cells(cls, entry):
        status = entry.get("status", "")
        got = entry.get("why", "") if status in cls.BAD or status.startswith("list") else cls.got(entry)
        return (entry.get("t", "")[11:16], status, entry.get("want") or "(picked by hand)",
                got, entry.get("user", ""), cls.action(entry))

    @classmethod
    def read(cls, misses_only):
        try:
            lines = SLSK_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue                  # not a log entry
            if isinstance(entry, dict) and (not misses_only or entry.get("status") in cls.BAD):
                entries.append(entry)
        return entries[-cls.ROWS:]

    def redraw(self, misses_only):
        tree = self.tree
        entries = self.read(misses_only)
        at_end = tree.yview()[1] > 0.999
        top = tree.yview()[0]
        picked = tree.selection()
        tree.delete(*tree.get_children())
        self.rows = {}
        for number, entry in enumerate(entries):
            status = entry.get("status", "")
            tag = "miss" if status in self.BAD else "dim" if status.startswith("list") else ""
            row = tree.insert("", "end", iid=f"{entry.get('t', '')}#{number}", values=self.cells(entry),
                              tags=(tag,) if tag else ())
            self.rows[row] = entry
        if picked and picked[0] in self.rows:
            tree.selection_set(picked[0])
        if entries:
            tree.yview_moveto(1.0 if at_end else top)
        self.describe()

    def describe(self):
        """Everything about the picked row, in full, under the table."""
        picked = self.tree.selection()
        entry = self.rows.get(picked[0]) if picked else None
        if not entry:
            self.detail.set("click a row for its details." if self.rows else
                            "no tracks have been missed." if self.which() == self.MISSES
                            else "nothing logged yet. it fills in as you download.")
            return
        bits = [entry.get("want", "")]
        if entry.get("file"):
            bits.append(f"got: {self.got(entry)}  [{entry['file']}, {entry.get('info', '')}]"
                        f" from {entry.get('user', '')}")
        if entry.get("why"):
            bits.append(entry["why"])
        bits += entry.get("tried", [])
        self.detail.set("\n".join(b for b in bits if b))

    # ---- the last column is a button
    def over_action(self, event):
        row = self.tree.identify_row(event.y)
        last = f"#{len(self.COLUMNS)}"
        if row and self.tree.identify_column(event.x) == last and self.action(self.rows.get(row, {})):
            return self.rows[row]
        return None

    def on_motion(self, event):
        self.tree.config(cursor="hand2" if self.over_action(event) else "")

    def on_click(self, event):
        entry = self.over_action(event)
        if entry:
            artist, dash, title = entry["want"].partition(" - ")
            query = f"{artist.split(',')[0].strip()} {title}".strip() if dash else entry["want"]
            self.on_find(query, entry["want"], entry["folder"])


class Seeker:
    """save from slsk: sign in to soulseek, search, pick a result, download it (see slsk.py)."""

    ANY = "any"
    ROWS = 200                            # most results listed

    def __init__(self, app):
        self.app = app
        self.client = slsk.Client()
        self.client.on_drop = lambda reason: app.post(lambda: self.on_drop(reason))
        self.cancel = threading.Event()
        self.found, self.lock = [], threading.Lock()   # raw results, added to by network threads
        self.shown = []                   # the results behind the rows of the list, in order
        self.search_id = 0
        self.token = 0                    # the manual search being listened to
        self.target = None                # the list track the next download is for (see find)
        self.busy = False                 # signing in or downloading
        self.parts = p = []
        m, step, y = MARGIN, 58, 54
        user, password = slsk.load_login()
        self.user, self.password = tk.StringVar(value=user), tk.StringVar(value=password)
        self.query = tk.StringVar()
        self.folder = tk.StringVar(value=str(media.MUSIC_DIR / "Soulseek"))
        self.status = tk.StringVar(value="sign in with your soulseek account, then search."
                                   if not password else "")

        app.button(p, "back", lambda: app.show_page("home"), BACK_X, 14, 44, 24)
        app.button(p, "log", lambda: app.show_page("slsklog"), BACK_X - 50, 14, 36, 24)
        self.log_parts = LogView(app, "slsk", self.find).parts
        user_entry = app.field(p, "soulseek username", self.user, m, y, 200)
        pw_entry = app.field(p, "password", self.password, m + 218, y, 196)
        pw_entry.config(show="•")
        self.login_enable = app.button(p, "sign in", self.on_login, m + 432, y + 19, 68)
        y += step
        query_entry = app.field(p, "search (artist and title)", self.query, m, y, 250)
        self.prefer = app.choice(p, "prefer (click)", [self.ANY] + list(slsk.AUDIO), m + 268, y, 84)
        self.search_enable = app.button(p, "search", self.on_search, m + 370, y + 19, 58)
        self.list_enable = app.button(p, "csv list", self.on_list, m + 442, y + 19, 58)
        y += step
        mono = mono_font()
        self.rows = tk.Listbox(app, activestyle="none", bd=0, relief="flat", highlightthickness=0,
                               bg=DARK, fg=DARK, selectbackground="#666666", selectforeground=WHITE,
                               font=(mono, 9), exportselection=False)
        p.append(Part(app, self.rows, m, y, 500, 118,
                      lambda e: self.rows.config(bg=mix(DARK, CARD, e), fg=mix(DARK, WHITE, e))))
        y += 126
        app.field(p, "save to", self.folder, m, y, 414)
        app.button(p, "browse", self.on_browse, m + 432, y + 19, 68)
        y = 356
        app.note(p, self.status, m, y - 6, 300, 48)        # room for three lines
        self.download_enable = app.button(p, "download", self.on_download, m + 318, y + 3, 92)
        self.stop_enable = app.button(p, "stop", self.cancel.set, m + 428, y + 3, 72)
        self.stop_enable(False)
        for entry in (user_entry, pw_entry):
            entry.bind("<Return>", lambda e: self.on_login())
        query_entry.bind("<Return>", lambda e: self.on_search())
        self.rows.bind("<Double-Button-1>", lambda e: self.on_download())

    def shutdown(self):
        self.cancel.set()
        self.client.close()

    def on_browse(self):
        chosen = filedialog.askdirectory(initialdir=self.folder.get(), parent=self.app)
        if chosen:
            self.folder.set(chosen)

    def on_drop(self, reason):
        self.search_id += 1               # stops the list refreshing
        if not self.busy:
            self.status.set(reason)

    # ---- sign in
    def on_login(self, then=None):
        user, password = self.user.get().strip(), self.password.get()
        if self.busy:
            return
        if not user or not password:
            self.status.set("enter your soulseek username and password first.")
            return
        self.busy = True
        self.login_enable(False)
        self.status.set("signing in…")

        def done(_result):
            self.busy = False
            self.login_enable(True)
            slsk.save_login(user, password)
            self.status.set(f"signed in as {user}.")
            if then:
                then()

        def fail(exc):
            self.busy = False
            self.login_enable(True)
            self.status.set(str(exc))
        self.app.run_bg(lambda: self.client.login(user, password), done, fail)

    def signed_in(self):
        return self.client.connected and self.client.user == self.user.get().strip()

    # ---- search
    def find(self, query, label, folder):
        """From the log page: put a list's track in the search box and look for it. The next
        download then goes into that list's folder under the track's name, replacing the
        copy that is there (if any)."""
        self.query.set(query)
        self.target = {"query": query, "label": label, "folder": folder} if folder else None
        self.app.show_page("slsk")
        if self.busy:
            self.status.set("that's in the search box. search once the current job is done.")
        else:
            self.on_search()

    def on_search(self):
        query = slsk.clean_query(self.query.get())
        if not query or self.busy:
            return
        if not self.signed_in():
            self.on_login(then=self.on_search)
            return
        if self.target and self.query.get() != self.target["query"]:
            self.target = None            # a different search: back to plain downloads
        self.search_id += 1
        search_id = self.search_id
        with self.lock:
            self.found = []
        self.shown = []
        self.rows.delete(0, "end")

        def on_results(files):            # called from network threads
            if search_id == self.search_id:
                with self.lock:
                    self.found.extend(files)
        try:
            self.client.stop_search(self.token)
            self.token = self.client.search(query, on_results)
        except slsk.SlskError as exc:
            self.status.set(str(exc))
            return
        self.status.set("searching…")
        self.refresh(search_id, time.monotonic(), 0)

    def refresh(self, search_id, began, listed):
        """Results trickle in for a while: re-rank and redraw the list twice a second."""
        if search_id != self.search_id:
            return
        with self.lock:
            found = list(self.found)
        over = time.monotonic() - began > 12
        if len(found) != listed:
            prefer = self.prefer()
            picked = self.picked()
            self.shown = slsk.rank(found, "" if prefer == self.ANY else prefer)[:self.ROWS]
            self.rows.delete(0, "end")
            for item in self.shown:
                self.rows.insert("end", self.row(item))
            if picked in self.shown:
                self.rows.selection_set(self.shown.index(picked))
        if not self.busy:
            if self.shown:
                goal = (f"download one to use it for '{self.target['label']}'." if self.target
                        else "pick one and download.")
                self.status.set(f"{len(self.shown)} results with a free slot, fastest first. "
                                + goal + ("" if over else " still searching…"))
            elif over:
                self.status.set("nothing found with a free slot. try fewer or different words.")
        if over:
            self.client.stop_search(self.token)
        else:
            self.app.after(500, lambda: self.refresh(search_id, began, len(found)))

    @staticmethod
    def row(item):
        name = item["name"] if len(item["name"]) <= 42 else item["name"][:41] + "…"
        rate = f"{item['bitrate']}k" if item["bitrate"] else ""
        return f" {name:<42} {item['size'] / 1048576:5.1f}mb {rate:>5}  {item['user'][:12]}"

    def picked(self):
        chosen = self.rows.curselection()
        return self.shown[chosen[0]] if chosen and chosen[0] < len(self.shown) else None

    # ---- a whole list from a csv
    def on_list(self):
        if self.busy:
            return
        if not self.signed_in():
            self.on_login(then=self.on_list)
            return
        chosen = filedialog.askopenfilename(parent=self.app, title="a csv with Song and Artist columns",
                                            filetypes=[("csv", "*.csv"), ("all files", "*.*")])
        if not chosen:
            return
        try:
            tracks = slsk.read_tracks(chosen)
        except (slsk.SlskError, OSError) as exc:
            self.status.set(str(exc))
            return
        folder = Path(self.folder.get().strip()) / media.safe_name(Path(chosen).stem)
        prefer = "" if self.prefer() == self.ANY else self.prefer()
        self.search_id += 1               # a manual search still listing results stops
        self.client.stop_search(self.token)
        self.set_busy(True)
        slsk_log({"status": "list started", "want": Path(chosen).name,
                  "why": f"{len(tracks)} tracks, saving to {folder}"})
        self.status.set(f"{len(tracks)} tracks in that list\u2026")
        last = [0.0, ""]

        def log(text):                    # called from the worker thread
            now = time.monotonic()
            if text == last[1] or now - last[0] < 0.3:
                return
            last[:] = [now, text]
            self.app.post(lambda: self.busy and self.status.set(text))

        def work():
            try:
                have, missing = slsk.batch(self.client, tracks, folder, prefer, log,
                                           self.cancel.is_set, record=slsk_log)
            except slsk.Cancelled:
                slsk_log({"status": "list stopped", "want": Path(chosen).name,
                          "why": "stopped before the end"})
                raise media.Cancelled() from None
            except Exception as exc:
                slsk_log({"status": "list stopped", "want": Path(chosen).name,
                          "why": f"ended early: {exc}"})
                raise
            if missing:
                (folder / "not found.txt").write_text("\n".join(missing) + "\n", encoding="utf-8")
            slsk_log({"status": "list finished", "want": Path(chosen).name,
                      "why": f"{have} of {len(tracks)} saved, {len(missing)} not found"})
            return have, missing

        def done(result):
            have, missing = result
            extra = f" {len(missing)} not found: click log to see which and why." if missing else ""
            self.set_busy(False)
            self.status.set(f"{have} of {len(tracks)} saved in {folder}.{extra}")

        def fail(exc):
            self.set_busy(False)
            self.status.set("stopped. run the same csv again to carry on where it left off."
                            if isinstance(exc, media.Cancelled) else str(exc))
        self.app.run_bg(work, done, fail)

    def set_busy(self, busy):
        self.busy = busy
        if busy:
            self.cancel.clear()
        for enable in (self.download_enable, self.login_enable, self.search_enable, self.list_enable):
            enable(not busy)
        self.stop_enable(busy)

    # ---- download
    def on_download(self):
        item = self.picked()
        if self.busy:
            return
        if not item:
            self.status.set("pick a result in the list first.")
            return
        target = self.target if self.target and self.query.get() == self.target["query"] else None
        folder = target["folder"] if target else self.folder.get().strip()
        self.set_busy(True)
        self.status.set(f"asking {item['user']} for the file…")
        last = [0.0]

        def progress(got, total, place):  # called from the download thread
            now = time.monotonic()
            if now - last[0] < 0.2:
                return
            last[0] = now
            if got and total:
                text = f"downloading… {got / total:.0%}"
            elif place:
                text = f"waiting for {item['user']}: number {place} in their queue…"
            else:
                text = f"waiting for {item['user']} to start sending…"
            self.app.post(lambda: self.busy and self.status.set(text))

        def work():
            try:
                path = self.client.download(item, folder, progress, self.cancel.is_set)
            except slsk.Cancelled:
                raise media.Cancelled() from None
            except slsk.SlskError as exc:
                slsk_log({"status": "failed", "want": target["label"] if target else "",
                          "folder": target["folder"] if target else "", "item": item,
                          "why": str(exc)})
                raise
            if target:                    # takes the place of the list's copy of that track
                path = slsk.place_track(path, folder, slsk.safe_name(target["label"]))
                slsk_log({"status": "replaced", "want": target["label"], "folder": folder,
                          "item": item, "path": str(path)})
            else:
                slsk_log({"status": "saved", "item": item, "path": str(path)})
            return path

        def finish(message):
            self.set_busy(False)
            self.status.set(message)

        def done(path):
            if target and self.target is target:
                self.target = None
            finish(f"saved {path.name} to {path.parent}")
        self.app.run_bg(work, done,
                        lambda exc: finish("stopped." if isinstance(exc, media.Cancelled)
                                           else str(exc)))


def main():
    for stream in ("stdout", "stderr"):   # windowed apps have no console; give libraries somewhere to write
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w"))
    try:  # Windows timers tick every ~16 ms by default; ask for 1 ms so frames are even
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:
        pass
    try:
        App().mainloop()
    except Exception:
        log_error(traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
