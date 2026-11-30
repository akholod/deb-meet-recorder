"""Templates of regular meetings: a name, a recognition language and a project folder.
A recording made from a template is titled "<template> DD.MM.YYYY".
project None means the default project, so templates follow MEETREC_DIR when it moves."""
from projects import Projects, norm
from terms import merge, parse_terms


class Templates:
    def __init__(self, data=None, langs=None):
        """langs: allowed languages, the first is the fallback; None accepts any string."""
        self.items = []
        for t in (data if isinstance(data, list) else []):   # hand-edited config: skip junk
            if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                if not self.find(t["name"]):
                    p = t.get("project")
                    self.items.append({"name": t["name"].strip(),
                                       "lang": self._lang(t.get("lang"), langs),
                                       "project": norm(p) if isinstance(p, str) and p.strip() else None,
                                       "terms": parse_terms("\n".join(x for x in t.get("terms") or [] if isinstance(x, str)))
                                       if isinstance(t.get("terms"), list) else []})

    @staticmethod
    def _lang(lang, langs):
        if langs:
            return lang if lang in langs else langs[0]
        return lang if isinstance(lang, str) and lang else "ru"

    def find(self, name):
        key = (name or "").strip().casefold()
        return next((t for t in self.items if t["name"].casefold() == key), None) if key else None

    def add(self, name, lang, project):
        """Save a template; one with the same name (any case) is updated, not duplicated."""
        if not name.strip():
            raise ValueError("пустое имя")
        t = self.find(name)
        if t:
            t.update(lang=lang, project=project)
        else:
            t = {"name": name.strip(), "lang": lang, "project": project, "terms": []}
            self.items.append(t)
        return t

    def rename(self, old, new):
        t = self.find(old)
        if t is None:
            raise ValueError("шаблон не найден")
        if not new.strip():
            raise ValueError("пустое имя")
        other = self.find(new)
        if other and other is not t:
            raise ValueError("шаблон с таким именем уже есть")
        t["name"] = new.strip()

    def set_terms(self, name, terms):
        t = self.find(name)
        if t is None:
            raise ValueError("шаблон не найден")
        t["terms"] = parse_terms("\n".join(terms))

    def remove(self, name):
        t = self.find(name)
        self.items = [x for x in self.items if x is not t]

    def forget_default(self, old_default):
        """MEETREC_DIR moved: templates of the old default project now mean the default."""
        for t in self.items:
            if old_default and t["project"] == old_default:
                t["project"] = None

    def to_list(self):
        return [dict(t) for t in self.items]


def title_for(name, date):
    return f"{name.strip()} {date.strftime('%d.%m.%Y')}"


def project_for(template, projects):
    """(folder to switch to or None to stay, warning or None) for picking a template."""
    path = template["project"] or projects.default
    if path not in projects.paths():
        return None, f"Проект шаблона «{template['name']}» убран из списка — остаётся текущий проект"
    if not Projects.available(path):
        return None, f"Папка проекта шаблона «{template['name']}» недоступна — остаётся текущий проект"
    return path, None


def meeting_terms(meta, templates, common):
    """Dictionary for a recording: its template's terms first (the live template, or the snapshot
    taken at record time if it was renamed or deleted since), then the common terms."""
    name = meta.get("template")
    tpl = templates.find(name if isinstance(name, str) else "")
    snap = meta.get("template_terms")
    own = tpl["terms"] if tpl else ([x for x in snap if isinstance(x, str)] if isinstance(snap, list) else [])
    return merge(own, common)
