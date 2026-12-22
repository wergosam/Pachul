"""
Pachul — backupdialog.py
GTK4/libadwaita-Oberfläche für rsyncbackup.py: Profile verwalten, Backups
starten, Dateien wiederherstellen.

Die eigentliche Arbeit macht immer das Kommandozeilenprogramm rsyncbackup.py;
dieser Dialog legt nur Profile an und startet es im sichtbaren Terminal-Panel
(wie alle anderen Aktionen in Pachul — man sieht jederzeit, was passiert).
"""

import re
import shlex
import sys
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gio

import pkgmanager
import rsyncbackup as rb
from dropdown import DropdownWindow
from i18n import tr
from dialogs import _toolbar_with_header, _pad, _vbox, _hbox, _btn, _centered, show_x_button

_esc = GLib.markup_escape_text


def _cli(*args):
    """Shell-Kommando, das rsyncbackup.py mit den Pachul-Profilen aufruft."""
    return shlex.join([sys.executable or "python3", rb.SCRIPT_PATH,
                       "--profiles", str(rb.PROFILES_FILE), *args])


def _install_rsync_cmd():
    return pkgmanager.install_cmd(["rsync"]) or \
        "pkexec /usr/bin/pacman -S --needed --noconfirm rsync"


def _last_run_text(name):
    status = rb.last_status(name)
    if not status:
        return tr("No backup run yet")
    when = str(status.get("time", "")).replace("T", " ")[:16]
    result = {0: tr("successful"), rb.EXIT_WARN: tr("finished with warnings")}.get(
        status.get("code"), tr("failed"))
    return tr("Last run: {when} — {result}").format(when=when, result=result)


def _tip(widget, text):
    """Tooltip setzen (übersetzt) und das Widget zurückgeben."""
    widget.set_tooltip_text(tr(text))
    return widget


def _alert(parent, heading, body, ok_label=None, destructive=False, on_ok=None):
    ask = Adw.AlertDialog()
    ask.set_heading(heading)
    ask.set_body(body)
    ask.add_response("cancel", tr("Cancel") if ok_label else tr("Close"))
    ask.set_close_response("cancel")
    if ok_label:
        ask.add_response("ok", ok_label)
        ask.set_response_appearance(
            "ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
            else Adw.ResponseAppearance.SUGGESTED)
        ask.connect("response", lambda _d, r: on_ok() if r == "ok" and on_ok else None)
    ask.present(parent)


def _new_window(parent, title, width, height):
    win = Adw.Window()
    win.set_title(title)
    win.set_default_size(width, height)
    win.set_resizable(True)
    win.set_transient_for(parent.get_root())
    win.set_modal(True)
    return win


def _scroll(child):
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw.set_vexpand(True)
    sw.set_child(child)
    return sw


# ─── Hauptdialog: Profile ────────────────────────────────────────────────────

