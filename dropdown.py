"""
Pachul — dropdown.py
Die Menüfenster der Kopfleiste als Dropdown: unter der Leiste aufgeklappt,
unten bündig mit dem Hauptfenster, Breite wie beim bisherigen Fenster.
Schliessen: ×, Esc, Klick daneben oder nochmals auf den Menüeintrag.

GTK4 erlaubt (v. a. unter Wayland) nicht, eigene Fenster zu positionieren,
darum liegen die Panels als Overlay im Hauptfenster.
"""

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gdk


class DropdownHost(Gtk.Overlay):
    def __init__(self, child, header):
        super().__init__()
        self.set_child(child)
        self.header = header
        self.buttons = {}       # key → Menü-Knopf, unter dem das Panel aufklappt
        self.panel = None

        self.layer = Gtk.Box(visible=False)      # fängt Klicks daneben ab
        click = Gtk.GestureClick(button=0)
        click.connect("pressed", lambda *_: self.close_panel())
        self.layer.add_controller(click)
        self.add_overlay(self.layer)
        self.connect("get-child-position", self._position)

        css = Gtk.CssProvider()
        data = (".pachul-dropdown { border: 1px solid alpha(currentColor, .2);"
                " border-radius: 12px;"
                " box-shadow: 0 6px 18px rgba(0,0,0,.35); }")
        css.load_from_data(data, -1)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _position(self, _overlay, child, rect):
        top = self.header.get_height()
        total_w, total_h = self.get_width(), self.get_height()
        if child is self.layer:
            rect.x, rect.width = 0, total_w
        else:
            rect.width = max(min(child.width, total_w),
                             child.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
            x = total_w - rect.width
            button = self.buttons.get(child.key)
            if button is not None:
                ok, bounds = button.compute_bounds(self)
                if ok:
                    x = min(x, int(bounds.get_x()))
            rect.x = max(0, x)
        rect.y, rect.height = top, max(0, total_h - top)
        return True

    def show_panel(self, panel):
        same = self.panel is not None and self.panel.key == panel.key
        self.close_panel()
        if same:                 # zweiter Klick auf denselben Eintrag
            return
        self.panel = panel
        self.layer.set_visible(True)
        self.add_overlay(panel)
        panel.grab()

    def close_panel(self):
        if self.panel is not None:
            panel, self.panel = self.panel, None
            self.layer.set_visible(False)
            self.remove_overlay(panel)


class DropdownWindow(Adw.Bin):
    """Ersatz für Adw.Window / Adw.PreferencesDialog mit derselben API,
    soweit die Menüfenster sie benutzen."""

    def __init__(self, parent, key):
        super().__init__()
        self.host = parent.dropdown_host
        self.key = key
        self.width = 640
        self._title = ""
        self._focus = None
        self.add_css_class("background")
        self.add_css_class("pachul-dropdown")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    def _on_key(self, _c, keyval, *_):
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    # ── Fenster-API ──
    def set_title(self, title):
        self._title = title.strip()

    def set_default_size(self, width, _height):
        self.width = width

    def set_resizable(self, _value):
        pass

    def set_transient_for(self, _parent):
        pass

    def set_modal(self, _value):
        pass

    def set_content(self, child):
        self.set_child(child)

    def add(self, page):         # wie Adw.PreferencesDialog.add()
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(page)
        self.set_child(view)

    def set_focus(self, widget):
        self._focus = widget

    def present(self, *_):
        self._adapt_header(self)
        self.host.show_panel(self)

    def close(self):
        if self.host.panel is self:
            self.host.close_panel()

    def grab(self):
        if self._focus is not None:
            self._focus.grab_focus()
        else:
            self.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def _adapt_header(self, widget):
        """Die Fenster-Knöpfe der Titelleiste würden hier das Hauptprogramm
        schliessen — durch ein eigenes × ersetzen."""
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, Adw.HeaderBar):
                child.set_show_start_title_buttons(False)
                child.set_show_end_title_buttons(False)
                child.set_title_widget(Adw.WindowTitle(title=self._title))
                x = Gtk.Button(icon_name="window-close-symbolic")
                x.add_css_class("flat")
                x.connect("clicked", lambda *_: self.close())
                child.pack_end(x)
                return True
            if self._adapt_header(child):
                return True
            child = child.get_next_sibling()
        return False
