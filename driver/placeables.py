"""Join dynamic placeables to their static templates without equating unrelated neighbours."""
import math
import re
from functools import lru_cache


@lru_cache(maxsize=4)
def index(root, module):
    if not re.fullmatch(r"[a-z0-9_]{1,16}", module):
        return [], {}
    from core.paths import ensure_pykotor_path
    ensure_pykotor_path()
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.gff import read_gff
    from pykotor.resource.formats.rim import read_rim

    placed, templates = [], {}
    for suffix in (".rim", "_s.rim", ".mod"):
        path = root / "Modules" / (module + suffix)
        if not path.is_file():
            continue
        for r in (read_erf(path) if suffix == ".mod" else read_rim(path)):
            if r.restype.extension == "git":
                area = read_gff(r.data).root
                if area.exists("Placeable List"):
                    placed = [(str(p.acquire("TemplateResRef", "")).lower(),
                               tuple(float(p.acquire(axis, 0.)) for axis in "XYZ"))
                              for p in area.get_list("Placeable List")]
            elif r.restype.extension == "utp":
                templates[str(r.resref).lower()] = read_gff(r.data).root
    for ref, _ in placed:
        if not re.fullmatch(r"[a-z0-9_]{1,32}", ref):
            continue
        override = root / "Override" / (ref + ".utp")
        if override.is_file():
            templates[ref] = read_gff(override).root
    return placed, templates


def identify(p, placed, templates):
    """Saved GIT often lacks TemplateResRef. Require a unique location AND the same UTP tag."""
    tag = str(p.acquire("Tag", "")).strip().lower()
    ref = str(p.acquire("TemplateResRef", "")).strip().lower()
    if tag and not ref:
        xyz = tuple(float(p.acquire(axis, 0.)) for axis in "XYZ")
        matches = [key for key, pos in placed if math.dist(xyz, pos) <= .12 and key in templates
                   and str(templates[key].acquire("Tag", "")).strip().lower() == tag]
        if len(matches) == 1:
            ref = matches[0]
    template = templates.get(ref)

    def field(name, default):
        fallback = template.acquire(name, default) if template is not None else default
        return p.acquire(name, fallback)

    return dict(tag=tag or str(field("Tag", "")).strip().lower() or ref,
                template=ref, conversation=str(field("Conversation", "")).strip().lower(),
                on_used=str(field("OnUsed", "")).strip().lower(),
                useable=bool(field("Useable", 0)), inventory=bool(field("HasInventory", 0)))
