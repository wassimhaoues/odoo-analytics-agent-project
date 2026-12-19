"""Write generator/catalog.json from the store catalog (plan 0002 §7, P11). Never edit by hand.

    python3 pipeline/generator/build_catalog.py           # rewrite
    python3 pipeline/generator/build_catalog.py --check   # exit 1 if stale (CI)

One entry per product: its theme SKU (template code, tracking-contract.md) and a product
path. The path is /shop/<slug of the name>: Odoo adds its record id, unknown outside the DB.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "addons" / "vela_tech_catalog" / "data" / "catalog"
TARGET = Path(__file__).with_name("catalog.json")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def theme_sku(product):
    """The code the shop sends: a product with only one variant is known by the variant's code."""
    variants = product.get("variants")
    only_one = variants and math.prod(len(variant["values"]) for variant in variants) == 1
    return f"{product['sku']}-1" if only_one else product["sku"]


def build():
    products = []
    for path in sorted(SOURCE.glob("*.json")):
        if path.name.startswith("_") or path.name == "crosssell.json":
            continue
        for sub in json.loads(path.read_text())["subcategories"]:
            for product in sub["products"]:
                products.append({"sku": theme_sku(product), "path": f"/shop/{slug(product['name'])}"})
    products.sort(key=lambda p: p["sku"])
    return json.dumps({"source": "addons/vela_tech_catalog/data/catalog", "products": products},
                      indent=1) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = build()
    if args.check:
        if not TARGET.exists() or TARGET.read_text() != text:
            print("pipeline/generator/catalog.json is stale: run "
                  "python3 pipeline/generator/build_catalog.py", file=sys.stderr)
            return 1
        return 0
    TARGET.write_text(text)
    print(f"wrote {TARGET.relative_to(ROOT)}: {text.count('sku')} products")
    return 0


if __name__ == "__main__":
    sys.exit(main())
