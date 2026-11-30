"""Projects: a name and a folder where that project's meetings are stored.
The default project (MEETREC_DIR or ~/Meetings) always exists and comes first."""
import os
from pathlib import Path

DEFAULT_NAME = "Встречи"


def norm(path):
    return os.path.normpath(os.path.expanduser(str(path)))


class Projects:
    def __init__(self, default_path, data=None):
        data = data if isinstance(data, dict) else {}
        self.default = norm(default_path)
        old_default = norm(data["default"]) if isinstance(data.get("default"), str) else self.default
        saved = {}
        for p in data.get("projects") or []:   # hand-edited config: skip what is not a project
            if isinstance(p, dict) and isinstance(p.get("path"), str) and p["path"].strip():
                path = norm(p["path"])
                name = p.get("name") if isinstance(p.get("name"), str) and p["name"].strip() else Path(path).name
                saved.setdefault(path, name)
        self.moved_from = old_default if old_default != self.default else None
        if self.moved_from and saved.get(old_default) == DEFAULT_NAME:
            saved[old_default] = Path(old_default).name   # MEETREC_DIR moved: keep names distinct
        self.items = [{"name": saved.pop(self.default, DEFAULT_NAME), "path": self.default}]
        self.items += [{"name": n, "path": p} for p, n in saved.items()]
        current = norm(data["current"]) if isinstance(data.get("current"), str) else None
        if current == old_default:
            current = self.default   # "the default project" follows MEETREC_DIR
        self.current = current if current in self.paths() else self.default

    def paths(self):
        return [p["path"] for p in self.items]

    def get(self, path):
        return next(p for p in self.items if p["path"] == path)

    def add(self, path, name=None):
        """Add a folder (or pick it again if it is already a project) and make it current."""
        path = norm(path)
        if path not in self.paths():
            self.items.append({"name": (name or "").strip() or Path(path).name or path, "path": path})
        self.current = path
        return self.get(path)

    def rename(self, path, name):
        if not name.strip():
            raise ValueError("пустое имя")
        self.get(path)["name"] = name.strip()

    def remove(self, path):
        """Forget the project; its folder and meetings stay on disk."""
        if path == self.default:
            raise ValueError("проект по умолчанию нельзя убрать")
        self.items = [p for p in self.items if p["path"] != path]
        if self.current == path:
            self.current = self.default

    def to_dict(self):
        return {"projects": [dict(p) for p in self.items], "current": self.current, "default": self.default}

    @staticmethod
    def available(path):
        """A folder we can list and write meetings into (an unmounted disk or a read-only
        share is not). Runs on the main thread: a hung network mount would freeze the UI."""
        return os.path.isdir(path) and os.access(path, os.R_OK | os.W_OK | os.X_OK)


def list_meetings(root):
    """Meeting folders (those with meta.json) in root, newest first; [] if root can't be read."""
    try:
        return sorted((p for p in Path(root).iterdir() if (p / "meta.json").is_file()), reverse=True)
    except OSError:
        return []


def is_meeting_dir(path):
    return (Path(path) / "meta.json").is_file()
