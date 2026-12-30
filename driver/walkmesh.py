"""Plan on installed Odyssey walkable surfaces. No interaction with the game."""
from __future__ import annotations

import heapq
import math
import re
from functools import lru_cache
from pathlib import Path

from core.paths import ensure_pykotor_path


class RouteBlocked(ValueError):
    """Known geometry could not certify a route. Do not retry a straight line."""


@lru_cache(maxsize=1)
def _resources(root):
    ensure_pykotor_path()
    from pykotor.extract.chitin import Chitin
    return {(r.resname().lower(), r.restype().extension): r
            for r in Chitin(root / "chitin.key") if r.restype().extension in ("wok", "lyt")}


@lru_cache(maxsize=3)
def load(root: Path, module: str, rooms=()):
    """Prefer override and module resources to the archives. WOK vertices are in world space."""
    if not re.fullmatch(r"[a-z0-9_]{1,16}", module) or not (root / "chitin.key").is_file():
        return None
    ensure_pykotor_path()
    from pykotor.resource.formats.bwm import read_bwm
    from pykotor.resource.formats.erf import read_erf
    from pykotor.resource.formats.lyt import read_lyt
    from shapely import Polygon, union_all

    mod = root / "Modules" / (module + ".mod")
    packed = {(str(r.resref).lower(), r.restype.extension): r.data for r in read_erf(mod)
              if r.restype.extension in ("wok", "lyt")} if mod.is_file() else {}

    def get(name, ext):
        name = name.lower()
        if not re.fullmatch(r"[a-z0-9_]{1,32}", name):
            return None
        override = root / "Override" / f"{name}.{ext}"
        if override.is_file():
            return override.read_bytes()
        if (name, ext) in packed:
            return packed[name, ext]
        resource = _resources(root).get((name, ext))
        return resource.data() if resource else None

    # The same layout can appear under several modules (005EBO uses 003EBO).
    if not rooms:
        layout = get(module, "lyt")
        if not layout:
            return None
        rooms = tuple(room.model for room in read_lyt(layout).rooms)
    faces = []
    for room in rooms:
        blob = get(room, "wok")
        if not blob:
            continue
        for face in read_bwm(blob).walkable_faces():
            poly = Polygon([(v.x, v.y) for v in (face.v1, face.v2, face.v3)])
            if poly.area > 1e-8:
                faces.append(poly)
    if not faces:
        return None
    # Close sub-centimetre seams between room meshes, never a doorway or a wall.
    return Surface(union_all(faces).buffer(.005).buffer(-.005))


class Surface:
    def __init__(self, floor):
        from shapely import prepare
        self.floor = floor
        prepare(floor)
        self.insets = {}
        for margin in (.52, .32, .16):
            region = floor.buffer(-margin, quad_segs=4)
            prepare(region)
            self.insets[margin] = region

    @staticmethod
    def _covers(region, a, b):
        from shapely import LineString, Point
        return region.covers(Point(a) if a == b else LineString((a, b)))

    def visible(self, a, b, margin=0.0):
        return self._covers(self.insets[margin] if margin else self.floor, a, b)

    def approach_ok(self, a, b):
        """Reject an arrival through a wall. Allow objects set just behind a wall edge."""
        from shapely import Point, LineString
        from shapely.ops import nearest_points
        if self.visible(a, b):
            return True
        point = Point(b)
        if self.floor.covers(point):
            return False
        edge = nearest_points(self.floor, point)[0]
        return self.floor.buffer(.02).covers(LineString((a, edge.coords[0])))

    def plan(self, start, goal, stop_dist=2.2):
        from shapely import Point, LineString, get_parts
        from shapely.ops import nearest_points
        if not all(math.isfinite(v) for v in (*start, *goal, stop_dist)):
            raise RouteBlocked("Coordonnées non finies")
        if self.floor.distance(Point(start)) > .025:
            raise RouteBlocked("Position hors du sol praticable du module")
        if math.dist(start, goal) <= stop_dist and self.approach_ok(start, goal):
            return [start], 0.
        for margin, safe in self.insets.items():
            if safe.is_empty:
                continue
            a, b = [tuple(nearest_points(safe, Point(pt))[0].coords[0]) for pt in (start, goal)]
            if math.dist(start, a) > margin * 2 + .08 or math.dist(b, goal) > stop_dist:
                continue
            if a != start and not self.floor.buffer(.025).covers(LineString([start, a])):
                continue
            if not self.approach_ok(b, goal):
                continue
            # A projected point on a floating-point boundary may miss covers() by a few ulps.
            region = next((piece for piece in get_parts(safe) if piece.distance(Point(a)) < 1e-6), None)
            if region is None or region.distance(Point(b)) >= 1e-6:
                continue
            region = region.buffer(1e-6)
            if self._covers(region, a, b):
                path = [b]
            else:
                path = self._find(region, a, b, .32 if margin >= .32 else .20)
            if path:
                if math.dist(start, a) > .02:
                    path.insert(0, a)
                return path, margin
        raise RouteBlocked("Aucun chemin WOK continu jusqu’à la portée d’interaction")

    @classmethod
    def _find(cls, region, start, end, step):
        """Bounded eight-neighbour A*. Validate the edges too, including diagonals."""
        from shapely import prepare
        prepare(region)

        def xy(node):
            return start[0] + node[0] * step, start[1] + node[1] * step

        origin = (0, 0)
        costs, parent = {origin: 0.}, {}
        queue = [(math.dist(start, end), 0., origin)]
        while queue and len(costs) < 45000:
            _, cost, node = heapq.heappop(queue)
            if cost > costs[node]:
                continue
            a = xy(node)
            if math.dist(a, end) <= 2 * step and cls._covers(region, a, end):
                path = [end]
                while node != origin:
                    path.append(xy(node))
                    node = parent[node]
                # Drop redundant vertices only with certified line of sight.
                simple, anchor = [], start
                for i in range(len(path) - 1, -1, -1):
                    if i == 0 or not cls._covers(region, anchor, path[i - 1]):
                        simple.append(path[i])
                        anchor = path[i]
                return simple
            for dx, dy in ((1,0), (-1,0), (0,1), (0,-1), (1,1), (1,-1), (-1,1), (-1,-1)):
                nxt = (node[0] + dx, node[1] + dy)
                new_cost = cost + step * math.hypot(dx, dy)
                if new_cost >= costs.get(nxt, math.inf) - 1e-8:
                    continue
                b = xy(nxt)
                if cls._covers(region, a, b):
                    costs[nxt] = new_cost
                    parent[nxt] = node
                    heapq.heappush(queue, (new_cost + math.dist(b, end), new_cost, nxt))
        return []
