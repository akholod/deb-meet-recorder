"""Tray icon over D-Bus (StatusNotifierItem + com.canonical.dbusmenu), no extra libraries:
AppIndicator is GTK3-only, the app is GTK4. Shown by Ubuntu's AppIndicator extension."""
from pathlib import Path

from gi.repository import Gio, GLib

ICONS = str(Path(__file__).resolve().parent / "icons")
ITEM_PATH, MENU_PATH = "/StatusNotifierItem", "/MenuBar"
TOGGLE, SHOW, QUIT = 1, 2, 4

XML = """<node>
 <interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="i" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
  <signal name="NewIcon"/><signal name="NewTitle"/><signal name="NewToolTip"/>
  <signal name="NewStatus"><arg type="s"/></signal>
 </interface>
 <interface name="com.canonical.dbusmenu">
  <property name="Version" type="u" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconThemePath" type="as" access="read"/>
  <method name="GetLayout">
   <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
   <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
  </method>
  <method name="GetGroupProperties">
   <arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{sv})" direction="out"/>
  </method>
  <method name="GetProperty">
   <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/>
  </method>
  <method name="Event">
   <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
   <arg type="u" direction="in"/>
  </method>
  <method name="EventGroup">
   <arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/>
  </method>
  <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="AboutToShowGroup">
   <arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/>
  </method>
  <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
  <signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>
 </interface>
</node>"""


class Tray:
    def __init__(self, conn, on_toggle, on_show, on_quit):
        self.conn, self.actions = conn, {TOGGLE: on_toggle, SHOW: on_show, QUIT: on_quit}
        self.recording, self.label, self.revision = False, "● Начать запись", 1
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        for path, iface in ((ITEM_PATH, node.interfaces[0]), (MENU_PATH, node.interfaces[1])):
            conn.register_object(path, iface, self._call, self._prop, None)
        Gio.bus_watch_name_on_connection(conn, "org.kde.StatusNotifierWatcher",
                                         Gio.BusNameWatcherFlags.NONE, self._register, None)

    @staticmethod
    def available(conn):
        r = conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                           "NameHasOwner", GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
                           None, Gio.DBusCallFlags.NONE, 1000)
        return r.unpack()[0]

    def _register(self, conn, *_):   # also re-registers after a GNOME Shell restart
        conn.call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                  "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem",
                  GLib.Variant("(s)", (conn.get_unique_name(),)), None, Gio.DBusCallFlags.NONE,
                  -1, None, None)

    def set_state(self, recording, label):
        icon_changed = recording != self.recording
        self.recording, self.label = recording, label
        self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewToolTip")
        if icon_changed:
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewIcon")
        self._emit(MENU_PATH, "com.canonical.dbusmenu", "ItemsPropertiesUpdated",
                   GLib.Variant("(a(ia{sv})a(ias))", ([(TOGGLE, {"label": GLib.Variant("s", label)})], [])))

    def _emit(self, path, iface, name, args=None):
        self.conn.emit_signal(None, path, iface, name, args)

    # ---------- D-Bus ----------
    def _items(self):
        s, b = (lambda v: GLib.Variant("s", v)), (lambda v: GLib.Variant("b", v))
        return {TOGGLE: {"label": s(self.label), "enabled": b(True), "visible": b(True)},
                SHOW: {"label": s("Открыть окно"), "enabled": b(True), "visible": b(True)},
                3: {"type": s("separator"), "visible": b(True)},
                QUIT: {"label": s("Выход"), "enabled": b(True), "visible": b(True)}}

    def _layout(self):
        kids = [GLib.Variant("(ia{sv}av)", (i, p, [])) for i, p in self._items().items()]
        return (0, {"children-display": GLib.Variant("s", "submenu")}, kids)

    def _call(self, conn, sender, path, iface, method, params, inv):
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(self.actions[SHOW])
            return inv.return_value(None)
        if method == "GetLayout":
            return inv.return_value(GLib.Variant("(u(ia{sv}av))", (self.revision, self._layout())))
        if method == "GetGroupProperties":
            ids = params.unpack()[0]
            items = self._items()
            return inv.return_value(GLib.Variant("(a(ia{sv}))", (
                [(i, items[i]) for i in (ids or items) if i in items],)))
        if method == "GetProperty":
            i, name = params.unpack()
            return inv.return_value(GLib.Variant("(v)", (self._items().get(i, {}).get(name, GLib.Variant("s", "")),)))
        if method == "Event":
            i, event = params.unpack()[:2]
            if event == "clicked" and i in self.actions:
                GLib.idle_add(self.actions[i])
            return inv.return_value(None)
        if method == "EventGroup":
            for i, event, *_ in params.unpack()[0]:
                if event == "clicked" and i in self.actions:
                    GLib.idle_add(self.actions[i])
            return inv.return_value(GLib.Variant("(ai)", ([],)))
        if method == "AboutToShow":
            return inv.return_value(GLib.Variant("(b)", (False,)))
        if method == "AboutToShowGroup":
            return inv.return_value(GLib.Variant("(aiai)", ([], [])))
        inv.return_value(None)   # ContextMenu, Scroll: nothing to do

    def _prop(self, conn, sender, path, iface, name):
        tip = "Идёт запись — " + self.label.split("  ")[-1] if self.recording else "Meet Recorder"
        return {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "meet-rec"),
            "Title": GLib.Variant("s", "Meet Recorder"),
            "Status": GLib.Variant("s", "Active" if iface.endswith("StatusNotifierItem") else "normal"),
            "WindowId": GLib.Variant("i", 0),
            "IconName": GLib.Variant("s", "meetrec-rec" if self.recording else "meetrec-idle"),
            "IconThemePath": GLib.Variant("s", ICONS) if iface.endswith("StatusNotifierItem")
            else GLib.Variant("as", [ICONS]),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], "Meet Recorder", tip)),
            "ItemIsMenu": GLib.Variant("b", False),
            "Menu": GLib.Variant("o", MENU_PATH),
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
        }.get(name)
