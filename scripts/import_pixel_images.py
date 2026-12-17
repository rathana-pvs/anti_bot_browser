"""Copy explicitly listed Pixel image pairs into this runtime's private library.

Usage: automation/venv/bin/python scripts/import_pixel_images.py /path/to/folder-or-pairs.json
A folder is searched for images: each Magisk patch is paired with the untouched original of the
same model, build and partition, all read from the images' own footers (the Import folder button
in Phone Manager does the same). A JSON file is an array of {original, patched} records, with
optional product, build_id, partition and made_on, which must agree with the images.
Use AUTOMAT_FB_ROOT to select the desktop runtime when importing outside it.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.modules.phone_manager.pixel_images import import_folder, import_pair  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    if args.manifest.is_dir():
        result = import_folder(args.manifest.resolve())
        for row in result["imported"]:
            print(f"Imported {row['model']} {row['build_id']} ({row['partition']}) made on {', '.join(row['made_on']) or 'unknown'}")
        for item in result["skipped"]:
            print(f"Skipped {item['file']}: {item['reason']}")
        print(f"{len(result['imported'])} imported, {len(result['already'])} already saved. No phone was changed.")
        return
    records = json.loads(args.manifest.read_text())
    for entry in records:
        row = import_pair(**entry)
        print(f"Imported {row['model']} {row['build_id']} ({row['partition']})")
    print(f"Imported {len(records)} image pairs. No phone was changed.")


if __name__ == "__main__":
    main()