def show_backup_dialog(parent, run_terminal_fn):
    dialog = DropdownWindow(parent, "backup")
    dialog.set_title(tr("Backup (rsync)"))
    dialog.set_default_size(680, 640)
    tv, hdr = _toolbar_with_header()
    show_x_button(hdr)
    tv.add_top_bar(hdr)

    outer = _pad(_vbox(16), start=16, end=16, top=16, bottom=24)

    info = Adw.PreferencesGroup()
    info.set_title(tr("What this does"))
    info.set_description(tr(
        "Copies your files with rsync to another drive or folder. In snapshot "
        "mode every backup is a complete, browsable copy of its day, yet "
        "unchanged files take up no extra space — and old backups are removed "
        "automatically. In mirror mode there is a single copy that is kept up "
        "to date."))
    outer.append(info)

    has_rsync = rb.rsync_available()
    if not has_rsync:
        missing = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=tr("rsync is not installed"))
        row.set_subtitle(tr("The backup tool needs the program “rsync”."))
        install = _btn(tr("Install rsync"), "suggested-action")
        install.set_valign(Gtk.Align.CENTER)
        _tip(install, "Installs the program rsync. The progress is shown in the terminal panel.")
        install.connect("clicked", lambda *_: (
            dialog.close(), run_terminal_fn(_install_rsync_cmd(), tr("Install rsync"))))
        row.add_suffix(install)
        missing.add(row)
        outer.append(missing)

    group = Adw.PreferencesGroup()
    group.set_title(tr("Backup Profiles"))
    outer.append(group)
    rows = []

    def _launch(args, title):
        dialog.close()
        run_terminal_fn(_cli(*args), title)

    def _backup_now(p, dry_run=False):
        """Backup starten; ist das Ziel ein nicht leerer Fremdordner, vorher fragen."""
        title = (tr("Backup test: {name}") if dry_run else tr("Backup: {name}")).format(name=p.name)
        args = ["run", p.name] + (["--dry-run"] if dry_run else [])
        entries = rb.foreign_dest_entries(p.dest)
        if not entries:
            _launch(args, title)
            return
        if dry_run:                    # Testlauf ändert nichts: zeigt nur, was passieren würde
            _launch(args + ["--adopt"], title)
            return
        shown = ", ".join(entries[:5]) + (" …" if len(entries) > 5 else "")
        if p.mode == "snapshot":
            body = tr("The folder {dest} already contains {n} item(s) ({examples}) and was not created by Pachul.\n\nIf you continue, the new backup is added there as a dated subfolder. Existing files in the folder are not changed.")
            label, destructive = tr("Continue"), False
        else:
            body = tr("The folder {dest} already contains {n} item(s) ({examples}) and was not created by Pachul.\n\nIf you continue, it becomes the backup folder of this profile: files there that do not exist in the original are deleted, and changed files are overwritten.")
            label, destructive = tr("Overwrite"), True
        _alert(dialog, tr("Overwrite existing backup?"),
               body.format(dest=p.dest, n=len(entries), examples=shown),
               label, destructive, lambda: _launch(args + ["--adopt"], title))

    def _delete(p):
        def _do():
            if p.schedule:
                p.schedule = ""
                rb.apply_schedule(p)
            rb.delete_profile(p.name)
            refresh()
        _alert(dialog, tr("Delete profile “{name}”?").format(name=p.name),
               tr("Only the profile is removed. Backups already made in {dest} are kept.").format(dest=p.dest),
               tr("Delete"), True, _do)

    def _profile_row(p):
        snaps = rb.list_snapshots(p.dest) if p.mode == "snapshot" else []
        kind = tr("Snapshots") if p.mode == "snapshot" else tr("Mirror")
        parts = [f"{kind} · {', '.join(p.sources)} → {p.dest}"]
        if p.mode == "snapshot":
            parts.append(tr("{n} backup(s) available").format(n=len(snaps)))
        parts.append(_last_run_text(p.name))
        if p.schedule:
            when = {"hourly": tr("Every hour"), "daily": tr("Every day"),
                    "weekly": tr("Every week"), "monthly": tr("Every month")}.get(p.schedule, p.schedule)
            parts.append(tr("Scheduled: {when}").format(when=when))
        row = Adw.ActionRow()
        row.set_title(_esc(p.name))
        row.set_subtitle(_esc("\n".join(parts)))
        row.set_subtitle_lines(5)
        _tip(row, "Overview of this profile: type, sources, destination, last run and schedule.")

        run = _btn(tr("Back Up Now"), "suggested-action")
        run.set_valign(Gtk.Align.CENTER)
        run.set_sensitive(has_rsync)
        _tip(run, "Starts this backup now. The progress is shown in the terminal panel.")
        run.connect("clicked", lambda *_: _backup_now(p))
        row.add_suffix(run)

        menu = Gtk.MenuButton(label="⋯")
        menu.add_css_class("flat")
        menu.set_valign(Gtk.Align.CENTER)
        _tip(menu, "More actions for this profile")
        pop = Gtk.Popover()
        box = _vbox(2)
        _pad(box, start=6, end=6, top=6, bottom=6)

        def _item(label, fn, sensitive=True, tip=None):
            b = _btn(label, "flat")
            if tip:
                _tip(b, tip)
            b.set_sensitive(sensitive)
            b.connect("clicked", lambda *_: (pop.popdown(), fn()))
            box.append(b)

        _item(tr("Test Run (changes nothing)"),
              lambda: _backup_now(p, dry_run=True),
              has_rsync,
              "Shows what would be copied or deleted, without changing anything.")
        _item(tr("Check Space…"),
              lambda: _launch(["run", p.name, "--space-check"], tr("Space check: {name}").format(name=p.name)),
              has_rsync,
              "Calculates how much space the next backup needs and compares it with the free space on the destination. Nothing is copied.")
        _item(tr("Restore…"), lambda: _show_restore(dialog, p, run_terminal_fn), has_rsync,
              "Copy files from a backup back to their original place or to another folder.")
        _item(tr("Edit…"), lambda: _show_editor(dialog, p, refresh), True,
              "Change what is backed up, where it is saved and what is left out.")
        _item(tr("Delete Profile…"), lambda: _delete(p), True,
              "Removes only this profile. Backups that already exist are kept.")
        pop.set_child(box)
        menu.set_popover(pop)
        row.add_suffix(menu)
        return row

    def refresh():
        for old in rows:
            group.remove(old)
        rows.clear()
        profiles = rb.load_profiles()
        if not profiles:
            empty = Adw.ActionRow(title=tr("No backup profiles yet"))
            empty.set_subtitle(tr("Create a profile to choose what to back up and where to save it."))
            group.add(empty)
            rows.append(empty)
        for p in profiles.values():
            row = _profile_row(p)
            group.add(row)
            rows.append(row)

    refresh()

    new_btn = _btn(tr("New Backup Profile…"), "suggested-action")
    new_btn.set_halign(Gtk.Align.CENTER)
    _tip(new_btn, "Create a new backup profile: choose what to back up and where to save it.")
    new_btn.connect("clicked", lambda *_: _show_editor(dialog, None, refresh))
    outer.append(new_btn)

    tv.set_content(_scroll(outer))
    dialog.set_content(tv)
    dialog.present()


