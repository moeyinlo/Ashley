"""Command-line entry points for local resource export."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ashley.content.default_key import DEFAULT_KEY
from ashley.content.export import export_configs
from ashley.content.images.export import export_images
from ashley.core.binary import FormatError
from ashley.installation import Installation
from ashley.unreal.assets.catalog import AssetCatalog
from ashley.unreal.containers.pak import KeyRing


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ashley", description="Export local Silver Palace assets")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("table", "Export configuration tables"),
        ("image", "Export PNG textures"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("game", type=Path, help="Directory containing SilverPalaceClient.exe")
        command.add_argument("-o", "--output", type=Path, default=Path("output"))
        command.add_argument("--pattern", action="append", help="Resource path glob, repeatable")
        command.add_argument("--oodle-library", type=Path, help="Compatible Oodle decoder library")
    args = parser.parse_args(argv)
    try:
        game = Installation.open(args.game)
        output = args.output.resolve()
        if output.is_relative_to(game.root):
            raise FormatError("Output must be outside the game installation")
        keys = KeyRing(DEFAULT_KEY)
        oodle = game.oodle(args.oodle_library)
        if args.command == "table":
            paths = game.containers(".pak")
            if not paths:
                raise FormatError("No zero-GUID Pak containers found")
            with TemporaryDirectory(prefix="ashley-") as temporary:
                report = export_configs(paths, keys, output, temporary, oodle, args.pattern)
            print(
                f"Exported {report['table_count']} tables. "
                f"Details: {output / 'tables-manifest.json'}"
            )
        else:
            paths = game.containers(".utoc")
            globals_ = [path for path in paths if path.name.casefold() == "global.utoc"]
            if not globals_:
                raise FormatError("No zero-GUID global.utoc found")
            catalog = AssetCatalog(
                [path for path in paths if path not in globals_], keys, oodle, globals_[-1]
            )
            report = export_images(catalog, output, args.pattern or ())
            print(
                f"Exported {len(report['images'])} PNGs. Details: {output / 'images-manifest.json'}"
            )
        if not report["complete"]:
            print("Export incomplete. See the manifest for details.", file=sys.stderr)
        return 0 if report["complete"] else 1
    except (OSError, ValueError) as exc:
        print(f"ashley: {exc}", file=sys.stderr)
        return 2
