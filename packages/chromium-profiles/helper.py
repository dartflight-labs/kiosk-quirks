#!/usr/bin/env python3
"""Chromium profile picker for the shared Autodarts kiosk."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HELPER_VERSION = "1.0.0"
RESERVED_SLUGS = {"default", "guest"}
RESERVED_LABELS = {"guest", "gast", "default", "standard"}
MAX_NAME = 32


def locale_de() -> bool:
    lang = os.environ.get("LANG") or os.environ.get("LC_ALL") or ""
    try:
        for line in (
            Path("/etc/default/locale").read_text(encoding="utf-8").splitlines()
        ):
            if line.startswith("LANG="):
                lang = line.split("=", 1)[1].strip().strip("\"'")
                break
    except OSError:
        pass
    return lang.startswith("de_") or lang.startswith("de.")


DE = locale_de()


def t(en: str, de: str) -> str:
    return de if DE else en


def home_dir() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def registry_path() -> Path:
    return home_dir() / ".config" / "autodarts-chromium-profiles.json"


def default_dir() -> Path:
    return home_dir() / ".config" / "autodarts-kiosk-chromium"


def extra_root() -> Path:
    return home_dir() / ".config" / "autodarts-kiosk-chromium.d"


def extra_dir(slug: str) -> Path:
    return extra_root() / slug


def guest_dir() -> Path:
    return home_dir() / ".cache" / "autodarts-kiosk-chromium-guest"


def boot_id() -> str:
    try:
        return (
            Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        )
    except OSError:
        return "unknown"


def session_stamp_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/runtime-{os.getuid()}"
    return Path(runtime) / "autodarts-chromium-profiles.picked"


def fallback_default_name() -> str:
    return t("Default", "Standard")


def guest_label() -> str:
    return t("Guest", "Gast")


def empty_registry() -> dict:
    return {
        "default_name_set": False,
        "last_slug": "default",
        "boot_id": "",
        "profiles": [
            {
                "slug": "default",
                "display_name": fallback_default_name(),
                "role": "default",
            }
        ],
    }


def load_registry() -> dict:
    path = registry_path()
    data = empty_registry()
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
    profiles = []
    seen = set()
    for row in data.get("profiles") or []:
        if not isinstance(row, dict):
            continue
        slug = str(row.get("slug") or "").strip()
        role = str(row.get("role") or "user").strip()
        name = str(row.get("display_name") or "").strip()
        if not slug or slug in seen or slug == "guest":
            continue
        if slug == "default":
            role = "default"
        elif role == "default":
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", slug):
            continue
        if not name:
            name = fallback_default_name() if slug == "default" else slug
        profiles.append({"slug": slug, "display_name": name, "role": role})
        seen.add(slug)
    if "default" not in seen:
        profiles.insert(
            0,
            {
                "slug": "default",
                "display_name": fallback_default_name(),
                "role": "default",
            },
        )
    else:
        profiles.sort(key=lambda row: (0 if row["slug"] == "default" else 1))
        default_row = next(row for row in profiles if row["slug"] == "default")
        extras = [row for row in profiles if row["slug"] != "default"]
        profiles = [default_row, *extras]
    data["profiles"] = profiles
    last = str(data.get("last_slug") or "default")
    if last != "guest" and last not in {row["slug"] for row in profiles}:
        last = "default"
    data["last_slug"] = last
    data["default_name_set"] = bool(data.get("default_name_set"))
    return data


def save_registry(data: dict) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def profile_dir(slug: str) -> Path:
    if slug == "default":
        return default_dir()
    if slug == "guest":
        return guest_dir()
    return extra_dir(slug)


def display_name(data: dict, slug: str) -> str:
    if slug == "guest":
        return guest_label()
    for row in data["profiles"]:
        if row["slug"] == slug:
            name = row["display_name"]
            if slug == "default":
                return f"{name} *"
            return name
    return slug


def names_in_use(data: dict, skip_slug: str | None = None) -> set[str]:
    used = {guest_label().casefold(), "guest", "gast"}
    for row in data["profiles"]:
        if skip_slug and row["slug"] == skip_slug:
            continue
        used.add(row["display_name"].casefold())
        if row["slug"] == "default":
            used.add(fallback_default_name().casefold())
    return used


def validate_name(data: dict, name: str, skip_slug: str | None = None) -> str | None:
    cleaned = " ".join(name.split())
    if not cleaned:
        return t("Enter a name.", "Bitte einen Namen eingeben.")
    if len(cleaned) > MAX_NAME:
        return t("Name is too long.", "Name ist zu lang.")
    if cleaned.replace("*", "").strip() == "":
        return t("Name cannot be only *.", "Name darf nicht nur * sein.")
    if "*" in cleaned:
        return t("Name cannot contain *.", "Name darf kein * enthalten.")
    folded = cleaned.casefold()
    if skip_slug != "default" and folded in RESERVED_LABELS:
        return t("That name is reserved.", "Dieser Name ist reserviert.")
    if skip_slug == "default" and folded in {"guest", "gast"}:
        return t("That name is reserved.", "Dieser Name ist reserviert.")
    if folded in names_in_use(data, skip_slug=skip_slug):
        return t("That name is already used.", "Dieser Name ist schon vergeben.")
    return None


def slugify(name: str, data: dict) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not raw or raw in RESERVED_SLUGS:
        raw = "player"
    slug = raw[:48]
    existing = {row["slug"] for row in data["profiles"]}
    if slug not in existing and slug not in RESERVED_SLUGS:
        return slug
    n = 2
    while True:
        candidate = f"{raw[:44]}-{n}"
        if candidate not in existing and candidate not in RESERVED_SLUGS:
            return candidate
        n += 1


def wipe_guest() -> None:
    path = guest_dir()
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def ensure_dirs(data: dict) -> None:
    default_dir().mkdir(parents=True, exist_ok=True)
    extra_root().mkdir(parents=True, exist_ok=True)
    for row in data["profiles"]:
        if row["slug"] != "default":
            extra_dir(row["slug"]).mkdir(parents=True, exist_ok=True)


def stamp_session() -> None:
    path = session_stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(boot_id() + "\n", encoding="utf-8")


def session_stamped() -> bool:
    path = session_stamp_path()
    try:
        return path.read_text(encoding="utf-8").strip() == boot_id()
    except OSError:
        return False


def have_gui() -> bool:
    return bool(os.environ.get("DISPLAY"))


def gtk_available() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # noqa: F401

        return True
    except (ImportError, ValueError):
        return False


def yad_available() -> bool:
    return shutil.which("yad") is not None


def kill_kiosk_chromiums() -> None:
    paths = [
        default_dir(),
        guest_dir(),
    ]
    extra = extra_root()
    if extra.is_dir():
        paths.extend(sorted(p for p in extra.iterdir() if p.is_dir()))
    for path in paths:
        kill_profile(path)


def kill_profile(path: Path) -> None:
    needle = f"--user-data-dir={path}"
    try:
        out = subprocess.check_output(["pgrep", "-af", "chromium"], text=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        pid_s, cmd = parts
        padded = f"{cmd} "
        if f"{needle} " not in padded:
            continue
        try:
            os.kill(int(pid_s), signal.SIGTERM)
        except (ProcessLookupError, ValueError, PermissionError):
            pass
    time.sleep(0.4)


def ask_name_gtk(title: str, text: str, initial: str = "") -> str | None:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    dialog = Gtk.Dialog(title=title, flags=Gtk.DialogFlags.MODAL)
    dialog.set_keep_above(True)
    dialog.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
    dialog.set_default_size(460, 180)
    dialog.add_button(t("Cancel", "Abbrechen"), Gtk.ResponseType.CANCEL)
    dialog.add_button(t("Save", "Speichern"), Gtk.ResponseType.OK)
    box = dialog.get_content_area()
    box.set_spacing(8)
    box.set_border_width(12)
    label = Gtk.Label(label=text, xalign=0)
    label.set_line_wrap(True)
    entry = Gtk.Entry()
    entry.set_text(initial)
    entry.set_activates_default(True)
    box.pack_start(label, False, False, 0)
    box.pack_start(entry, False, False, 0)
    dialog.set_default_response(Gtk.ResponseType.OK)
    dialog.show_all()
    response = dialog.run()
    value = entry.get_text()
    dialog.destroy()
    if response != Gtk.ResponseType.OK:
        return None
    return value


def info_gtk(title: str, text: str) -> None:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    dialog = Gtk.MessageDialog(
        flags=Gtk.DialogFlags.MODAL,
        type=Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.OK,
        text=title,
    )
    dialog.format_secondary_text(text)
    dialog.set_keep_above(True)
    dialog.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
    dialog.run()
    dialog.destroy()


def confirm_gtk(title: str, text: str) -> bool:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    dialog = Gtk.MessageDialog(
        flags=Gtk.DialogFlags.MODAL,
        type=Gtk.MessageType.QUESTION,
        buttons=Gtk.ButtonsType.OK_CANCEL,
        text=title,
    )
    dialog.format_secondary_text(text)
    dialog.set_keep_above(True)
    dialog.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
    ok = dialog.run() == Gtk.ResponseType.OK
    dialog.destroy()
    return ok


def ask_name_yad(title: str, text: str, initial: str = "") -> str | None:
    try:
        out = subprocess.check_output(
            [
                "yad",
                "--center",
                "--on-top",
                "--title",
                title,
                "--text",
                text,
                "--entry",
                "--entry-text",
                initial,
                "--width",
                "460",
                "--button",
                f"{t('Cancel', 'Abbrechen')}:1",
                "--button",
                f"{t('Save', 'Speichern')}:0",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return None
    return out.strip()


def info_yad(title: str, text: str) -> None:
    subprocess.run(
        [
            "yad",
            "--center",
            "--on-top",
            "--info",
            "--title",
            title,
            "--text",
            text,
            "--width",
            "460",
            "--button",
            "OK:0",
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def confirm_yad(title: str, text: str) -> bool:
    rc = subprocess.run(
        [
            "yad",
            "--center",
            "--on-top",
            "--question",
            "--title",
            title,
            "--text",
            text,
            "--width",
            "460",
            "--button",
            f"{t('Cancel', 'Abbrechen')}:1",
            "--button",
            f"{t('Delete', 'Löschen')}:0",
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode
    return rc == 0


def pick_gtk(data: dict, timeout: int | None) -> str | None:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    chosen: dict[str, str | None] = {"slug": None}
    done = {"v": False}
    armed = {"v": False}

    win = Gtk.Window(title=t("Who is playing?", "Wer spielt?"))
    win.set_keep_above(True)
    win.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
    win.set_default_size(520, 420)
    win.set_border_width(12)

    vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    win.add(vbox)

    legend = Gtk.Label(
        label=t(
            "* = default profile, cannot be deleted\nGuest is cleared after reboot",
            "* = Standardprofil, kann nicht gelöscht werden\nGast wird nach einem Neustart geleert",
        ),
        xalign=0,
    )
    legend.set_line_wrap(True)
    vbox.pack_start(legend, False, False, 0)

    listbox = Gtk.ListBox()
    listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
    rows: list[tuple[str, Gtk.ListBoxRow]] = []

    def add_row(slug: str, label: str) -> None:
        row = Gtk.ListBoxRow()
        row.slug = slug  # type: ignore[attr-defined]
        lab = Gtk.Label(label=label, xalign=0)
        lab.set_margin_top(10)
        lab.set_margin_bottom(10)
        lab.set_margin_start(8)
        row.add(lab)
        listbox.add(row)
        rows.append((slug, row))

    for row in data["profiles"]:
        add_row(row["slug"], display_name(data, row["slug"]))
    add_row("guest", guest_label())

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.add(listbox)
    vbox.pack_start(scroll, True, True, 0)

    buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btn_new = Gtk.Button(label=t("New", "Neu"))
    btn_rename = Gtk.Button(label=t("Rename", "Umbenennen"))
    btn_delete = Gtk.Button(label=t("Delete", "Löschen"))
    btn_continue = Gtk.Button(label=t("Continue", "Weiter"))
    btn_cancel = Gtk.Button(label=t("Cancel", "Abbrechen"))
    for btn in (btn_new, btn_rename, btn_delete, btn_continue, btn_cancel):
        btn.set_size_request(110, 40)
    buttons.pack_start(btn_new, False, False, 0)
    buttons.pack_start(btn_rename, False, False, 0)
    buttons.pack_start(btn_delete, False, False, 0)
    buttons.pack_end(btn_continue, False, False, 0)
    if not timeout:
        buttons.pack_end(btn_cancel, False, False, 0)
    vbox.pack_start(buttons, False, False, 0)

    remaining = {"n": timeout or 0, "id": 0}

    def continue_label() -> str:
        if remaining["n"] > 0:
            return t(f"Continue  {remaining['n']}", f"Weiter  {remaining['n']}")
        return t("Continue", "Weiter")

    def stop_timeout(*_args) -> None:
        if not armed["v"]:
            return
        if remaining["id"]:
            GLib.source_remove(remaining["id"])
            remaining["id"] = 0
        remaining["n"] = 0
        btn_continue.set_label(continue_label())

    def selected_slug() -> str:
        row = listbox.get_selected_row()
        if row is None:
            return data["last_slug"]
        return getattr(row, "slug", data["last_slug"])

    def select_slug(slug: str) -> None:
        for item_slug, row in rows:
            if item_slug == slug:
                listbox.select_row(row)
                return
        if rows:
            listbox.select_row(rows[0][1])

    def refresh_and_reselect(slug: str) -> None:
        nonlocal data
        data = load_registry()
        for _slug, row in list(rows):
            listbox.remove(row)
        rows.clear()
        for row in data["profiles"]:
            add_row(row["slug"], display_name(data, row["slug"]))
        add_row("guest", guest_label())
        listbox.show_all()
        select_slug(slug)

    def finish(slug: str | None) -> None:
        if done["v"]:
            return
        done["v"] = True
        chosen["slug"] = slug
        Gtk.main_quit()

    def on_continue(*_args) -> None:
        finish(selected_slug())

    def on_cancel(*_args) -> None:
        finish(None)

    def on_new(*_args) -> None:
        stop_timeout()
        name = ask_name_gtk(
            t("New profile", "Neues Profil"),
            t(
                "Name shown in the picker. This profile starts with a fresh Autodarts login.",
                "Name in der Auswahl. Dieses Profil startet mit einem neuen Autodarts-Login.",
            ),
        )
        if name is None:
            return
        err = validate_name(data, name)
        if err:
            info_gtk(t("New profile", "Neues Profil"), err)
            return
        cleaned = " ".join(name.split())
        slug = slugify(cleaned, data)
        extra_dir(slug).mkdir(parents=True, exist_ok=True)
        data["profiles"].append({"slug": slug, "display_name": cleaned, "role": "user"})
        data["last_slug"] = slug
        save_registry(data)
        refresh_and_reselect(slug)

    def on_rename(*_args) -> None:
        stop_timeout()
        slug = selected_slug()
        if slug == "guest":
            info_gtk(
                t("Rename", "Umbenennen"),
                t("Guest cannot be renamed.", "Gast kann nicht umbenannt werden."),
            )
            return
        current = next(
            (row["display_name"] for row in data["profiles"] if row["slug"] == slug),
            "",
        )
        name = ask_name_gtk(
            t("Rename profile", "Profil umbenennen"),
            t(
                "Only the picker name changes. Login and cookies stay.",
                "Nur der Name in der Auswahl ändert sich. Login und Cookies bleiben.",
            ),
            current,
        )
        if name is None:
            return
        err = validate_name(data, name, skip_slug=slug)
        if err:
            info_gtk(t("Rename profile", "Profil umbenennen"), err)
            return
        cleaned = " ".join(name.split())
        for row in data["profiles"]:
            if row["slug"] == slug:
                row["display_name"] = cleaned
        if slug == "default":
            data["default_name_set"] = True
        save_registry(data)
        refresh_and_reselect(slug)

    def on_delete(*_args) -> None:
        stop_timeout()
        slug = selected_slug()
        if slug == "default":
            info_gtk(
                t("Delete profile", "Profil löschen"),
                t(
                    "The default profile cannot be deleted.",
                    "Das Standardprofil kann nicht gelöscht werden.",
                ),
            )
            return
        if slug == "guest":
            info_gtk(
                t("Delete profile", "Profil löschen"),
                t("Guest cannot be deleted.", "Gast kann nicht gelöscht werden."),
            )
            return
        label = display_name(data, slug)
        if not confirm_gtk(
            t("Delete profile", "Profil löschen"),
            t(
                f'Delete "{label}"?\nThis removes that Autodarts login, cookies, and cache on this kiosk.\nThe board setup is not changed.',
                f'"{label}" löschen?\nDabei werden Autodarts-Login, Cookies und Cache dieses Profils entfernt.\nDie Board-Einrichtung bleibt.',
            ),
        ):
            return
        kill_profile(extra_dir(slug))
        shutil.rmtree(extra_dir(slug), ignore_errors=True)
        data["profiles"] = [row for row in data["profiles"] if row["slug"] != slug]
        if data["last_slug"] == slug:
            data["last_slug"] = "default"
        save_registry(data)
        refresh_and_reselect(data["last_slug"])

    def tick() -> bool:
        remaining["n"] -= 1
        if remaining["n"] <= 0:
            remaining["id"] = 0
            finish(selected_slug())
            return False
        btn_continue.set_label(continue_label())
        return True

    btn_continue.connect("clicked", on_continue)
    btn_cancel.connect("clicked", on_cancel)
    btn_new.connect("clicked", on_new)
    btn_rename.connect("clicked", on_rename)
    btn_delete.connect("clicked", on_delete)

    def on_row_selected(*_args) -> None:
        stop_timeout()

    def arm_timeout() -> bool:
        armed["v"] = True
        if timeout and not done["v"]:
            remaining["n"] = timeout
            btn_continue.set_label(continue_label())
            remaining["id"] = GLib.timeout_add_seconds(1, tick)
        return False

    listbox.connect("row-selected", on_row_selected)
    win.connect("button-press-event", stop_timeout)
    win.connect("key-press-event", stop_timeout)
    win.connect("destroy", lambda *_: finish(None))

    select_slug(data["last_slug"])
    btn_continue.set_label(t("Continue", "Weiter") if not timeout else continue_label())
    win.show_all()
    GLib.idle_add(arm_timeout)
    Gtk.main()
    win.destroy()
    return chosen["slug"]


def pick_yad(data: dict, timeout: int | None) -> str | None:
    args = [
        "yad",
        "--center",
        "--on-top",
        "--title",
        t("Who is playing?", "Wer spielt?"),
        "--text",
        t(
            "* = default profile, cannot be deleted\nGuest is cleared after reboot",
            "* = Standardprofil, kann nicht gelöscht werden\nGast wird nach einem Neustart geleert",
        ),
        "--list",
        "--radiolist",
        "--column",
        "",
        "--column",
        "slug:HD",
        "--column",
        t("Profile", "Profil"),
        "--print-column",
        "2",
        "--hide-header",
        "--width",
        "520",
        "--height",
        "420",
        "--button",
        f"{t('New', 'Neu')}:2",
        "--button",
        f"{t('Rename', 'Umbenennen')}:3",
        "--button",
        f"{t('Delete', 'Löschen')}:4",
        "--button",
        f"{t('Continue', 'Weiter')}:0",
    ]
    if timeout:
        args.extend(["--timeout", str(timeout), "--timeout-indicator", "bottom"])
    else:
        args.extend(["--button", f"{t('Cancel', 'Abbrechen')}:1"])
    last = data["last_slug"]
    for row in data["profiles"]:
        sel = "TRUE" if row["slug"] == last else "FALSE"
        args.extend([sel, row["slug"], display_name(data, row["slug"])])
    args.extend(["TRUE" if last == "guest" else "FALSE", "guest", guest_label()])
    try:
        proc = subprocess.run(
            args,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    slug = (proc.stdout or "").strip().split("|")[0].strip()
    if proc.returncode in (0, 70):
        return slug or last
    if proc.returncode == 2:
        name = ask_name_yad(
            t("New profile", "Neues Profil"),
            t(
                "Name shown in the picker. This profile starts with a fresh Autodarts login.",
                "Name in der Auswahl. Dieses Profil startet mit einem neuen Autodarts-Login.",
            ),
        )
        if name is None:
            return pick_yad(data, None)
        err = validate_name(data, name)
        if err:
            info_yad(t("New profile", "Neues Profil"), err)
            return pick_yad(data, None)
        cleaned = " ".join(name.split())
        new_slug = slugify(cleaned, data)
        extra_dir(new_slug).mkdir(parents=True, exist_ok=True)
        data["profiles"].append(
            {"slug": new_slug, "display_name": cleaned, "role": "user"}
        )
        data["last_slug"] = new_slug
        save_registry(data)
        return new_slug
    if proc.returncode == 3:
        target = slug or last
        if target == "guest":
            info_yad(
                t("Rename", "Umbenennen"),
                t("Guest cannot be renamed.", "Gast kann nicht umbenannt werden."),
            )
            return pick_yad(data, None)
        current = next(
            (row["display_name"] for row in data["profiles"] if row["slug"] == target),
            "",
        )
        name = ask_name_yad(
            t("Rename profile", "Profil umbenennen"),
            t(
                "Only the picker name changes. Login and cookies stay.",
                "Nur der Name in der Auswahl ändert sich. Login und Cookies bleiben.",
            ),
            current,
        )
        if name is None:
            return pick_yad(data, None)
        err = validate_name(data, name, skip_slug=target)
        if err:
            info_yad(t("Rename profile", "Profil umbenennen"), err)
            return pick_yad(data, None)
        cleaned = " ".join(name.split())
        for row in data["profiles"]:
            if row["slug"] == target:
                row["display_name"] = cleaned
        if target == "default":
            data["default_name_set"] = True
        save_registry(data)
        return pick_yad(data, None)
    if proc.returncode == 4:
        target = slug or last
        if target in {"default", "guest"}:
            info_yad(
                t("Delete profile", "Profil löschen"),
                t(
                    "The default profile and Guest cannot be deleted.",
                    "Standardprofil und Gast können nicht gelöscht werden.",
                ),
            )
            return pick_yad(data, None)
        label = display_name(data, target)
        if confirm_yad(
            t("Delete profile", "Profil löschen"),
            t(
                f'Delete "{label}"?\nThis removes that Autodarts login, cookies, and cache on this kiosk.\nThe board setup is not changed.',
                f'"{label}" löschen?\nDabei werden Autodarts-Login, Cookies und Cache dieses Profils entfernt.\nDie Board-Einrichtung bleibt.',
            ),
        ):
            kill_profile(extra_dir(target))
            shutil.rmtree(extra_dir(target), ignore_errors=True)
            data["profiles"] = [
                row for row in data["profiles"] if row["slug"] != target
            ]
            if data["last_slug"] == target:
                data["last_slug"] = "default"
            save_registry(data)
        return pick_yad(load_registry(), None)
    return None


def valid_slug(data: dict, slug: str | None) -> str | None:
    if not slug:
        return None
    if slug == "guest" or slug in {row["slug"] for row in data["profiles"]}:
        return slug
    return None


def pick_profile(data: dict, timeout: int | None, fallback: bool) -> str | None:
    slug = None
    if have_gui() and gtk_available():
        slug = pick_gtk(data, timeout)
    elif have_gui() and yad_available():
        slug = pick_yad(data, timeout)
    slug = valid_slug(data, slug)
    if slug:
        return slug
    if not fallback:
        return None
    last = valid_slug(data, data.get("last_slug") or "default")
    return last or "default"


def maybe_name_default(data: dict) -> dict:
    if data.get("default_name_set"):
        return data
    if not have_gui():
        return data
    title = t("Default player", "Standardspieler")
    text = t(
        "This name is only shown in the picker.\nThe default profile keeps the current Autodarts login and cannot be deleted.",
        "Dieser Name erscheint nur in der Auswahl.\nDas Standardprofil behält das aktuelle Autodarts-Login und kann nicht gelöscht werden.",
    )
    name = None
    if gtk_available():
        name = ask_name_gtk(title, text, "")
    elif yad_available():
        name = ask_name_yad(title, text, "")
    cleaned = " ".join((name or "").split())
    if cleaned:
        err = validate_name(data, cleaned, skip_slug="default")
        if err:
            if gtk_available():
                info_gtk(title, err)
            elif yad_available():
                info_yad(title, err)
            cleaned = ""
    if cleaned:
        for row in data["profiles"]:
            if row["slug"] == "default":
                row["display_name"] = cleaned
    else:
        for row in data["profiles"]:
            if row["slug"] == "default" and not row["display_name"]:
                row["display_name"] = fallback_default_name()
    data["default_name_set"] = True
    save_registry(data)
    return data


def prepare_boot(data: dict) -> dict:
    current = boot_id()
    if data.get("boot_id") != current:
        wipe_guest()
        data["boot_id"] = current
        save_registry(data)
        try:
            session_stamp_path().unlink()
        except OSError:
            pass
    ensure_dirs(data)
    return data


def cmd_ensure_session() -> int:
    data = prepare_boot(load_registry())
    if session_stamped():
        return 0
    data = maybe_name_default(data)
    slug = pick_profile(data, 30, fallback=True) or "default"
    data = load_registry()
    data["last_slug"] = slug
    save_registry(data)
    profile_dir(slug).mkdir(parents=True, exist_ok=True)
    stamp_session()
    return 0


def cmd_active_dir() -> int:
    data = load_registry()
    slug = data.get("last_slug") or "default"
    path = profile_dir(slug)
    path.mkdir(parents=True, exist_ok=True)
    print(path)
    return 0


def cmd_switch() -> int:
    data = prepare_boot(load_registry())
    data = maybe_name_default(load_registry())
    previous = data.get("last_slug") or "default"
    slug = pick_profile(data, None, fallback=False)
    if not slug:
        return 0
    data = load_registry()
    if slug == previous:
        stamp_session()
        return 0
    kill_kiosk_chromiums()
    data["last_slug"] = slug
    save_registry(data)
    profile_dir(slug).mkdir(parents=True, exist_ok=True)
    stamp_session()
    chrome = "/usr/local/bin/autodarts-chrome"
    os.execv(chrome, [chrome])
    return 0


def cmd_seed() -> int:
    data = load_registry()
    if not registry_path().is_file():
        data = empty_registry()
    save_registry(data)
    ensure_dirs(data)
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "ensure-session":
        return cmd_ensure_session()
    if cmd == "active-dir":
        return cmd_active_dir()
    if cmd == "switch":
        return cmd_switch()
    if cmd == "seed":
        return cmd_seed()
    if cmd == "wipe-guest":
        wipe_guest()
        return 0
    print(
        "Usage: autodarts-chromium-profiles ensure-session|active-dir|switch|seed|wipe-guest",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