# ─── Profil-Editor ───────────────────────────────────────────────────────────

def _choose(parent, title, kind, on_path, initial=None):
    """Datei-/Ordnerauswahl. kind: 'folder' | 'file'."""
    fd = Gtk.FileDialog()
    fd.set_title(title)
    if initial and Path(initial).is_dir():
        fd.set_initial_folder(Gio.File.new_for_path(initial))

    def _done(d, result):
        try:
            gfile = d.select_folder_finish(result) if kind == "folder" else d.open_finish(result)
        except GLib.Error:
            return                                  # abgebrochen
        if gfile and gfile.get_path():
            on_path(gfile.get_path())
    (fd.select_folder if kind == "folder" else fd.open)(parent, None, _done)


# (Beschriftung, Muster, Tooltip) — anklickbare Vorschläge für „Dateimuster überspringen“
_SUGGESTIONS = (
    ("*.iso", ["*.iso"], "Disk images, often several GB each."),
    ("*.img", ["*.img"], "Raw disk images, often very large."),
    ("Virtual machine disks", ["*.vdi", "*.vmdk", "*.qcow2"], "Virtual machine disks (VirtualBox, VMware, QEMU), often tens of GB."),
    ("Downloads/", ["Downloads/"], "Every folder named Downloads."),
    ("*.tmp", ["*.tmp", "*.temp"], "Temporary files (*.tmp and *.temp)."),
    ("*~", ["*~"], "Backup copies left behind by text editors."),
    ("*.part", ["*.part", "*.crdownload"], "Unfinished downloads (*.part and *.crdownload)."),
    ("*.log", ["*.log"], "Log files."),
    ("steamapps/", ["steamapps/"], "Steam game files. They can be downloaded again."),
    ("Python environments", [".venv/", "venv/"], "Python virtual environments (.venv/ and venv/). They can be recreated."),
    ("Thumbs.db, .DS_Store", ["Thumbs.db", ".DS_Store"], "Thumbnail and folder caches created by Windows and macOS."),
)


_OPTION_TIPS = {
    "short_paths": "Shortens the paths in the backup: the full folder structure from / is not recreated.",
    "safe_links": "Symbolic links pointing outside the copied folders are not copied.",
    "skip_owner": "Owner and group are not copied. Avoids errors on drives that cannot store them.",
    "list_files": "The terminal panel lists each file while it is being copied.",
    "write_log": "Keeps a record of each run, useful for looking up errors later.",
}


_TEMPLATES = ("home", "system", "empty")


