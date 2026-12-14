"""Copy explicitly listed Pixel image pairs into this runtime's private library.

Usage: automation/venv/bin/python scripts/import_pixel_images.py /path/to/pairs.json
The JSON is an array of {product, build_id, partition, original, patched} records.
Use AUTOMAT_FB_ROOT to select the desktop runtime when importing outside it.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.modules.phone_manager.pixel_images import import_pair  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    records = json.loads(args.manifest.read_text())
    for entry in records:
        row = import_pair(**entry)
        print(f"Imported {row['model']} {row['build_id']} ({row['partition']})")
    print(f"Imported {len(records)} image pairs. No phone was changed.")


if __name__ == "__main__":
    main()
