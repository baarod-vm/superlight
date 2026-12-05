import signal
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("XApp", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, XApp
from setproctitle import setproctitle

from superlight import _
from superlight.config import VERSION
from superlight.common_process import ProcessScanner
from superlight.page_resources import ResourcesPage
from superlight.page_battery import BatteryPage, PowerMonitor
from superlight.page_apps import AppsPage, Catalog, group_apps
from superlight.page_processes import ProcessesPage
from superlight.page_storage import StoragePage

PAGES = ("resources", "apps", "processes", "battery", "storage")
COLLAPSE_WIDTH = 650


class SuperlightWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=_("System Monitor"))
        self.settings = app.settings
        width = max(300, self.settings.get_int("window-width"))
        height = max(250, self.settings.get_int("window-height"))
        self.set_default_size(width, height)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("superlight")

        self.user_collapsed = self.settings.get_boolean("sidebar-collapsed")
        self._auto_toggling = False

        css = Gtk.CssProvider()
        css.load_from_data(b"""
            .sidebar.mini-rail row box {
                margin-left: 4px;
                margin-right: 4px;
            }
        """)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.resources = ResourcesPage(self.settings)
        self.scanner = ProcessScanner()
        self.processes = ProcessesPage(self, self.settings, self.scanner)
        self.battery_page = BatteryPage(self.settings)
        self.storage_page = StoragePage(self)
        self.catalog = Catalog()
        self.apps_page = AppsPage(self, self.settings, self.scanner, self.catalog)

        header = Gtk.HeaderBar(title=_("System Monitor"), show_close_button=True)

        self.sidebar_toggle = Gtk.ToggleButton(active=not self.user_collapsed)
        self.sidebar_toggle.set_image(
            Gtk.Image.new_from_icon_name("xsi-view-left-pane-symbolic", Gtk.IconSize.BUTTON)
        )
        self.sidebar_toggle.set_tooltip_text(_("Toggle Sidebar"))
        self.sidebar_toggle.connect("toggled", self.on_sidebar_toggled)
        header.pack_start(self.sidebar_toggle)

        menu = Gtk.Menu()
        menu.append(Gtk.MenuItem(label=_("About"), action_name="app.about"))
        menu.append(Gtk.SeparatorMenuItem())
        menu.append(Gtk.MenuItem(label=_("Quit"), action_name="app.quit"))
        menu.show_all()
        menu_button = Gtk.MenuButton(popup=menu)
        menu_button.set_image(Gtk.Image.new_from_icon_name("xsi-open-menu-symbolic", Gtk.IconSize.BUTTON))
        header.pack_end(menu_button)
        self.set_titlebar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_UP_DOWN)
        self.stack.add_titled(self.resources, "resources", _("Resources"))
        if group_apps(self.scanner.scan_now({"unit", "command"}), GLib.get_user_name(), self.catalog):
            self.stack.add_titled(self.apps_page, "apps", _("Apps"))
            self.stack.child_set_property(self.apps_page, "icon-name", "xsi-apps-symbolic")
        self.stack.add_titled(self.processes, "processes", _("Processes"))
        self.stack.add_titled(self.storage_page, "storage", _("Storage"))
        self.stack.child_set_property(self.storage_page, "icon-name", "xsi-drive-harddisk-symbolic")
        self.stack.child_set_property(self.resources, "icon-name", "xsi-cpu-symbolic")
        self.stack.child_set_property(self.processes, "icon-name", "xsi-executable-symbolic")

        self.sidebar = XApp.StackSidebar()
        self.sidebar.set_stack(self.stack)
        self.sidebar.set_size_request(180, -1)
        self.sidebar.get_style_context().add_class("sidebar")

        layout = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        layout.pack_start(self.sidebar, False, False, 0)
        layout.pack_start(self.stack, True, True, 0)
        self.add(layout)
        layout.show_all()
        self.update_sidebar_mode()

        self.stack.connect("add", lambda *_: self.update_sidebar_mode())
        self.stack.connect("remove", lambda *_: self.update_sidebar_mode())
        self.connect("size-allocate", self.on_window_size_allocate)

        self.power = PowerMonitor(self.update_battery_page)
        self.update_battery_page()
        self.show_page(self.settings.get_string("page"))
        self.stack.connect("notify::visible-child", self.on_page_changed)
        self.on_page_changed()

        self.sample_timer = GLib.timeout_add(1000, self.refresh)
        self.connect("delete-event", self.on_delete_event)
        self.connect("destroy", self.stop_timers)

    def on_sidebar_toggled(self, button):
        if not self._auto_toggling:
            self.user_collapsed = not button.get_active()
            self.settings.set_boolean("sidebar-collapsed", self.user_collapsed)
        self.update_sidebar_mode()

    def on_window_size_allocate(self, _window, allocation):
        is_narrow = allocation.width < COLLAPSE_WIDTH
        should_expand = not (is_narrow or self.user_collapsed)
        if self.sidebar_toggle.get_active() != should_expand:
            self._auto_toggling = True
            self.sidebar_toggle.set_active(should_expand)
            self._auto_toggling = False

    def update_sidebar_mode(self):
        expanded = self.sidebar_toggle.get_active()
        self.sidebar.set_size_request(180 if expanded else -1, -1)

        ctx = self.sidebar.get_style_context()
        if expanded:
            ctx.remove_class("mini-rail")
        else:
            ctx.add_class("mini-rail")

        def walk_widgets(widget):
            if isinstance(widget, Gtk.ListBoxRow):
                row_box = widget.get_child()
                if isinstance(row_box, Gtk.Container):
                    label_text = None
                    for child in row_box.get_children():
                        if isinstance(child, Gtk.Label):
                            label_text = child.get_text()
                            child.set_no_show_all(not expanded)
                            child.set_visible(expanded)
                    widget.set_tooltip_text(None if expanded else label_text)
                return

            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    walk_widgets(child)

        walk_widgets(self.sidebar)

    def on_delete_event(self, _window, _event):
        gdk_window = self.get_window()
        if gdk_window is not None:
            state = gdk_window.get_state()
            is_maximized = bool(state & Gdk.WindowState.MAXIMIZED)
            is_fullscreen = bool(state & Gdk.WindowState.FULLSCREEN)
            if not (is_maximized or is_fullscreen):
                width, height = self.get_size()
                self.settings.set_int("window-width", width)
                self.settings.set_int("window-height", height)
        return False

    def show_page(self, name):
        if name in PAGES and self.stack.get_child_by_name(name) is not None:
            self.stack.set_visible_child_name(name)

    def update_battery_page(self):
        devices = self.power.devices()
        present = self.battery_page.get_parent() is not None
        if devices and not present:
            self.stack.add_titled(self.battery_page, "battery", _("Battery"))
            self.stack.child_set_property(self.battery_page, "icon-name", "xsi-battery-level-100-symbolic")
            self.stack.child_set_property(self.battery_page, "position",
                                          self.stack.child_get_property(self.storage_page, "position"))
            self.battery_page.show_all()
        elif not devices and present:
            if self.stack.get_visible_child() is self.battery_page:
                self.show_page("resources")
            self.stack.remove(self.battery_page)
        if devices:
            self.battery_page.set_devices(devices)

    def on_page_changed(self, *_):
        name = self.stack.get_visible_child_name()
        if name is None:
            return
        self.settings.set_string("page", name)
        if name == "processes":
            self.processes.refresh()
        if name == "apps":
            self.apps_page.refresh()
        if name == "storage":
            self.storage_page.refresh()
        if name == "battery":
            self.battery_page.load_history()

    def stop_timers(self, _window):
        GLib.source_remove(self.sample_timer)
        self.storage_page.stop()
        self.resources.stop()

    def refresh(self):
        self.resources.refresh()
        if self.stack.get_visible_child() is self.processes:
            self.processes.refresh()
        elif self.stack.get_visible_child() is self.apps_page:
            self.apps_page.refresh()
        elif self.stack.get_visible_child() is self.battery_page:
            self.battery_page.refresh()
        return True


class SuperlightApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.x.superlight", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.settings = Gio.Settings.new("org.x.superlight")
        self.window = None
        self.add_main_option("page", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
                             "Show a page: %s" % ", ".join(PAGES), "PAGE")

    def do_startup(self):
        Gtk.Application.do_startup(self)
        for name, handler in {
            "about": lambda *_: self.show_about(),
            "toggle-sidebar": lambda *_: self.toggle_sidebar(),
            "quit": lambda *_: self.quit(),
        }.items():
            action = Gio.SimpleAction.new(name, None)