def _show_editor(parent, existing, on_saved):
    is_new = existing is None
    p0 = existing or rb.Profile("", [], "")
    editor = _new_window(parent, tr("New Backup Profile") if is_new else tr("Edit Backup Profile"), 640, 780)

    tv, hdr = _toolbar_with_header()
    cancel = _btn(tr("Cancel"), "flat")
    cancel.connect("clicked", lambda *_: editor.close())
    _tip(cancel, "Close without saving. Your changes are discarded.")
    save = _btn(tr("Save"), "suggested-action")
    _tip(save, "Save this backup profile. This does not start a backup.")
    hdr.pack_start(cancel)
    hdr.pack_end(save)
    tv.add_top_bar(hdr)

    outer = _pad(_vbox(16), start=16, end=16, top=16, bottom=24)
    error = Gtk.Label(xalign=0, wrap=True)
    error.add_css_class("error")
    error.set_visible(False)
    outer.append(error)

    # State, den die Widgets teilen
    sources = list(p0.sources)
    dest = [p0.dest]

    # ── Allgemein ──
    general = Adw.PreferencesGroup()
    general.set_title(tr("General"))
    name_row = Adw.EntryRow()
    name_row.set_title(tr("Profile name (letters, digits, - _ .)"))
    name_row.set_text(p0.name)
    if not is_new:
        name_row.set_editable(False)
        name_row.set_sensitive(False)
    _tip(name_row, "Short name of this backup profile. It cannot be changed afterwards.")
    general.add(name_row)

    template_row = Adw.ComboRow()
    template_row.set_title(tr("Start from"))
    template_row.set_model(Gtk.StringList.new([tr("My home folder"), tr("Whole system (administrator)"), tr("Empty")]))
    template_row.set_selected(0)
    _tip(template_row, "Fills in sensible settings for the chosen use. You can change everything afterwards.")
    if is_new:
        general.add(template_row)

    mode_row = Adw.ComboRow()
    mode_row.set_title(tr("Backup type"))
    mode_row.set_model(Gtk.StringList.new([tr("Snapshots — keep several versions"),
                                           tr("Mirror — one up-to-date copy")]))
    mode_row.set_selected(rb.MODES.index(p0.mode))
    _tip(mode_row, "Snapshots: every run creates a new dated folder and keeps older versions. Mirror: one single copy that always matches the original — files you delete in the original are deleted from the backup, too.")
    general.add(mode_row)

    keep_row = Adw.SpinRow.new_with_range(1, 999, 1)
    keep_row.set_title(tr("Backups to keep"))
    keep_row.set_subtitle(tr("Older backups are removed automatically after a successful run."))
    keep_row.set_value(p0.keep)
    _tip(keep_row, "How many dated backups are kept. After a successful run the oldest ones are deleted.")
    general.add(keep_row)
    outer.append(general)

    def _sync_mode(*_):
        keep_row.set_visible(mode_row.get_selected() == 0)
        try:
            del_ex.set_visible(mode_row.get_selected() == 1)
        except NameError:               # wird beim ersten Aufruf vor dem Anlegen des Schalters gerufen
            pass
    mode_row.connect("notify::selected", _sync_mode)
    _sync_mode()

    # ── Quellen ──
    src_group = Adw.PreferencesGroup()
    src_group.set_title(tr("What to back up"))
    src_rows = []

    def _rebuild_sources():
        for r in src_rows:
            src_group.remove(r)
        src_rows.clear()
        if not sources:
            r = Adw.ActionRow(title=tr("Nothing chosen yet"))
            r.set_subtitle(tr("Add the folders or files you want to protect."))
            src_group.add(r)
            src_rows.append(r)
        for s in list(sources):
            r = Adw.ActionRow()
            r.set_title(_esc(s))
            _tip(r, "This folder or file is included in the backup.")
            rm = _btn(tr("Remove"), "flat")
            rm.set_valign(Gtk.Align.CENTER)
            _tip(rm, "Remove this entry from the backup list. The original is not touched.")
            rm.connect("clicked", lambda *_a, s=s: (sources.remove(s), _rebuild_sources()))
            r.add_suffix(rm)
            src_group.add(r)
            src_rows.append(r)

    def _add_source(path):
        path = rb._norm(path)
        if path not in sources:
            sources.append(path)
        _rebuild_sources()

    head = _hbox(6)
    add_folder = _btn(tr("Add Folder…"), "flat")
    add_folder.connect("clicked", lambda *_: _choose(editor, tr("Add Folder"), "folder", _add_source,
                                                     str(Path.home())))
    add_file = _btn(tr("Add File…"), "flat")
    add_file.connect("clicked", lambda *_: _choose(editor, tr("Add File"), "file", _add_source,
                                                   str(Path.home())))
    _tip(add_folder, "Choose a folder that is included in the backup.")
    _tip(add_file, "Choose a single file that is included in the backup.")
    head.append(add_folder)
    head.append(add_file)
    src_group.set_header_suffix(head)
    outer.append(src_group)
    _rebuild_sources()

    # ── Ziel ──
    dest_group = Adw.PreferencesGroup()
    dest_group.set_title(tr("Where to save"))
    dest_row = Adw.ActionRow()
    dest_row.set_title(tr("Destination folder"))

    def _show_dest():
        dest_row.set_subtitle(_esc(dest[0]) if dest[0] else tr("Not chosen yet"))
    _show_dest()
    dest_btn = _btn(tr("Choose…"), "flat")
    dest_btn.set_valign(Gtk.Align.CENTER)
    _tip(dest_btn, "Choose the folder where the backup is saved, ideally on another drive.")
    _tip(dest_row, "The folder where the backup is saved.")

    def _set_dest(path):
        dest[0] = rb._norm(path)
        _show_dest()
    dest_btn.connect("clicked", lambda *_: _choose(editor, tr("Destination Folder"), "folder", _set_dest,
                                                   dest[0] or "/run/media"))
    dest_row.add_suffix(dest_btn)
    dest_group.add(dest_row)
    dest_group.set_description(tr("Use an empty folder, ideally on another drive. Pachul refuses to write into a folder that already contains other files."))
    outer.append(dest_group)

    # ── Ausschlüsse ──
    ex_group = Adw.PreferencesGroup()
    ex_group.set_title(tr("Leave out"))
    hidden_sw = Adw.SwitchRow()
    hidden_sw.set_title(tr("Skip hidden files and folders"))
    hidden_sw.set_subtitle(tr("On: everything whose name starts with a dot (e.g. .config, .mozilla, .ssh) is NOT backed up. Off: hidden items ARE backed up."))
    _tip(hidden_sw, "Hidden items contain your program settings and data, for example .config, .mozilla or .ssh. Turn this on only if you do not need them in the backup.")
    home_sw = Adw.SwitchRow()
    home_sw.set_title(tr("Skip caches, trash and temporary data"))
    home_sw.set_subtitle(tr("On: only .cache, .thumbnails, the trash, .var/app/*/cache, node_modules and __pycache__ are NOT backed up. Other hidden folders (e.g. .config) are still backed up."))
    _tip(home_sw, "Skips only the named cache and trash folders. To skip all hidden folders, use the option “Skip hidden files and folders”.")
    sys_sw = Adw.SwitchRow()
    sys_sw.set_title(tr("Skip system folders that never need saving"))
    sys_sw.set_subtitle(tr("On: /proc, /sys, /dev, /tmp, /run, /mnt, /media and package caches are NOT backed up."))
    _tip(sys_sw, "These folders only hold temporary or virtual data, or other drives. They are not useful in a backup.")
    for w in (hidden_sw, home_sw, sys_sw):
        ex_group.add(w)
    outer.append(ex_group)

    # ── Einzelne Ordner überspringen ──
    skip_dirs = []
    skip_group = Adw.PreferencesGroup()
    skip_group.set_title(tr("Folders to skip"))
    skip_group.set_description(tr("Folders chosen here are NOT backed up, including everything inside them. They must lie inside one of the folders listed under “What to back up”."))
    skip_rows = []

    def _rebuild_skip():
        for r in skip_rows:
            skip_group.remove(r)
        skip_rows.clear()
        if not skip_dirs:
            r = Adw.ActionRow(title=tr("No folders skipped"))
            r.set_subtitle(tr("Use “Add Folder to Skip…” to leave out folders such as Downloads or a games library."))
            skip_group.add(r)
            skip_rows.append(r)
        for d in list(skip_dirs):
            r = Adw.ActionRow()
            r.set_title(_esc(d))
            _tip(r, "This folder is left out of the backup, including everything inside it.")
            rm = _btn(tr("Remove"), "flat")
            rm.set_valign(Gtk.Align.CENTER)
            _tip(rm, "Stop skipping this folder. It will be backed up again.")
            rm.connect("clicked", lambda *_a, d=d: (skip_dirs.remove(d), _rebuild_skip()))
            r.add_suffix(rm)
            skip_group.add(r)
            skip_rows.append(r)

    def _add_skip(path):
        path = rb._norm(path)
        if path != "/" and path not in skip_dirs:
            skip_dirs.append(path)
        _rebuild_skip()

    add_skip = _btn(tr("Add Folder to Skip…"), "flat")
    _tip(add_skip, "Choose a folder that is left out of the backup, including everything inside it.")
    add_skip.connect("clicked", lambda *_: _choose(
        editor, tr("Folder to Skip"), "folder", _add_skip,
        sources[0] if sources and Path(sources[0]).is_dir() else str(Path.home())))
    skip_group.set_header_suffix(add_skip)
    outer.append(skip_group)

    # ── Dateimuster überspringen (mit anklickbaren Vorschlägen) ──
    pat_group = Adw.PreferencesGroup()
    pat_group.set_title(tr("File patterns to skip"))
    extra_row = Adw.EntryRow()
    extra_row.set_title(tr("More patterns to skip, separated by commas (e.g. *.iso, Downloads/)"))
    _tip(extra_row, "Files and folders matching these patterns are NOT backed up. Example: *.iso skips all ISO images, Downloads/ skips every folder named Downloads.")
    pat_group.add(extra_row)

    chips, syncing = [], [False]

    def _patterns():
        return [e.strip() for e in re.split(r"[,\n]", extra_row.get_text()) if e.strip()]

    def _chip_toggled(btn, pats):
        if syncing[0]:
            return
        cur = _patterns()
        if btn.get_active():
            cur += [x for x in pats if x not in cur]
        else:
            cur = [x for x in cur if x not in pats]
        syncing[0] = True
        extra_row.set_text(", ".join(cur))
        syncing[0] = False

    def _sync_chips(*_):
        if syncing[0]:
            return
        cur = set(_patterns())
        syncing[0] = True
        for btn, pats in chips:
            btn.set_active(all(x in cur for x in pats))
        syncing[0] = False
    extra_row.connect("changed", _sync_chips)

    sugg_box = _vbox(6)
    _pad(sugg_box, start=12, end=12, top=10, bottom=10)
    sugg_label = Gtk.Label(label=tr("Suggestions — click to add or remove:"), xalign=0)
    sugg_label.add_css_class("dim-label")
    sugg_box.append(sugg_label)
    flow = Gtk.FlowBox()
    flow.set_selection_mode(Gtk.SelectionMode.NONE)
    flow.set_homogeneous(False)
    flow.set_max_children_per_line(10)
    flow.set_column_spacing(6)
    flow.set_row_spacing(6)
    for label, pats, tip in _SUGGESTIONS:
        btn = Gtk.ToggleButton(label=tr(label))
        btn.add_css_class("pill")
        _tip(btn, tip)
        btn.connect("toggled", _chip_toggled, pats)
        chips.append((btn, pats))
        flow.append(btn)
    sugg_box.append(flow)
    sugg_row = Adw.PreferencesRow()
    sugg_row.set_activatable(False)
    sugg_row.set_child(sugg_box)
    pat_group.add(sugg_row)

    del_ex = Adw.SwitchRow()
    del_ex.set_title(tr("Also delete skipped items from the existing backup"))
    del_ex.set_subtitle(tr("On: everything skipped by the options above is also REMOVED from the backup copy if it is already there. Off: items saved earlier stay in the backup."))
    _tip(del_ex, "Only for the Mirror type. Use “Test Run” first: it lists every file that would be deleted. Deleted items cannot be restored from the backup.")
    del_ex.set_active(p0.delete_excluded)
    pat_group.add(del_ex)
    outer.append(pat_group)

    def _load_excludes(excludes):
        hidden_sw.set_active(all(e in excludes for e in rb.PRESET_HIDDEN_EXCLUDES))
        home_sw.set_active(all(e in excludes for e in rb.PRESET_HOME_EXCLUDES))
        sys_sw.set_active(all(e in excludes for e in rb.PRESET_SYSTEM_EXCLUDES))
        preset = set(rb.PRESET_HOME_EXCLUDES) | set(rb.PRESET_SYSTEM_EXCLUDES) | set(rb.PRESET_HIDDEN_EXCLUDES)
        rest = [e for e in excludes if e not in preset]
        skip_dirs[:] = [d for d in (rb.folder_from_exclude(e) for e in rest) if d]
        _rebuild_skip()
        extra_row.set_text(", ".join(e for e in rest if rb.folder_from_exclude(e) is None))
    _load_excludes(p0.excludes)
    _sync_mode()

    # ── Optionen ──
    opt = Adw.PreferencesGroup()
    opt.set_title(tr("Options"))
    one_fs = Adw.SwitchRow()
    one_fs.set_title(tr("Skip other drives and network shares"))
    one_fs.set_subtitle(tr("On: drives and network shares mounted inside the backed-up folders are NOT backed up."))
    _tip(one_fs, "Prevents the backup from running into USB drives or network shares that are mounted inside your folders.")
    one_fs.set_active(p0.one_file_system)
    acl = Adw.SwitchRow()
    acl.set_title(tr("Keep ACLs and extended attributes"))
    acl.set_subtitle(tr("Needed for a faithful system backup; the destination drive must support them (not FAT/exFAT)."))
    acl.set_active(p0.acls_xattrs)
    _tip(acl, "Also copies access rights (ACLs) and extended attributes. Recommended for system backups; not supported by FAT/exFAT drives.")
    root_sw = Adw.SwitchRow()
    root_sw.set_title(tr("Run with administrator rights"))
    root_sw.set_subtitle(tr("Needed for system files and other users’ data. You will be asked for your password at every run."))
    root_sw.set_active(p0.as_root)
    _tip(root_sw, "Allows backing up system files and other users’ data. The password is asked at every run, so this cannot be combined with automatic runs.")
    bw_row = Adw.SpinRow.new_with_range(0, 1000000, 100)
    bw_row.set_title(tr("Speed limit (KB/s)"))
    bw_row.set_subtitle(tr("0 means unlimited."))
    bw_row.set_value(p0.bwlimit_kbps)
    _tip(bw_row, "Limits the copy speed so the computer stays responsive. 0 means no limit.")
    sched_row = Adw.ComboRow()
    sched_row.set_title(tr("Run automatically"))
    sched_labels = [tr("Never"), tr("Every hour"), tr("Every day"), tr("Every week"), tr("Every month")]
    sched_row.set_model(Gtk.StringList.new(sched_labels))
    sched_row.set_selected(rb.SCHEDULES.index(p0.schedule))
    _tip(sched_row, "Starts this backup automatically at the chosen interval, without asking.")
    for w in (one_fs, acl, root_sw, bw_row, sched_row):
        opt.add(w)
    script = {}
    for key, title, sub in (
        ("short_paths", tr("Copy folders directly into the destination"),
         tr("Saves /home/name as destination/name instead of destination/home/name. Do not change this for an existing backup.")),
        ("safe_links", tr("Skip links that point outside the backup"),
         tr("Same as the rsync option --safe-links.")),
        ("skip_owner", tr("Do not keep owner and group"),
         tr("Useful for exFAT and NTFS drives.")),
        ("list_files", tr("Show every copied file"),
         tr("Same as the rsync option -v.")),
        ("write_log", tr("Write a log file"),
         tr("Saved in .local/state/pachul/backup under your home folder.")),
    ):
        row = Adw.SwitchRow(title=title, subtitle=sub)
        row.set_active(getattr(p0, key))
        _tip(row, _OPTION_TIPS[key])
        opt.add(row)
        script[key] = row
    outer.append(opt)

    def _sync_root(*_):
        if root_sw.get_active():
            sched_row.set_selected(0)
            sched_row.set_sensitive(False)
            sched_row.set_subtitle(tr("Not available with administrator rights."))
        else:
            sched_row.set_sensitive(True)
            sched_row.set_subtitle(tr("Uses a systemd timer; missed runs are caught up at the next start."))
    root_sw.connect("notify::active", _sync_root)
    _sync_root()

    # ── Vorlagen (nur beim Neuanlegen) ──
    def _apply_template(*_):
        kind = _TEMPLATES[template_row.get_selected()]
        if kind == "home":
            sources[:] = [str(Path.home())]
            _load_excludes(rb.PRESET_HOME_EXCLUDES)
            one_fs.set_active(True)
            acl.set_active(False)
            root_sw.set_active(False)
        elif kind == "system":
            sources[:] = ["/etc", "/home", "/root", "/usr/local", "/var/lib/pacman/local"] \
                if Path("/var/lib/pacman/local").exists() else ["/etc", "/home", "/root", "/usr/local"]
            _load_excludes(rb.PRESET_HOME_EXCLUDES + rb.PRESET_SYSTEM_EXCLUDES)
            one_fs.set_active(True)
            acl.set_active(True)
            root_sw.set_active(True)
        else:
            sources[:] = []
            _load_excludes([])
        _rebuild_sources()
    if is_new:
        template_row.connect("notify::selected", _apply_template)
        _apply_template()

    # ── Speichern ──
    def _collect():
        excludes = []
        if hidden_sw.get_active():
            excludes += rb.PRESET_HIDDEN_EXCLUDES
        if home_sw.get_active():
            excludes += rb.PRESET_HOME_EXCLUDES
        if sys_sw.get_active():
            excludes += rb.PRESET_SYSTEM_EXCLUDES
        excludes += [rb.folder_exclude(d) for d in skip_dirs]
        excludes += _patterns()
        return rb.Profile(
            **{k: row.get_active() for k, row in script.items()},
            name=name_row.get_text().strip(), sources=list(sources), dest=dest[0],
            mode=rb.MODES[mode_row.get_selected()], keep=int(keep_row.get_value()),
            excludes=list(dict.fromkeys(excludes)), one_file_system=one_fs.get_active(),
            acls_xattrs=acl.get_active(), bwlimit_kbps=int(bw_row.get_value()),
            as_root=root_sw.get_active(), schedule=rb.SCHEDULES[sched_row.get_selected()],
            delete_excluded=del_ex.get_active() and mode_row.get_selected() == 1)

    def _save(*_):
        p = _collect()
        errors = rb.validate_profile(p)
        for d in skip_dirs:
            if any(rb._inside(src, d) for src in sources):
                errors.append(tr("The folder to skip {path} contains a whole backup source. Remove the source instead.").format(path=d))
            elif not any(rb._inside(d, src) for src in sources):
                errors.append(tr("The folder to skip {path} is not inside any folder under “What to back up”.").format(path=d))
        if is_new and p.name in rb.load_profiles():
            errors.append(tr("A profile named “{name}” already exists.").format(name=p.name))
        if errors:
            error.set_label("\n".join(errors))
            error.set_visible(True)
            return
        try:
            rb.save_profile(p)
            if p.schedule or (existing and existing.schedule):
                rb.apply_schedule(p)
        except (ValueError, OSError) as exc:
            error.set_label(str(exc))
            error.set_visible(True)
            return
        editor.close()
        on_saved()
    save.connect("clicked", _save)

    tv.set_content(_scroll(outer))
    editor.set_content(tv)
    editor.present()


