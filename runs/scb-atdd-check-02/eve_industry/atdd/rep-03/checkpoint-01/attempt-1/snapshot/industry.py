"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
from __future__ import annotations

import argparse
import bz2
import csv
import math
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}
SHIP_CATEGORY = "Ship"


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------

def read_csv(sde: Path, name: str) -> list[dict]:
    path = sde / name
    if path.exists():
        with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    plain = sde / name[:-4] if name.endswith(".bz2") else None
    if plain is not None and plain.exists():
        with open(plain, encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    raise FileNotFoundError(f"missing SDE file: {path}")


def to_int(value):
    if value is None:
        return None
    value = value.strip()
    if value in ("", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(Decimal(value))


def to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    value = value.strip()
    if value in ("", "None"):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def load_simple_yaml(path: Path) -> dict[str, str]:
    """Parse a flat `key: value` YAML mapping (no external dependency)."""
    result: dict[str, str] = {}
    if not path.exists():
        return result
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip()
            if line.lstrip().startswith("#"):
                continue
            if not line.strip() or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if key:
                result[key] = value
    return result


class SDE:
    def __init__(self, path: Path):
        self.path = path
        self.types: dict[int, dict] = {}
        self.names: dict[str, list[int]] = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            self.types[tid] = row
            if to_int(row.get("published")) == 1:
                self.names.setdefault(row["typeName"], []).append(tid)
        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.activity_time: dict[tuple[int, int], int] = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"])
        # blueprint -> list of (activity, product, qty); product -> list of (blueprint, activity)
        self.bp_products: dict[int, list[tuple[int, int, int]]] = {}
        self.product_bps: dict[int, list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = to_int(r["typeID"]), to_int(r["productTypeID"]), to_int(r["quantity"])
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.materials: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (to_int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"]))
            )
        self.ship_volumes = load_simple_yaml(path / "ship_volumes.yaml")

    # -- helpers -----------------------------------------------------------
    def is_published(self, tid: int) -> bool:
        row = self.types.get(tid)
        return row is not None and to_int(row.get("published")) == 1

    def name(self, tid: int) -> str:
        row = self.types.get(tid)
        return row["typeName"] if row else str(tid)

    def group_of(self, tid: int) -> dict | None:
        return self.groups.get(to_int(self.types[tid]["groupID"]))

    def category_of(self, tid: int) -> dict | None:
        group = self.group_of(tid)
        return self.categories.get(to_int(group["categoryID"])) if group else None

    def market_path(self, tid: int) -> str:
        mg = to_int(self.types[tid].get("marketGroupID"))
        parts: list[str] = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid: int) -> str:
        name = self.meta_groups.get(self.meta_types.get(tid))
        return name if name in TECH_LEVELS else "Tech I"

    def is_ship(self, tid: int) -> bool:
        cat = self.category_of(tid)
        return cat is not None and cat["categoryName"] == SHIP_CATEGORY

    def volume(self, tid: int) -> str:
        if self.is_ship(tid):
            group = self.group_of(tid)
            packaged = self.ship_volumes.get(group["groupName"]) if group else None
            dec = to_decimal(packaged)
            if dec is not None:
                return f"{dec:.2f}"
        dec = to_decimal(self.types[tid].get("volume")) or Decimal(0)
        return format_decimal(dec)

    def recipes_for_product(self, tid: int) -> list[tuple[int, int]]:
        """Return (blueprint, activity) pairs producing tid, published blueprints first."""
        options = self.product_bps.get(tid, [])
        return sorted(
            options,
            key=lambda o: (
                not self.is_published(o[0]),
                (o[0], o[1]) not in self.activity_time,
                BUILD_ACTIVITIES.index(o[1]),
                o[0],
            ),
        )

    def is_buildable(self, tid: int) -> bool:
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, []))


def format_decimal(dec: Decimal) -> str:
    text = format(dec.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------------------
# Recipe command
# ---------------------------------------------------------------------------

class RecipeError(Exception):
    pass


def resolve(sde: SDE, name: str) -> tuple[int, int, int]:
    """Resolve a product or blueprint name to (product, blueprint, activity)."""
    candidates = sorted(sde.names.get(name, []))
    if not candidates:
        raise RecipeError(f"Unknown item: {name!r}")
    # Blueprint name?
    for tid in candidates:
        for act, prod, _qty in sorted(sde.bp_products.get(tid, []), key=lambda p: (BUILD_ACTIVITIES.index(p[0]), p[1])):
            return prod, tid, act
    # Product name?
    for tid in candidates:
        options = sde.recipes_for_product(tid)
        if options:
            bp, act = options[0]
            return tid, bp, act
    raise RecipeError(f"No manufacturing or reaction recipe found for {name!r}")


def render_table(rows: list[tuple[str, str, str]]) -> list[str]:
    header = ("Item", "Quantity", "Buildable")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(3)]
    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"
    sep = "|" + "|".join(
        ":" + "-" * w + ":" if i < 2 else "-" * (w + 1) + ":" for i, w in enumerate(widths)
    ) + "|"
    return [line(header), sep] + [line(r) for r in rows]


def recipe_report(sde: SDE, name: str) -> str:
    product, blueprint, activity = resolve(sde, name)
    qty = next(
        (q for act, prod, q in sde.bp_products.get(blueprint, []) if act == activity and prod == product),
        1,
    )
    seconds = sde.activity_time.get((blueprint, activity), 0) or 0
    minutes = math.ceil(seconds / 60)
    group = sde.group_of(product)
    category = sde.category_of(product)
    mats = sde.materials.get((blueprint, activity), [])
    rows = sorted(
        (
            (sde.name(m), str(q), "Yes" if sde.is_buildable(m) else "No")
            for m, q in mats
        ),
        key=lambda r: (r[0].lower(), r[0]),
    )
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category['categoryName'] if category else 'None'} > {group['groupName'] if group else 'None'}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[activity]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry helper")
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    rp.add_argument("name", help="Exact product or blueprint typeName")
    rp.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)

    if args.command == "recipe":
        sde_path = Path(args.sde)
        if not sde_path.is_dir():
            print(f"error: SDE directory not found: {sde_path}", file=sys.stderr)
            return 1
        try:
            sde = SDE(sde_path)
            print(recipe_report(sde, args.name))
        except (RecipeError, FileNotFoundError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
