"""System-tray icon for the Nova window (optional: needs `pystray` + `Pillow`; the app works without it).
Menu: Show/Hide, today's date in both calendars (info line), Quit. Closing the window minimises to the tray unless
`tray.close_to_tray` is false. `win` is anything with show()/hide()/destroy() (a pywebview window)."""
from datetime import date

import calendar_tools as cal

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:          # not installed / no display backend
    pystray = Image = ImageDraw = None


def available():
    return pystray is not None


def make_image(size=64):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 4, fill=(109, 93, 246, 255))
    d.ellipse((size * 0.22, size * 0.22, size * 0.78, size * 0.78), fill=(60, 199, 213, 255))
    d.ellipse((size * 0.36, size * 0.36, size * 0.64, size * 0.64), fill=(244, 114, 182, 255))
    return img


def today_label(today=None):
    today = today or date.today(); d = cal.describe(today)
    return f"{d['weekday'][:3]} {today.isoformat()} \u00b7 {d['persian']}"


class WebTray:
    def __init__(self, win, close_to_tray=lambda: True, title="Nova"):
        self.win, self.close_to_tray, self.title = win, close_to_tray, title
        self.icon, self.hidden, self.quitting = None, False, False

    def start(self):
        if not available(): return False
        m = pystray
        menu = m.Menu(m.MenuItem("Show / hide", lambda *_: self.toggle(), default=True), m.MenuItem(lambda item: today_label(), None, enabled=False),
                      m.Menu.SEPARATOR, m.MenuItem("Quit", lambda *_: self.quit()))
        self.icon = m.Icon("nova", make_image(), self.title, menu); self.icon.run_detached(); return True

    def toggle(self):
        (self.win.show if self.hidden else self.win.hide)(); self.hidden = not self.hidden

    def on_closing(self):
        """pywebview 'closing' handler: return False to cancel the close (we hide to the tray instead)."""
        if self.quitting or not self.close_to_tray(): return True
        self.win.hide(); self.hidden = True; return False

    def quit(self):
        self.quitting = True; self.stop(); self.win.destroy()

    def stop(self):
        if self.icon is not None:
            try: self.icon.stop()
            except Exception: pass
            self.icon = None