# ─── Wiederherstellen ────────────────────────────────────────────────────────

def _show_restore(manager, p, run_terminal_fn):
    snaps = rb.list_snapshots(p.dest) if p.mode == "snapshot" else []
    if p.mode == "snapshot" and not snaps:
        _alert(manager, tr("No backups yet"),
               tr("There is nothing to restore from {dest}. Run a backup first.").format(dest=p.dest))
        return

    win = _new_window(manager, tr("Restore: {name}").format(name=p.name), 620, 640)
    tv, hdr = _toolbar_with_header()
    cancel = _btn(tr("Cancel"), "flat")
    cancel.connect("clicked", lambda *_: win.close())
    _tip(cancel, "Close this window without restoring anything.")
    hdr.pack_end(cancel)
    tv.add_top_bar(hdr)

    outer = _pad(_vbox(16), start=16, end=16, top=16, bottom=24)
    error = Gtk.Label(xalign=0, wrap=True)
    error.add_css_class("error")
    error.set_visible(False)
    outer.append(error)

    group = Adw.PreferencesGroup()
    group.set_title(tr("What to restore"))

    snap_row = Adw.ComboRow()
    snap_row.set_title(tr("Backup"))
    _tip(snap_row, "Choose which backup, by date and time, to restore from.")
    labels = [f"{s.time:%Y-%m-%d %H:%M}" + (f"  ({tr('latest')})" if i == 0 else "")
              for i, s in enumerate(snaps)]
    snap_row.set_model(Gtk.StringList.new(labels))
    if p.mode == "snapshot":
        group.add(snap_row)

    def _snap_path():
        return snaps[snap_row.get_selected()].path if snaps else p.dest

    only_row = Adw.EntryRow()
    only_row.set_title(tr("Only this file or folder (original path, optional)"))
    _tip(only_row, "Restore only this file or folder. Leave empty to restore everything.")

    def _from_snapshot(path):
        base = _snap_path().rstrip("/")
        only_row.set_text(path[len(base):] if path.startswith(base + "/") else path)

    def _browse(kind):
        first = rb._rel(p, rb._norm(p.sources[0])) if p.sources else ""
        start = str(Path(_snap_path()) / first)
        _choose(win, tr("Choose from the backup"), kind, _from_snapshot,
                start if Path(start).is_dir() else _snap_path())
    b_file = _btn(tr("File…"), "flat")
    b_file.set_valign(Gtk.Align.CENTER)
    _tip(b_file, "Pick a single file from the backup.")
    b_file.connect("clicked", lambda *_: _browse("file"))
    b_dir = _btn(tr("Folder…"), "flat")
    b_dir.set_valign(Gtk.Align.CENTER)
    _tip(b_dir, "Pick a folder from the backup.")
    b_dir.connect("clicked", lambda *_: _browse("folder"))
    only_row.add_suffix(b_file)
    only_row.add_suffix(b_dir)
    group.add(only_row)
    group.set_description(tr("Leave the path empty to restore everything in this backup."))
    outer.append(group)

    target = Adw.PreferencesGroup()
    target.set_title(tr("Restore to"))
    where_row = Adw.ComboRow()
    where_row.set_title(tr("Location"))
    _tip(where_row, "Restore to where the files came from, or into another folder.")
    where_row.set_model(Gtk.StringList.new([tr("Original location"), tr("Another folder")]))
    target.add(where_row)
    to_row = Adw.EntryRow()
    to_row.set_title(tr("Folder to restore into"))
    _tip(to_row, "The folder the restored files are copied into.")
    pick = _btn(tr("Choose…"), "flat")
    pick.set_valign(Gtk.Align.CENTER)
    _tip(pick, "Choose the folder to restore into.")
    pick.connect("clicked", lambda *_: _choose(win, tr("Restore Into"), "folder", to_row.set_text,
                                               str(Path.home())))
    to_row.add_suffix(pick)
    target.add(to_row)
    target.set_description(tr("At the original location, files that differ are replaced by the backup version. The replaced versions are kept in ~/.local/share/pachul/restore-undo."))
    outer.append(target)

    def _sync_where(*_):
        to_row.set_visible(where_row.get_selected() == 1)
    where_row.connect("notify::selected", _sync_where)
    _sync_where()

    def _args(dry):
        only = only_row.get_text().strip()
        to = to_row.get_text().strip() if where_row.get_selected() == 1 else ""
        if only and not only.startswith("/"):
            error.set_label(tr("The path must be absolute (start with /)."))
            error.set_visible(True)
            return None
        if where_row.get_selected() == 1 and not to.startswith("/"):
            error.set_label(tr("Choose the folder to restore into."))
            error.set_visible(True)
            return None
        ref = snaps[snap_row.get_selected()].name if snaps else "latest"
        args = ["restore", p.name, ref]
        if only:
            args += ["--path", only]
        if to:
            args += ["--to", to]
        if dry:
            args.append("--dry-run")
        return args

    def _go(args, title):
        win.close()
        manager.close()
        run_terminal_fn(_cli(*args), title)

    def _preview(*_):
        args = _args(True)
        if args:
            _go(args, tr("Restore preview: {name}").format(name=p.name))

    def _restore(*_):
        args = _args(False)
        if not args:
            return
        title = tr("Restore: {name}").format(name=p.name)
        if "--to" in args:
            _go(args, title)
            return
        _alert(win, tr("Restore to the original location?"),
               tr("Files that differ will be replaced by the backup version. The replaced versions are kept in ~/.local/share/pachul/restore-undo."),
               tr("Restore"), True, lambda: _go(args, title))

    buttons = _hbox(12)
    buttons.set_halign(Gtk.Align.CENTER)
    prev_btn = _btn(tr("Preview"))
    _tip(prev_btn, "Shows what would be restored, without changing anything.")
    prev_btn.connect("clicked", _preview)
    go_btn = _btn(tr("Restore"), "suggested-action")
    _tip(go_btn, "Starts the restore. You are asked first before original files are replaced.")
    go_btn.connect("clicked", _restore)
    buttons.append(prev_btn)
    buttons.append(go_btn)
    outer.append(buttons)

    tv.set_content(_scroll(outer))
    win.set_content(tv)
    win.present()
