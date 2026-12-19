#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MobileXFCE - interfaz estilo celular para XFCE (MX Linux) en tablets x86 touch.

  * Pantalla de inicio: reloj, favoritos y dock
  * Deslizar arriba    -> cajon de aplicaciones (con buscador)
  * Deslizar abajo     -> ajustes rapidos (Wi-Fi, Bluetooth, brillo, volumen, rotar...)
  * Pantalla "Ajustes" parecida a Android
  * Barra de navegacion: Atras / Inicio / Recientes / Teclado
  * Las apps se abren maximizadas (modo "app movil")

Uso:  mobilexfce            (modo real, pantalla completa)
      mobilexfce --ventana  (prueba en una ventana de 450x800)
"""
import fcntl
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from string import Template

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GdkX11", "3.0")
    from gi.repository import GdkX11  # noqa: E402
except Exception:
    GdkX11 = None

APP_TITLE = "MobileXFCE-Launcher"
NAV_TITLE = "MobileXFCE-Nav"
REC_TITLE = "MobileXFCE-Recents"
OURS = {APP_TITLE, NAV_TITLE, REC_TITLE}

CONF_DIR = os.path.expanduser("~/.config/mobilexfce")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
DEFAULTS = {
    "theme": "dark",          # dark | light
    "scale": 0,               # 0 = automatico
    "auto_maximize": True,
    "favorites": [],
    "dock": [],
}
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


# ----------------------------------------------------------------- utilidades
def load_conf():
    conf = dict(DEFAULTS)
    try:
        with open(CONF_FILE) as f:
            conf.update(json.load(f))
    except Exception:
        pass
    return conf


def save_conf(conf):
    try:
        os.makedirs(CONF_DIR, exist_ok=True)
        with open(CONF_FILE, "w") as f:
            json.dump(conf, f, indent=1)
    except Exception as e:
        print("No se pudo guardar la config:", e)


def run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""


def spawn(cmd):
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except Exception:
        return False


def have(cmd):
    return shutil.which(cmd) is not None


def open_first(*cmds):
    """Abre la primera herramienta que exista (admite argumentos)."""
    for c in cmds:
        parts = c.split()
        if have(parts[0]):
            spawn(parts)
            return True
    print("Ninguna de estas herramientas esta instalada:", cmds)
    return False


def get_app(desktop_id):
    """Devuelve la app o None (Gio lanza TypeError si no existe)."""
    try:
        return Gio.DesktopAppInfo.new(desktop_id)
    except Exception:
        return None


def screen_size():
    d = Gdk.Display.get_default()
    m = d.get_primary_monitor() or d.get_monitor(0)
    g = m.get_geometry()
    return g.width, g.height


# ----------------------------------------------------------- estado del sistema
def wifi_info():
    on = run(["nmcli", "radio", "wifi"]).strip() == "enabled"
    ssid = ""
    if on:
        for line in run(["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"]).splitlines():
            if line.startswith("yes:"):
                ssid = line[4:].replace("\\:", ":")
                break
    return on, ssid


def bt_on():
    out = run(["rfkill", "list", "bluetooth"])
    if out:
        return "Soft blocked: no" in out and "Hard blocked: no" in out
    return "Powered: yes" in run(["bluetoothctl", "show"])


def battery_info():
    for p in glob.glob("/sys/class/power_supply/BAT*"):
        try:
            with open(p + "/capacity") as f:
                cap = int(f.read())
            with open(p + "/status") as f:
                st = f.read().strip()
            return cap, st
        except Exception:
            pass
    return None, ""


def storage_info():
    u = shutil.disk_usage("/")
    return u.free / 1e9, u.used / u.total * 100


def primary_output():
    first = None
    for line in run(["xrandr", "--query"]).splitlines():
        if " connected" in line:
            name = line.split()[0]
            if " primary" in line:
                return name
            first = first or name
    return first


def get_brightness():
    if have("brightnessctl"):
        try:
            return int(run(["brightnessctl", "-m"]).split(",")[3].strip("%"))
        except Exception:
            pass
    return 100


def set_brightness(pct):
    pct = max(5, min(100, int(pct)))
    if have("brightnessctl"):
        r = subprocess.run(["brightnessctl", "set", "%d%%" % pct],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return
    out = primary_output()  # respaldo: brillo por software
    if out:
        subprocess.run(["xrandr", "--output", out, "--brightness", "%.2f" % (pct / 100)])


def get_volume():
    m = re.search(r"(\d+)%", run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"]))
    if not m:
        m = re.search(r"\[(\d+)%\]", run(["amixer", "get", "Master"]))
    return int(m.group(1)) if m else 50


def set_volume(pct):
    pct = max(0, min(100, int(pct)))
    if have("pactl"):
        r = subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "%d%%" % pct],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return
    subprocess.run(["amixer", "set", "Master", "%d%%" % pct],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


ROT = ["normal", "right", "inverted", "left"]
MATRIX = {
    "normal":   "1 0 0 0 1 0 0 0 1",
    "left":     "0 -1 1 1 0 0 0 0 1",
    "inverted": "-1 0 1 0 -1 1 0 0 1",
    "right":    "0 1 0 -1 0 1 0 0 1",
}


def current_rotation():
    out = primary_output()
    for line in run(["xrandr", "--query"]).splitlines():
        if out and line.startswith(out + " connected"):
            for t in line.split("(")[0].split():
                if t in ROT:
                    return t
    return "normal"


def rotate_next():
    out = primary_output()
    if not out:
        return
    nxt = ROT[(ROT.index(current_rotation()) + 1) % 4]
    subprocess.run(["xrandr", "--output", out, "--rotate", nxt])
    # Rotar tambien la matriz del touch para que el dedo coincida
    if have("xinput"):
        for name in run(["xinput", "list", "--name-only"]).splitlines():
            low = name.lower()
            if any(k in low for k in ("touch", "goodix", "ilitek", "silead", "egalax",
                                      "elan", "hid multitouch", "ft5")) and "pad" not in low:
                subprocess.run(["xinput", "set-prop", name,
                                "Coordinate Transformation Matrix"] + MATRIX[nxt].split(),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------- ventanas
def list_windows():
    res = []
    for line in run(["wmctrl", "-l"]).splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            res.append((parts[0], parts[1], parts[3]))
    return res


def user_windows():
    return [w for w in list_windows() if w[1] != "-1" and w[2] not in OURS]


def is_normal_window(wid):
    out = run(["xprop", "-id", wid, "_NET_WM_WINDOW_TYPE"])
    return "not found" in out or "_NET_WM_WINDOW_TYPE_NORMAL" in out


def watcher(app):
    """Maximiza las ventanas nuevas para que se vean como apps moviles."""
    seen = set(w[0] for w in list_windows())
    while True:
        time.sleep(1.2)
        try:
            cur = list_windows()
            if app.conf.get("auto_maximize", True):
                for wid, desk, title in cur:
                    if wid in seen or title in OURS or desk == "-1":
                        continue
                    if is_normal_window(wid):
                        spawn(["wmctrl", "-i", "-r", wid, "-b",
                               "add,maximized_vert,maximized_horz"])
            seen = set(w[0] for w in cur)
        except Exception:
            pass


def toggle_keyboard():
    if not have("onboard"):
        print("Instala onboard: sudo apt install onboard")
        return
    if not run(["pgrep", "-x", "onboard"]):
        spawn(["onboard"])
        return
    spawn(["dbus-send", "--type=method_call", "--dest=org.onboard.Onboard",
           "/org/onboard/Onboard/Keyboard", "org.onboard.Onboard.Keyboard.ToggleVisible"])


# ------------------------------------------------------------------------ tema
THEMES = {
    "dark": dict(bg="#000000", fg="#ffffff", sub="#b6b6c2", panel="#1c1b22",
                 card="rgba(255,255,255,0.10)", on="#a8c7fa", on_fg="#0b1b3a",
                 circle="#f2f2f7", search="#e6e6ef", search_fg="#1a1a1f"),
    "light": dict(bg="#e7e7ef", fg="#16161a", sub="#55555f", panel="#f6f5fa",
                  card="rgba(0,0,0,0.07)", on="#3a5ba9", on_fg="#ffffff",
                  circle="#ffffff", search="#ffffff", search_fg="#1a1a1f"),
    # Estilo papel electronico: blanco puro, negro puro, contornos gruesos
    "eink": dict(bg="#ffffff", fg="#000000", sub="#3a3a3a", panel="#ffffff",
                 card="#ffffff", on="#000000", on_fg="#ffffff",
                 circle="#ffffff", search="#ffffff", search_fg="#000000"),
}
THEME_ORDER = ["dark", "light", "eink"]
THEME_NAMES = {"dark": "Oscuro", "light": "Claro", "eink": "E-ink"}

# Capas extra que solo se aplican con el tema e-ink
EINK_CSS = Template("""
.mx-root label { font-weight: 600; }
.clock, .qs-clock, .pagetitle { font-weight: 800; }
.statusbar { border-bottom: ${b}px solid #000000; }
.circle { background-color: #ffffff; border: ${b3}px solid #000000;
          border-radius: ${p14}px; padding: ${p10}px; }
.dock { background-color: #ffffff; background-image: url("$dither"); background-repeat: repeat;
        border: ${b3}px solid #000000; border-radius: ${p22}px; }
.handle { opacity: 1; border-radius: 0; min-height: ${b3}px; }
button.flat-btn:hover { background: none; background-image: none; }
button.flat-btn:active { background-color: #000000; }
button.flat-btn:active label, button.flat-btn:active image { color: #ffffff; }
entry.search-pill { background-color: #ffffff; border: ${b3}px solid #000000;
                    border-radius: ${p8}px; }
.row { border-bottom: ${b}px solid #000000; border-radius: 0; }
button.tile { background-color: #ffffff; border: ${b3}px solid #000000; border-radius: ${p14}px;
              padding: ${p4}px; }
button.tile.on { background-color: #000000; }
.qs { border-radius: 0; border-bottom: ${b3}px solid #000000; padding: ${p14}px; }
scale trough { background-color: #ffffff; border: ${b}px solid #000000; border-radius: 0; }
scale trough highlight { background-color: #000000; border-radius: 0; }
scale slider { background-color: #ffffff; border: ${b3}px solid #000000; border-radius: 0;
               min-width: ${p26}px; min-height: ${p26}px; }
.navbar { border-top: ${b3}px solid #000000; }
button.navbtn:active { background-color: #000000; }
button.navbtn:active label { color: #ffffff; }
.mx-pop { border: ${b3}px solid #000000; border-radius: ${p8}px; }
""")


def ensure_dither():
    """Crea un patron punteado 25 % (estilo Mac clasico) para fondos."""
    path = os.path.join(CONF_DIR, "dither.png")
    if not os.path.exists(path):
        try:
            os.makedirs(CONF_DIR, exist_ok=True)
            clear = bytes([255, 255, 255, 0])
            data = bytes([0, 0, 0, 255]) + clear + clear + clear
            pb = GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, True, 8, 2, 2, 8)
            pb.savev(path, "png", [], [])
        except Exception as e:
            print("No se pudo crear el patron:", e)
    return path

CSS = Template("""
.mx-root { background-color: $bg; color: $fg; }
.mx-root label { color: $fg; }
.mx-root image { color: $fg; }
.mx-root label.sub, .mx-root label.date, .mx-root label.row-sub { color: $sub; }
.statusbar label { font-size: ${f16}px; }
.clock { font-size: ${f84}px; font-weight: 300; }
.date { font-size: ${f20}px; }
.applabel { font-size: ${f14}px; }
.circle { background-color: $circle; border-radius: 999px; padding: ${p12}px; }
.dock { background-color: $card; border-radius: ${p40}px; padding: ${p10}px ${p14}px; }
.handle { background-color: $fg; border-radius: 999px; min-height: 5px; min-width: ${p120}px; opacity: 0.55; }

button.flat-btn { background: none; background-image: none; border: none; box-shadow: none;
                  padding: ${p6}px ${p4}px; border-radius: ${p18}px; }
button.flat-btn:active { background-color: $card; }
button.flat-btn:hover { background-color: $card; }

entry.search-pill { background-color: $search; background-image: none; color: $search_fg;
                    border-radius: 999px; padding: ${p14}px ${p22}px; font-size: ${f20}px;
                    border: none; box-shadow: none; min-height: ${p28}px; }

.pagetitle { font-size: ${f40}px; font-weight: 500; }
.row { padding: ${p14}px ${p16}px; }
.row-title { font-size: ${f20}px; }
.row-sub { font-size: ${f14}px; }

.qs { background-color: $panel; border-radius: 0 0 ${p28}px ${p28}px; padding: ${p20}px; }
.qs-clock { font-size: ${f40}px; font-weight: 300; }
button.tile { background-color: $card; background-image: none; border: none; box-shadow: none;
              border-radius: ${p24}px; padding: ${p8}px; }
button.tile.on { background-color: $on; }
button.tile.on label, button.tile.on image { color: $on_fg; }
.tile-title { font-size: ${f16}px; font-weight: 500; }
.tile-sub { font-size: ${f12}px; }
scale trough { min-height: ${p14}px; border-radius: 999px; background-color: $card; }
scale trough highlight { background-color: $on; border-radius: 999px; }
scale slider { min-width: ${p34}px; min-height: ${p34}px; border-radius: 50%; border: none;
               background-color: $fg; box-shadow: none; background-image: none; }

.navbar { background-color: $bg; }
button.navbtn { background: none; background-image: none; border: none; box-shadow: none;
                border-radius: 0; color: $fg; }
button.navbtn label { font-size: ${f30}px; color: $fg; }
button.navbtn:active { background-color: $card; }

.mx-pop { background-color: $panel; color: $fg; border-radius: ${p18}px; }
.mx-pop label { color: $fg; font-size: ${f18}px; }
.mx-pop button { padding: ${p10}px ${p18}px; }
""")


def make_css(theme, s):
    d = dict(THEMES.get(theme, THEMES["dark"]))
    for n in (4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 34, 40, 120):
        d["p%d" % n] = int(n * s)
    for n in (12, 14, 16, 18, 20, 30, 40, 84):
        d["f%d" % n] = int(n * s)
    css = CSS.substitute(d)
    if theme == "eink":
        d["b"] = max(2, int(2 * s))
        d["b3"] = max(3, int(3 * s))
        d["dither"] = ensure_dither()
        css += EINK_CSS.substitute(d)
    return css


# ------------------------------------------------------------------- launcher
class Launcher(Gtk.Window):
    def __init__(self, conf, windowed=False):
        super().__init__(title=APP_TITLE)
        self.conf = conf
        self.windowed = windowed
        self.nav = None
        self.qs_open = False
        self._start = (0, 0)
        self.W, self.H = (450, 800) if windowed else screen_size()
        auto = max(1.0, min(2.5, min(self.W, self.H) / 600.0))
        self.s = float(conf.get("scale") or auto)
        self.nav_h = 0 if windowed else int(64 * self.s)
        self.status_h = int(48 * self.s)

        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.apply_theme()
        self.init_defaults()

        self.get_style_context().add_class("mx-root")
        if not windowed:
            self.set_decorated(False)
            self.set_skip_taskbar_hint(True)
            self.set_skip_pager_hint(True)
            self.set_keep_below(True)
            self.stick()
            self.set_resizable(False)
        self.set_default_size(self.W, self.H - self.nav_h)
        self.set_size_request(self.W, self.H - self.nav_h)
        self.move(0, 0)

        overlay = Gtk.Overlay()
        self.add(overlay)
        self.main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        overlay.add(self.main)

        self.main.pack_start(self.build_status(), False, False, 0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(160)
        self.stack.add_named(self.build_home(), "home")
        self.stack.add_named(self.build_drawer(), "drawer")
        self.stack.add_named(self.build_settings(), "settings")
        self.main.pack_start(self.stack, True, True, 0)

        self.qs_rev = Gtk.Revealer()
        self.qs_rev.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.qs_rev.set_valign(Gtk.Align.START)
        self.qs_rev.set_halign(Gtk.Align.FILL)
        self.qs_rev.add(self.build_qs())
        overlay.add_overlay(self.qs_rev)
        overlay.set_overlay_pass_through(self.qs_rev, True)

        # Gestos (swipe)
        self.drag = Gtk.GestureDrag.new(self)
        self.drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.drag.connect("drag-begin", self.on_drag_begin)
        self.drag.connect("drag-end", self.on_drag_end)

        Gio.AppInfoMonitor.get().connect("changed", lambda *_: self.populate_drawer())
        scr = Gdk.Screen.get_default()
        scr.connect("size-changed", lambda *_: GLib.idle_add(self.relayout))
        scr.connect("monitors-changed", lambda *_: GLib.idle_add(self.relayout))

        self.tick()
        GLib.timeout_add_seconds(10, self.tick)
        self.refresh_async(init=True)
        GLib.timeout_add_seconds(20, lambda: (self.refresh_async(), True)[1])

    # --- configuracion inicial
    def init_defaults(self):
        c = self.conf
        if not c["favorites"]:
            c["favorites"] = [i for i in (
                "thunar.desktop", "org.xfce.mousepad.desktop", "xfce4-terminal.desktop",
                "org.xfce.ristretto.desktop", "mx-tools.desktop", "org.xfce.Catfish.desktop")
                if get_app(i)]
        if not c["dock"]:
            dock = []
            b = Gio.AppInfo.get_default_for_uri_scheme("http")
            if b and b.get_id():
                dock.append(b.get_id())
            if get_app("thunar.desktop"):
                dock.append("thunar.desktop")
            dock += ["@settings", "@apps"]
            c["dock"] = dock
        save_conf(c)

    def apply_theme(self):
        try:
            self.provider.load_from_data(make_css(self.conf["theme"], self.s).encode())
        except GLib.Error as e:
            print("CSS:", e)
        eink = self.conf["theme"] == "eink"
        if hasattr(self, "stack"):
            self.stack.set_transition_type(Gtk.StackTransitionType.NONE if eink
                                           else Gtk.StackTransitionType.CROSSFADE)
        if hasattr(self, "qs_rev"):
            self.qs_rev.set_transition_duration(0 if eink else 250)

    def make_icon_image(self, icon, size):
        """Imagen del icono; en tema e-ink se pasa a escala de grises."""
        px = int(size * self.s)
        if self.conf["theme"] == "eink":
            try:
                info = Gtk.IconTheme.get_default().lookup_by_gicon(
                    icon, px, Gtk.IconLookupFlags.FORCE_SIZE)
                if info:
                    pb = info.load_icon()
                    gray = pb.copy()
                    pb.saturate_and_pixelate(gray, 0.0, False)
                    return Gtk.Image.new_from_pixbuf(gray)
            except Exception:
                pass
        img = Gtk.Image.new_from_gicon(icon, Gtk.IconSize.DIALOG)
        img.set_pixel_size(px)
        return img

    # --- piezas de UI
    def label(self, text="", cls=None, align=None):
        lb = Gtk.Label(label=text)
        if cls:
            lb.get_style_context().add_class(cls)
        if align is not None:
            lb.set_halign(align)
        return lb

    def build_status(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        box.get_style_context().add_class("statusbar")
        box.set_size_request(-1, self.status_h)
        self.st_time = self.label("", None, Gtk.Align.START)
        self.st_right = self.label("", None, Gtk.Align.END)
        m = int(20 * self.s)
        self.st_time.set_margin_start(m)
        self.st_right.set_margin_end(m)
        box.pack_start(self.st_time, False, False, 0)
        box.pack_end(self.st_right, False, False, 0)
        return box

    def glyph_button(self, icon, text, cb, size=60):
        btn = Gtk.Button()
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.get_style_context().add_class("flat-btn")
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(6 * self.s))
        circle = Gtk.Box()
        circle.set_halign(Gtk.Align.CENTER)
        circle.get_style_context().add_class("circle")
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG)
        img.set_pixel_size(int(size * self.s))
        circle.add(img)
        vb.pack_start(circle, False, False, 0)
        if text:
            vb.pack_start(self.label(text, "applabel"), False, False, 0)
        btn.add(vb)
        btn.connect("clicked", lambda *_: cb())
        return btn

    def make_app_button(self, app, size=60, text=True):
        btn = Gtk.Button()
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.get_style_context().add_class("flat-btn")
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(6 * self.s))
        circle = Gtk.Box()
        circle.set_halign(Gtk.Align.CENTER)
        circle.get_style_context().add_class("circle")
        icon = app.get_icon() or Gio.ThemedIcon.new("application-x-executable")
        img = self.make_icon_image(icon, size)
        circle.add(img)
        vb.pack_start(circle, False, False, 0)
        if text:
            lb = self.label(app.get_name(), "applabel")
            lb.set_ellipsize(Pango.EllipsizeMode.END)
            lb.set_max_width_chars(11)
            vb.pack_start(lb, False, False, 0)
        btn.add(vb)
        btn._app = app
        btn._suppress = False
        btn.connect("clicked", self.on_app_clicked, app)
        lp = Gtk.GestureLongPress.new(btn)
        lp.connect("pressed", self.on_long_press, btn, app)
        btn._lp = lp
        return btn

    def on_app_clicked(self, btn, app):
        if btn._suppress:
            btn._suppress = False
            return
        self.launch(app)

    def on_long_press(self, gesture, x, y, btn, app):
        btn._suppress = True
        self.show_app_menu(btn, app)

    def show_app_menu(self, btn, app):
        aid = app.get_id()
        pop = Gtk.Popover.new(btn)
        pop.get_style_context().add_class("mx-pop")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(8)

        def add(text, cb):
            b = Gtk.Button(label=text)
            b.get_style_context().add_class("flat-btn")
            b.connect("clicked", lambda *_: (pop.popdown(), cb()))
            box.pack_start(b, False, False, 0)

        add("Abrir", lambda: self.launch(app))
        add("Quitar de inicio" if aid in self.conf["favorites"] else "Añadir a inicio",
            lambda: self.toggle_in("favorites", aid))
        add("Quitar del dock" if aid in self.conf["dock"] else "Añadir al dock",
            lambda: self.toggle_in("dock", aid))
        pop.add(box)
        box.show_all()
        pop.popup()

    def toggle_in(self, key, aid):
        lst = self.conf[key]
        if aid in lst:
            lst.remove(aid)
        else:
            lst.append(aid)
            if key == "dock" and len(lst) > 5:
                lst.pop(0)
        save_conf(self.conf)
        self.populate_home()

    def launch(self, app):
        try:
            ctx = Gdk.Display.get_default().get_app_launch_context()
            app.launch([], ctx)
        except Exception as e:
            print("No se pudo abrir", app.get_name(), e)

    # --- inicio
    def build_home(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        m = int(28 * self.s)
        self.clock = self.label("", "clock", Gtk.Align.START)
        self.clock.set_margin_start(m)
        self.clock.set_margin_top(int(30 * self.s))
        self.date = self.label("", "date", Gtk.Align.START)
        self.date.set_margin_start(m + 4)
        box.pack_start(self.clock, False, False, 0)
        box.pack_start(self.date, False, False, 0)
        box.pack_start(Gtk.Box(), True, True, 0)

        self.fav_flow = Gtk.FlowBox()
        self.fav_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.fav_flow.set_homogeneous(True)
        self.fav_flow.set_min_children_per_line(4)
        self.fav_flow.set_max_children_per_line(4)
        self.fav_flow.set_margin_start(int(14 * self.s))
        self.fav_flow.set_margin_end(int(14 * self.s))
        box.pack_start(self.fav_flow, False, False, 0)

        self.dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=int(14 * self.s))
        self.dock.get_style_context().add_class("dock")
        self.dock.set_halign(Gtk.Align.CENTER)
        self.dock.set_margin_top(int(18 * self.s))
        box.pack_start(self.dock, False, False, 0)

        handle = Gtk.Box()
        handle.get_style_context().add_class("handle")
        handle.set_halign(Gtk.Align.CENTER)
        handle.set_margin_top(int(14 * self.s))
        handle.set_margin_bottom(int(12 * self.s))
        box.pack_start(handle, False, False, 0)
        self.populate_home()
        return box

    def populate_home(self):
        for c in self.fav_flow.get_children():
            self.fav_flow.remove(c)
        for c in self.dock.get_children():
            self.dock.remove(c)
        for aid in self.conf["favorites"]:
            a = get_app(aid)
            if a:
                self.fav_flow.add(self.make_app_button(a, 56))
        for aid in self.conf["dock"]:
            if aid == "@settings":
                self.dock.pack_start(self.glyph_button(
                    "preferences-system-symbolic", "", lambda: self.show_page("settings"), 52),
                    False, False, 0)
            elif aid == "@apps":
                self.dock.pack_start(self.glyph_button(
                    "view-app-grid-symbolic", "", lambda: self.show_page("drawer"), 52),
                    False, False, 0)
            else:
                a = get_app(aid)
                if a:
                    self.dock.pack_start(self.make_app_button(a, 52, text=False), False, False, 0)
        self.fav_flow.show_all()
        self.dock.show_all()

    # --- cajon de apps
    def build_drawer(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.search = Gtk.Entry()
        self.search.set_placeholder_text("Buscar aplicaciones")
        self.search.get_style_context().add_class("search-pill")
        self.search.set_margin_start(int(18 * self.s))
        self.search.set_margin_end(int(18 * self.s))
        self.search.set_margin_top(int(8 * self.s))
        self.search.set_margin_bottom(int(10 * self.s))
        self.search.connect("changed", lambda *_: self.drawer_flow.invalidate_filter())
        self.search.connect("activate", self.on_search_activate)
        box.pack_start(self.search, False, False, 0)

        self.drawer_scroll = Gtk.ScrolledWindow()
        self.drawer_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.drawer_scroll.set_kinetic_scrolling(True)
        self.drawer_flow = Gtk.FlowBox()
        self.drawer_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.drawer_flow.set_homogeneous(True)
        self.drawer_flow.set_min_children_per_line(3)
        self.drawer_flow.set_max_children_per_line(4)
        self.drawer_flow.set_valign(Gtk.Align.START)
        self.drawer_flow.set_margin_start(int(10 * self.s))
        self.drawer_flow.set_margin_end(int(10 * self.s))
        self.drawer_flow.set_filter_func(self.drawer_filter)
        self.drawer_scroll.add(self.drawer_flow)
        box.pack_start(self.drawer_scroll, True, True, 0)
        self.populate_drawer()
        return box

    def populate_drawer(self):
        for c in self.drawer_flow.get_children():
            self.drawer_flow.remove(c)
        apps = [a for a in Gio.AppInfo.get_all() if a.should_show()]
        apps.sort(key=lambda a: a.get_name().casefold())
        for a in apps:
            self.drawer_flow.add(self.make_app_button(a, 52))
        self.drawer_flow.show_all()

    def drawer_filter(self, child):
        q = self.search.get_text().strip().lower()
        if not q:
            return True
        app = child.get_child()._app
        return q in app.get_name().lower() or q in (app.get_executable() or "").lower()

    def on_search_activate(self, *_):
        for c in self.drawer_flow.get_children():
            if c.get_child_visible() and self.drawer_filter(c):
                self.launch(c.get_child()._app)
                break

    # --- pantalla de ajustes
    def build_settings(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=int(8 * self.s))
        head.set_margin_start(int(10 * self.s))
        back = Gtk.Button(label="←")
        back.get_style_context().add_class("flat-btn")
        back.connect("clicked", lambda *_: self.show_page("home"))
        head.pack_start(back, False, False, 0)
        box.pack_start(head, False, False, 0)
        title = self.label("Ajustes", "pagetitle", Gtk.Align.START)
        title.set_margin_start(int(24 * self.s))
        title.set_margin_bottom(int(10 * self.s))
        box.pack_start(title, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.set_kinetic_scrolling(True)
        lst = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sc.add(lst)
        box.pack_start(sc, True, True, 0)

        items = [
            ("net", "Redes e Internet", "Wi-Fi, punto de acceso", "network-wireless-symbolic",
             ("nm-connection-editor", "xfce4-settings-manager")),
            ("bt", "Dispositivos conectados", "Bluetooth, emparejamiento", "bluetooth-active-symbolic",
             ("blueman-manager", "xfce4-settings-manager")),
            ("apps", "Aplicaciones", "Aplicaciones predeterminadas", "view-app-grid-symbolic",
             ("xfce4-mime-settings", "exo-preferred-applications")),
            ("disp", "Pantalla", "Brillo, resolución, rotación", "video-display-symbolic",
             ("xfce4-display-settings",)),
            ("notif", "Notificaciones", "Historial y avisos", "preferences-system-notifications-symbolic",
             ("xfce4-notifyd-config",)),
            ("bat", "Batería", "", "battery-good-symbolic", ("xfce4-power-manager-settings",)),
            ("sto", "Almacenamiento", "", "drive-harddisk-symbolic", ("baobab", "thunar /")),
            ("snd", "Sonido", "Volumen, dispositivos", "audio-volume-high-symbolic",
             ("pavucontrol", "xfce4-mixer")),
            ("kbd", "Teclado y táctil", "Teclado en pantalla, atajos", "input-keyboard-symbolic",
             ("onboard-settings", "xfce4-keyboard-settings")),
            ("all", "Todos los ajustes de XFCE", "Centro de configuración completo",
             "preferences-system-symbolic", ("xfce4-settings-manager",)),
        ]
        self.set_sub = {}
        for key, name, sub, icon, cmds in items:
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.get_style_context().add_class("flat-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=int(18 * self.s))
            row.get_style_context().add_class("row")
            img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR)
            img.set_pixel_size(int(26 * self.s))
            row.pack_start(img, False, False, 0)
            tv = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            tv.pack_start(self.label(name, "row-title", Gtk.Align.START), False, False, 0)
            sl = self.label(sub, "row-sub", Gtk.Align.START)
            tv.pack_start(sl, False, False, 0)
            row.pack_start(tv, True, True, 0)
            btn.add(row)
            btn.connect("clicked", lambda _b, c=cmds: open_first(*c))
            lst.pack_start(btn, False, False, 0)
            self.set_sub[key] = sl
        return box

    # --- ajustes rapidos
    def make_tile(self, icon, title, cb):
        btn = Gtk.Button()
        btn.get_style_context().add_class("tile")
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(4 * self.s))
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DND)
        img.set_pixel_size(int(30 * self.s))
        vb.pack_start(img, False, False, 0)
        vb.pack_start(self.label(title, "tile-title"), False, False, 0)
        st = self.label("", "tile-sub")
        st.set_ellipsize(Pango.EllipsizeMode.END)
        st.set_max_width_chars(12)
        vb.pack_start(st, False, False, 0)
        btn.add(vb)
        btn.connect("clicked", lambda *_: cb())
        return btn, st

    def set_tile(self, key, on, text=""):
        btn, st = self.tiles[key]
        ctx = btn.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("on")
        st.set_text(text)

    def build_qs(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(14 * self.s))
        box.get_style_context().add_class("qs")
        self.qs_clock = self.label("", "qs-clock", Gtk.Align.START)
        self.qs_date = self.label("", "sub", Gtk.Align.START)
        box.pack_start(self.qs_clock, False, False, 0)
        box.pack_start(self.qs_date, False, False, 0)

        grid = Gtk.Grid(column_homogeneous=True, row_homogeneous=True,
                        column_spacing=int(10 * self.s), row_spacing=int(10 * self.s))
        self.tiles = {}
        defs = [
            ("wifi", "network-wireless-symbolic", "Wi-Fi", self.t_wifi),
            ("bt", "bluetooth-active-symbolic", "Bluetooth", self.t_bt),
            ("rot", "object-rotate-right-symbolic", "Rotar", self.t_rot),
            ("theme", "weather-clear-night-symbolic", "Tema", self.t_theme),
            ("kbd", "input-keyboard-symbolic", "Teclado", toggle_keyboard),
            ("max", "view-fullscreen-symbolic", "Maximizar", self.t_max),
            ("set", "preferences-system-symbolic", "Ajustes", lambda: self.show_page("settings")),
            ("off", "system-shutdown-symbolic", "Apagar", lambda: open_first("xfce4-session-logout")),
        ]
        for i, (key, icon, name, cb) in enumerate(defs):
            btn, st = self.make_tile(icon, name, cb)
            self.tiles[key] = (btn, st)
            grid.attach(btn, i % 4, i // 4, 1, 1)
        box.pack_start(grid, False, False, 0)

        self.sc_bri = self.slider(box, "display-brightness-symbolic", 5, "b")
        self.sc_vol = self.slider(box, "audio-volume-high-symbolic", 0, "v")

        close = Gtk.Button()
        close.get_style_context().add_class("flat-btn")
        h = Gtk.Box()
        h.get_style_context().add_class("handle")
        h.set_halign(Gtk.Align.CENTER)
        close.add(h)
        close.connect("clicked", lambda *_: self.set_qs(False))
        box.pack_start(close, False, False, 0)
        self.set_tile("max", self.conf.get("auto_maximize", True),
                      "Sí" if self.conf.get("auto_maximize", True) else "No")
        return box

    def slider(self, box, icon, lo, kind):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=int(14 * self.s))
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR)
        img.set_pixel_size(int(26 * self.s))
        sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, 100, 1)
        sc.set_draw_value(False)
        sc.set_hexpand(True)
        sc._hid = sc.connect("value-changed", self.on_slider, kind)
        row.pack_start(img, False, False, 0)
        row.pack_start(sc, True, True, 0)
        box.pack_start(row, False, False, 0)
        return sc

    def on_slider(self, scale, kind):
        key = "_pend_" + kind
        if getattr(self, key, None):
            GLib.source_remove(getattr(self, key))
        setattr(self, key, GLib.timeout_add(150, self.apply_slider, kind, int(scale.get_value())))

    def apply_slider(self, kind, value):
        setattr(self, "_pend_" + kind, None)
        fn = set_brightness if kind == "b" else set_volume
        threading.Thread(target=fn, args=(value,), daemon=True).start()
        return False

    # --- acciones de los tiles
    def t_wifi(self):
        def work():
            on, _ = wifi_info()
            subprocess.run(["nmcli", "radio", "wifi", "off" if on else "on"])
            time.sleep(1.2)
            GLib.idle_add(self.refresh_async)
        threading.Thread(target=work, daemon=True).start()

    def t_bt(self):
        def work():
            on = bt_on()
            subprocess.run(["rfkill", "block" if on else "unblock", "bluetooth"])
            if not on:
                subprocess.run(["bluetoothctl", "power", "on"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            time.sleep(1.0)
            GLib.idle_add(self.refresh_async)
        threading.Thread(target=work, daemon=True).start()

    def t_rot(self):
        threading.Thread(target=rotate_next, daemon=True).start()

    def t_theme(self):
        cur = self.conf["theme"]
        i = THEME_ORDER.index(cur) if cur in THEME_ORDER else 0
        self.conf["theme"] = THEME_ORDER[(i + 1) % len(THEME_ORDER)]
        save_conf(self.conf)
        self.apply_theme()
        self.populate_home()      # re-crea los iconos (color / gris)
        self.populate_drawer()
        self.refresh_async()

    def t_max(self):
        self.conf["auto_maximize"] = not self.conf.get("auto_maximize", True)
        save_conf(self.conf)
        self.set_tile("max", self.conf["auto_maximize"], "Sí" if self.conf["auto_maximize"] else "No")

    # --- estado
    def tick(self):
        now = datetime.now()
        hm = now.strftime("%H:%M")
        date = "%s, %d de %s" % (DIAS[now.weekday()], now.day, MESES[now.month - 1])
        self.clock.set_text(hm)
        self.date.set_text(date)
        self.st_time.set_text(hm)
        self.qs_clock.set_text(hm)
        self.qs_date.set_text(date)
        return True

    def refresh_async(self, init=False):
        def work():
            info = {
                "wifi": wifi_info(), "bt": bt_on(), "bat": battery_info(),
                "sto": storage_info(), "vol": get_volume() if init else None,
                "bri": get_brightness() if init else None,
            }
            GLib.idle_add(self.apply_status, info)
        threading.Thread(target=work, daemon=True).start()
        return False

    def apply_status(self, info):
        w_on, ssid = info["wifi"]
        bt = info["bt"]
        cap, st = info["bat"]
        parts = []
        if w_on:
            parts.append("Wi-Fi" + (" · " + ssid if ssid else ""))
        if bt:
            parts.append("BT")
        if cap is not None:
            parts.append("%s%d%%" % ("⚡" if st == "Charging" else "", cap))
        self.st_right.set_text("   ".join(parts))
        self.set_tile("wifi", w_on, (ssid or "Activado") if w_on else "Apagado")
        self.set_tile("bt", bt, "Activado" if bt else "Apagado")
        self.set_tile("theme", self.conf["theme"] != "light",
                      THEME_NAMES.get(self.conf["theme"], "Oscuro"))
        self.set_sub["net"].set_text(("Conectado a " + ssid) if ssid else
                                     ("Wi-Fi activado" if w_on else "Wi-Fi desactivado"))
        self.set_sub["bt"].set_text("Bluetooth activado" if bt else "Bluetooth desactivado")
        if cap is not None:
            self.set_sub["bat"].set_text("%d %% · %s" % (cap, "cargando" if st == "Charging" else "en uso"))
        else:
            self.set_sub["bat"].set_text("Sin batería detectada")
        free, used = info["sto"]
        self.set_sub["sto"].set_text("%d %% usado · %.0f GB disponibles" % (used, free))
        for key, scale in (("vol", self.sc_vol), ("bri", self.sc_bri)):
            if info[key] is not None:
                scale.handler_block(scale._hid)
                scale.set_value(info[key])
                scale.handler_unblock(scale._hid)
        return False

    # --- navegacion
    def show_page(self, name):
        self.set_qs(False)
        self.stack.set_visible_child_name(name)
        if name == "drawer":
            self.search.set_text("")
            self.drawer_scroll.get_vadjustment().set_value(0)
        elif name == "settings":
            self.refresh_async()

    def current_page(self):
        return self.stack.get_visible_child_name()

    def set_qs(self, show):
        self.qs_open = show
        self.qs_rev.set_reveal_child(show)
        if show:
            self.refresh_async()

    def go_home(self):
        def work():
            for wid, _d, _t in user_windows():
                subprocess.run(["xdotool", "windowminimize", wid])
            GLib.idle_add(self.show_page, "home")
        threading.Thread(target=work, daemon=True).start()

    def go_back(self):
        def work():
            active = run(["xdotool", "getactivewindow"])
            ours = ""
            try:
                ours = str(self.get_window().get_xid())
            except Exception:
                pass
            if not active or active == ours or not user_windows():
                GLib.idle_add(self.show_page, "home")
            else:
                subprocess.run(["xdotool", "key", "alt+Left"])
        threading.Thread(target=work, daemon=True).start()

    # --- gestos
    def on_drag_begin(self, g, x, y):
        self._start = (x, y)

    def on_drag_end(self, g, ox, oy):
        sx, sy = self._start
        s = self.s
        ax, ay = abs(ox), abs(oy)
        page = self.current_page()
        if ax < 12 * s and ay < 12 * s:  # toque en la barra de estado
            if sy < self.status_h and not self.qs_open:
                self.set_qs(True)
            return
        if ay > ax * 1.3:
            # Abrir ajustes rapidos: desde el borde superior, o desde cualquier punto
            # del tercio superior del inicio (por si el panel de XFCE tapa el borde)
            top_zone = self.H * 0.33 if page == "home" else 130 * s
            if oy > 90 * s and sy < top_zone and not self.qs_open:
                self.set_qs(True)
            elif oy < -90 * s and self.qs_open:
                self.set_qs(False)
            elif oy < -110 * s and page == "home" and sy > self.H * 0.40 and not self.qs_open:
                self.show_page("drawer")
            elif oy > 110 * s and page == "drawer" and sy < 150 * s and not self.qs_open:
                self.show_page("home")
        elif ax > ay * 1.3 and sx < 50 * s and ox > 120 * s and page != "home":
            self.show_page("home")

    # --- pantalla cambia (rotacion)
    def relayout(self):
        if self.windowed:
            return False
        self.W, self.H = screen_size()
        self.set_size_request(self.W, self.H - self.nav_h)
        self.resize(self.W, self.H - self.nav_h)
        self.move(0, 0)
        if self.nav:
            self.nav.place()
        return False


# ------------------------------------------------------------- barra navegacion
class NavBar(Gtk.Window):
    def __init__(self, app):
        super().__init__(title=NAV_TITLE)
        self.app = app
        self.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.set_decorated(False)
        self.set_accept_focus(False)
        self.set_keep_above(True)
        self.stick()
        self.get_style_context().add_class("navbar")
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        for glyph, cb in (("◁", app.go_back), ("○", app.go_home),
                          ("□", self.show_recents), ("⌨", toggle_keyboard)):
            b = Gtk.Button(label=glyph)
            b.set_can_focus(False)
            b.set_focus_on_click(False)
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.get_style_context().add_class("navbtn")
            b.connect("clicked", lambda _b, f=cb: f())
            box.pack_start(b, True, True, 0)
        self.add(box)
        self.connect("map-event", lambda *_: GLib.idle_add(self.set_struts))
        self.place()

    def place(self):
        a = self.app
        self.set_size_request(a.W, a.nav_h)
        self.resize(a.W, a.nav_h)
        self.move(0, a.H - a.nav_h)
        GLib.timeout_add(300, self.set_struts)

    def set_struts(self):
        """Reserva el espacio de la barra para que las apps maximizadas no la tapen."""
        try:
            xid = self.get_window().get_xid()
        except Exception:
            return False
        a = self.app
        spawn(["xprop", "-id", str(xid), "-f", "_NET_WM_STRUT_PARTIAL", "32c", "-set",
               "_NET_WM_STRUT_PARTIAL", "0,0,0,%d,0,0,0,0,0,0,0,%d" % (a.nav_h, a.W - 1)])
        spawn(["xprop", "-id", str(xid), "-f", "_NET_WM_STRUT", "32c", "-set",
               "_NET_WM_STRUT", "0,0,0,%d" % a.nav_h])
        return False

    def show_recents(self):
        a = self.app
        win = Gtk.Window(title=REC_TITLE)
        win.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        win.set_decorated(False)
        win.set_keep_above(True)
        win.get_style_context().add_class("mx-pop")
        w, h = int(a.W * 0.88), int(min(a.H * 0.65, 700 * a.s))
        win.set_default_size(w, h)
        win.set_position(Gtk.WindowPosition.CENTER)
        win.connect("key-press-event", lambda _w, e: win.destroy() if e.keyval == Gdk.KEY_Escape else None)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(8 * a.s))
        outer.set_border_width(int(16 * a.s))
        outer.pack_start(a.label("Aplicaciones recientes", "row-title", Gtk.Align.START), False, False, 0)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        lst = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=int(4 * a.s))
        sc.add(lst)
        wins = user_windows()
        if not wins:
            lst.pack_start(a.label("No hay aplicaciones abiertas", "row-sub"), False, False, 12)
        for wid, _d, title in wins:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ob = Gtk.Button(label=title)
            ob.get_style_context().add_class("flat-btn")
            ob.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            ob.get_child().set_halign(Gtk.Align.START)
            ob.connect("clicked", lambda _b, i=wid: (spawn(["wmctrl", "-i", "-a", i]), win.destroy()))
            xb = Gtk.Button(label="✕")
            xb.get_style_context().add_class("flat-btn")
            xb.connect("clicked", lambda _b, i=wid, r=row: (spawn(["wmctrl", "-i", "-c", i]), r.destroy()))
            row.pack_start(ob, True, True, 0)
            row.pack_start(xb, False, False, 0)
            lst.pack_start(row, False, False, 0)
        outer.pack_start(sc, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, homogeneous=True)
        b1 = Gtk.Button(label="Cerrar todo")
        b2 = Gtk.Button(label="Volver")
        for b in (b1, b2):
            b.get_style_context().add_class("flat-btn")
            foot.pack_start(b, True, True, 0)
        b1.connect("clicked", lambda *_: ([spawn(["wmctrl", "-i", "-c", i]) for i, _x, _y in wins],
                                          win.destroy()))
        b2.connect("clicked", lambda *_: win.destroy())
        outer.pack_start(foot, False, False, 0)
        win.add(outer)
        win.show_all()


# ----------------------------------------------------------------------- main
LOCK_FILE = os.path.join(CONF_DIR, "lock")


def single_instance():
    os.makedirs(CONF_DIR, exist_ok=True)
    f = open(LOCK_FILE, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("MobileXFCE ya esta en ejecucion.")
        sys.exit(0)
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def send_home():
    """--home: le pide al launcher en ejecucion que vuelva al inicio.
    Si no esta corriendo, lo inicia."""
    try:
        with open(LOCK_FILE) as f:
            pid = int(f.read().strip())
        os.kill(pid, signal.SIGUSR1)
        return
    except Exception:
        pass
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])


def main():
    if "--home" in sys.argv:
        send_home()
        return
    windowed = "--ventana" in sys.argv
    lock = single_instance()  # noqa: F841 (mantener referencia)
    conf = load_conf()
    app = Launcher(conf, windowed)
    app.connect("destroy", Gtk.main_quit)
    app.show_all()
    # Boton "Inicio" fisico (o atajo) -> `mobilexfce --home` -> SIGUSR1
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1,
                         lambda: (app.go_home(), True)[1])
    if not windowed:
        app.nav = NavBar(app)
        app.nav.show_all()
        threading.Thread(target=watcher, args=(app,), daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
