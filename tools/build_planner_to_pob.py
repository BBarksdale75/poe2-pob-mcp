"""Convert Path of Exile 2 Build Planner files (*.build, e.g. Mobalytics "Download Build File") into one Path of
Building (PoE2) build XML with one loadout per file: a passive tree, a skill set and an item set sharing the
loadout's title. Import the XML with the `build_import` tool (xml=...).

    host\\.venv\\Scripts\\python tools\\build_planner_to_pob.py <file.build|file.zip>... -o out.xml [--tree 1_0]

Passives: .build files name passives by PassiveSkills id ("lightning14"). The target tree's data may not carry
those ids (PoB 0.25.0's 1_0 tree has the node name as stringId), so ids are resolved through the newest tree
version whose data has real ids, by node number (the game's passive hash, the same across versions). Nodes whose
name differs between that tree and the target tree are reported: same passive slot, changed in the new tree.

Gear: uniques named in the file are equipped from PoB's unique database; rare-item hints go into the build notes.
Needs `lupa` (pip install lupa) to read PoB's Lua data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from lupa import LuaRuntime

POB_DIR = Path(os.environ.get("POB_MCP_INSTALL_DIR",
                              Path(os.environ.get("APPDATA", "")) / "Path of Building Community (PoE2)"))

# Build Planner inventory id (+ slot_x) -> PoB slot name
SLOTS = {
    "Weapon1": "Weapon 1", "Offhand1": "Weapon 2", "Weapon2": "Weapon 1 Swap", "Offhand2": "Weapon 2 Swap",
    "Weapon3": "Weapon 1 Set 3", "Offhand3": "Weapon 2 Set 3", "Helm1": "Helmet", "BodyArmour1": "Body Armour",
    "Gloves1": "Gloves", "Boots1": "Boots", "Amulet1": "Amulet", "Ring1": "Ring 1", "Ring2": "Ring 2",
    "Ring3": "Ring 3", "Belt1": "Belt",
}
MARKUP = re.compile(r"<(?:[a-z]+|rgb\([^)]*\))>\{")


def plain(text: str) -> str:
    """Build Planner markup (<b>{x}, <rgb(..)>{x}) -> plain text."""
    out, depth = [], 0
    i = 0
    while i < len(text):
        m = MARKUP.match(text, i)
        if m:
            depth += 1
            i = m.end()
        elif text[i] == "}" and depth:
            depth -= 1
            i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def slot_name(inv_id: str, slot_x: int) -> str | None:
    if inv_id == "Flask1":
        return f"Flask {slot_x + 1}"
    if inv_id == "Charm1":
        return f"Charm {slot_x + 1}"
    return SLOTS.get(inv_id)


class PobData:
    def __init__(self, tree_version: str):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.tree_version = tree_version
        self.tree = self._load(POB_DIR / "TreeData" / tree_version / "tree.lua")
        self.id_tree_version, self.ids = self._id_source()
        gems = self._load(POB_DIR / "Data" / "Gems.lua")
        self.gems = {g["gameId"]: g["name"] for _, g in gems.items() if g["gameId"]}
        self.uniques = self._uniques()

    def _load(self, path: Path):
        chunk = self.lua.eval("function(src, name) return assert((loadstring or load)(src, name))() end")
        return chunk(path.read_text(encoding="utf-8"), "@" + str(path))

    def _id_source(self):
        """Newest tree version (up to the target) whose stringIds are game ids: PassiveSkills id -> node number."""
        versions = sorted((p.name for p in (POB_DIR / "TreeData").iterdir()
                           if re.fullmatch(r"\d+_\d+", p.name) and p.name <= self.tree_version), reverse=True)
        for version in versions:
            tree = self.tree if version == self.tree_version else self._load(POB_DIR / "TreeData" / version / "tree.lua")
            ids = {}
            real = False
            for num, node in tree["nodes"].items():
                sid = node["stringId"]
                if sid:
                    ids[sid] = (int(num), node["name"])
                    real = real or sid != node["name"]
            if real:
                return version, ids
        sys.exit("no tree version in this PoB has game passive ids")

    def _uniques(self) -> dict[str, str]:
        out = {}
        for path in (POB_DIR / "Data" / "Uniques").glob("*.lua"):
            for text in re.findall(r"\[\[\n?(.*?)\]\]", path.read_text(encoding="utf-8"), re.S):
                name = text.strip().split("\n", 1)[0].strip()
                out.setdefault(name, text.strip())
        return out

    def class_of(self, ascendancy: str):
        for class_id, cls in self.tree["classes"].items():
            for asc_id, asc in (cls["ascendancies"] or {}).items():
                if asc["internalId"] == ascendancy:
                    return cls["name"], int(cls["integerId"]), asc["name"], int(asc_id)
        sys.exit(f"unknown ascendancy {ascendancy!r}")

    def start_nodes(self, class_name: str, asc_name: str) -> set[int]:
        starts = set()
        for num, node in self.tree["nodes"].items():
            classes = node["classesStart"]
            if classes and class_name in list(classes.values()):
                starts.add(int(num))
            if node["isAscendancyStart"] and node["ascendancyName"] == asc_name:
                starts.add(int(num))
        return starts

    def neighbours(self, num: int) -> set[int]:
        node = self.tree["nodes"][num]
        return {int(c["id"]) for c in (node["connections"] or {}).values()} if node else set()

    @property
    def back(self) -> dict[int, set[int]]:
        """Reverse connections (a connection is listed on one of its two nodes)."""
        if not hasattr(self, "_back"):
            self._back = {}
            for num, node in self.tree["nodes"].items():
                for c in (node["connections"] or {}).values():
                    self._back.setdefault(int(c["id"]), set()).add(int(num))
        return self._back


def read_builds(paths: list[str]) -> list[tuple[str, dict]]:
    builds = []
    for p in paths:
        if p.lower().endswith(".zip"):
            with zipfile.ZipFile(p) as z:
                for n in sorted(z.namelist()):
                    if n.endswith(".build"):
                        builds.append((n, json.loads(z.read(n).decode("utf-8"))))
        else:
            builds.append((p, json.loads(Path(p).read_text(encoding="utf-8"))))
    return builds


def title_of(file_name: str, data: dict) -> str:
    name = data.get("name") or Path(file_name).stem
    return name.split(" - ", 1)[0].strip() if " - " in name else name


def pathable(node) -> bool:
    """Whether a path may pass through this node (not a keystone, ascendancy node, class start or socket)."""
    return not (node["isKeystone"] or node["ascendancyName"] or node["classesStart"] or node["isJewelSocket"]
                or node["isOnlyImage"])


def repath(data: PobData, nodes: set[int], starts: set[int], max_cost: int | None = None
           ) -> tuple[list[int], list[int], list[int], list[tuple[int, int]]]:
    """Fit a plan made on another tree onto the target tree. Nodes still connected to the start through the plan's
    own nodes are kept. Of the cut-off nodes, the notables, keystones and jewel sockets become targets, each reached
    by the shortest path from the tree built so far (nearest target first); cut-off small passives are dropped
    unless a path uses them. With max_cost, stops once the nearest remaining target is further than that many
    points. Returns (added path nodes, dropped small nodes, targets left out, (target, points spent to reach it) in
    allocation order); `nodes` is updated in place."""
    cut = connected(data, nodes, starts)
    targets = {n for n in cut if (lambda nd: nd["isNotable"] or nd["isKeystone"] or nd["isJewelSocket"])(data.tree["nodes"][n])}
    nodes -= cut
    added: list[int] = []
    costs: list[tuple[int, int]] = []
    while targets:
        reached = nodes | starts
        prev = {n: None for n in reached}
        frontier, hit = list(reached), None
        while frontier and hit is None:
            nxt = []
            for n in frontier:
                for nb in data.neighbours(n) | data.back.get(n, set()):
                    if nb in prev:
                        continue
                    prev[nb] = n
                    if nb in targets:
                        hit = nb
                        break
                    node = data.tree["nodes"][nb]
                    if node and pathable(node):
                        nxt.append(nb)
                if hit is not None:
                    break
            frontier = nxt
        if hit is None:
            break
        path, n = [], hit
        while n is not None and n not in reached:
            path.append(n)
            n = prev[n]
        if max_cost is not None and len(path) > max_cost:
            break
        targets.discard(hit)
        nodes.update(path)
        added.extend(p for p in path if p not in cut)
        costs.append((hit, len(path)))
    dropped = sorted(n for n in cut if n not in nodes and n not in targets)
    return added, dropped, sorted(targets), costs


def connected(data: PobData, nodes: set[int], starts: set[int]) -> set[int]:
    """Allocated nodes not reachable from a start node through allocated nodes."""
    graph = {n: set() for n in nodes | starts}
    for num in list(graph):
        for nb in data.neighbours(num) | data.back.get(num, set()):
            if nb in graph:
                graph[num].add(nb)
                graph[nb].add(num)
    seen, todo = set(), [s for s in starts if s in graph]
    while todo:
        n = todo.pop()
        if n not in seen:
            seen.add(n)
            todo.extend(graph[n] - seen)
    return nodes - seen


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--tree", default="1_0")
    ap.add_argument("--level", type=int, default=90)
    ap.add_argument("--name", default=None)
    ap.add_argument("--repath", action="store_true",
                    help="reconnect passives the target tree cut off by adding the shortest bridging paths")
    ap.add_argument("--max-reconnect", type=int, default=None,
                    help="with --repath: leave out cut-off targets further than this many points")
    args = ap.parse_args()

    data = PobData(args.tree)
    builds = read_builds(args.files)
    report: dict = {"idTree": data.id_tree_version, "loadouts": []}
    specs, skill_sets, item_sets, items, notes = [], [], [], [], []
    cls = None
    for index, (file_name, build) in enumerate(builds, 1):
        title = title_of(file_name, build)
        this_cls = data.class_of(build["ascendancy"])
        cls = cls or this_cls
        lo = {"title": title, "unknownIds": [], "changed": [], "unconnected": [], "missingGems": [],
              "missingUniques": []}

        # Passives
        nodes, weapon_sets = [], {}
        for p in build.get("passives", []):
            pid = p if isinstance(p, str) else p["id"]
            hit = data.ids.get(pid)
            if not hit:
                lo["unknownIds"].append(pid)
                continue
            num, old_name = hit
            node = data.tree["nodes"][num]
            if not node:
                lo["unknownIds"].append(pid)
                continue
            if num in nodes:
                continue
            nodes.append(num)
            if node["name"] != old_name:
                lo["changed"].append({"id": pid, "node": num, "was": old_name, "now": node["name"]})
            ws = p.get("weapon_set") if isinstance(p, dict) else None
            if ws:
                weapon_sets.setdefault(int(ws), []).append(num)
        starts = data.start_nodes(this_cls[0], this_cls[2])
        if args.repath:
            planned = len(nodes)
            node_set = set(nodes)
            added, dropped, unreachable, costs = repath(data, node_set, starts, args.max_reconnect)
            ws_nodes = {n for ns in weapon_sets.values() for n in ns}
            nodes = [n for n in nodes if n in node_set] + added
            weapon_sets = {ws: [n for n in ns if n in node_set] for ws, ns in weapon_sets.items()}
            named = lambda ns: [{"node": n, "name": data.tree["nodes"][n]["name"],
                                 **({"weaponSet": True} if n in ws_nodes else {})} for n in ns]
            lo.update(planned=planned, added=named(added), dropped=named(dropped), leftOut=named(unreachable),
                      reconnected=[{"node": n, "name": data.tree["nodes"][n]["name"], "points": c} for n, c in costs])
        lo["unconnected"] = sorted(connected(data, set(nodes), starts))
        lo["passives"] = len(nodes)
        ws_xml = "".join(f'<WeaponSet{ws} nodes="{",".join(map(str, sorted(ns)))}"/>' for ws, ns in sorted(weapon_sets.items()))
        specs.append(f'<Spec title={quoteattr(title)} treeVersion="{args.tree}" classId="{this_cls[1]}" '
                     f'ascendClassId="{this_cls[3]}" secondaryAscendClassId="nil" masteryEffects="" '
                     f'nodes="{",".join(map(str, nodes))}">{ws_xml}<Sockets/></Spec>')

        # Skills
        groups = []
        for s in build.get("skills", []):
            sid = s if isinstance(s, str) else s["id"]
            supports = [] if isinstance(s, str) else [x if isinstance(x, str) else x["id"] for x in s.get("support_skills", [])]
            li = None if isinstance(s, str) else s.get("level_interval")
            gems = []
            for gid in [sid] + supports:
                name = data.gems.get(gid)
                if not name:
                    lo["missingGems"].append(gid)
                    continue
                gems.append(f'<Gem enabled="true" enableGlobal1="true" enableGlobal2="true" count="1" level="20" '
                            f'quality="0" gemId={quoteattr(gid)} nameSpec={quoteattr(name)}/>')
            if gems:
                label = f"Lvl {li[0]}+" if isinstance(li, list) else (f"Lvl {li}+" if isinstance(li, int) else "")
                groups.append(f'<Skill enabled="true" label={quoteattr(label)} mainActiveSkill="1" '
                              f'includeInFullDPS="nil" set1="true" set2="true" set3="true">{"".join(gems)}</Skill>')
        skill_sets.append(f'<SkillSet id="{index}" title={quoteattr(title)}>{"".join(groups)}</SkillSet>')

        # Gear: uniques equipped, hints into notes
        slots, hints = [], []
        for slot in build.get("inventory_slots", []):
            pob_slot = slot_name(slot["inventory_id"], int(slot.get("slot_x") or 0))
            li = slot.get("level_interval")
            when = f" (level {li[0]}+)" if isinstance(li, list) else ""
            if slot.get("unique_name"):
                text = data.uniques.get(slot["unique_name"])
                if not text or not pob_slot:
                    lo["missingUniques"].append(slot["unique_name"])
                else:
                    items.append(f'<Item id="{len(items) + 1}">Rarity: UNIQUE\n{escape(text)}</Item>')
                    slots.append(f'<Slot name={quoteattr(pob_slot)} itemId="{len(items)}"/>')
                    hints.append(f"- {pob_slot}{when}: {slot['unique_name']} (unique)")
            if slot.get("additional_text"):
                hints.append(f"- {pob_slot or slot['inventory_id']}{when}:\n  " +
                             plain(slot["additional_text"]).strip().replace("\n", "\n  "))
        item_sets.append(f'<ItemSet id="{index}" title={quoteattr(title)} weaponSet="1">{"".join(slots)}</ItemSet>')
        notes.append(f"== {title} ==\n" + "\n".join(hints))
        report["loadouts"].append(lo)

    class_name, _, asc_name, _ = cls
    first = builds[0][1]
    build_name = args.name or first.get("name", "Build Planner import")
    header = f"Imported from Build Planner files by {first.get('author') or 'unknown'}: {first.get('link') or ''}"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>'
        f'<Build level="{args.level}" characterLevelAutoMode="false" className={quoteattr(class_name)} '
        f'ascendClassName={quoteattr(asc_name)} mainSocketGroup="1" targetVersion="0_1" viewMode="TREE">'
        '<Buffs buffList="" combatList="" curseList=""/>'
        '<TimelessData devotionVariant1="1" devotionVariant2="1" searchList="" searchListFallback=""/></Build>'
        f'<Tree activeSpec="1">{"".join(specs)}</Tree>'
        f'<Skills activeSkillSet="1" defaultGemLevel="normalMaximum" defaultGemQuality="0">{"".join(skill_sets)}</Skills>'
        f'<Items activeItemSet="1">{"".join(items)}{"".join(item_sets)}</Items>'
        f'<Notes>{escape(header + chr(10) + chr(10) + (chr(10) * 2).join(notes))}</Notes>'
        # Sections PoB expects to exist when it saves the build again
        '<Config activeConfigSet="1"><ConfigSet id="1" title="Default"/></Config>'
        '<Import exportParty="false" useGeneratedItemText="true"/>'
        '<TreeView searchStr="" showStatDifferences="true" zoomLevel="3" zoomX="0" zoomY="0"/>'
        '</PathOfBuilding2>\n'
    )
    Path(args.out).write_text(xml, encoding="utf-8")
    report["name"] = build_name
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
