"""Export selected, hash-verified cooked Texture2D packages as PNG images."""

import hashlib
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from ashley.core.binary import FormatError
from ashley.core.files import write_json
from ashley.unreal.assets.pixels import decode_mip
from ashley.unreal.assets.texture import read_texture
from ashley.unreal.assets.zen import ZenPackage


def safe_asset_path(path: str) -> Path:
    path = path.replace("\\", "/")
    while path.startswith("../"):
        path = path[3:]
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("..", ".", "/") or ":" in part for part in parts):
        raise FormatError("Unsafe virtual asset path")
    return Path(*parts)


def _export_asset(asset, classes, output, all_mips):
    raw = asset.store.read_chunk(asset.chunk_index)
    package = ZenPackage(raw)
    exports = [
        entry
        for entry in package.exports
        if classes.get(entry.class_index) == "/Script/Engine.Texture2D"
    ]
    if not exports:
        return []
    images = []
    for entry in exports:
        texture = read_texture(package, entry, asset.payload)
        metadata = {
            "name": texture.name,
            "package": package.name,
            "class": classes[entry.class_index],
            "pixel_format": texture.pixel_format,
            "width": texture.width,
            "height": texture.height,
            "first_mip": texture.first_mip,
            "mip_count": len(texture.mips),
            "properties": texture.properties,
            "source": asset.description(),
            "chunk_sha256": hashlib.sha256(raw).hexdigest(),
            "chunk_hash_verified": True,
            "images": [],
        }
        base = safe_asset_path(asset.path).with_suffix("")
        if len(exports) > 1:
            base /= safe_asset_path(entry.name)
        for level, mip in enumerate(texture.mips if all_mips else texture.mips[:1]):
            suffix = f".mip{level}.png" if all_mips else ".png"
            relative = base.with_name(base.name + suffix)
            target = output / relative
            if not target.resolve().is_relative_to(output.resolve()) or target.is_symlink():
                raise FormatError(f"Unsafe image target: {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            image = decode_mip(mip, texture.pixel_format)
            with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
                temporary_path = Path(temporary.name)
            try:
                image.save(temporary_path, format="PNG")
                temporary_path.replace(target)
            finally:
                temporary_path.unlink(missing_ok=True)
            item = {
                "name": texture.name,
                "path": relative.as_posix(),
                "mip": level,
                "width": mip.width,
                "height": mip.height,
                "mode": image.mode,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            }
            metadata["images"].append(item)
            images.append(item)
        relative = Path("metadata") / base.with_name(base.name + ".json")
        write_json(output / relative, metadata)
        for image in images:
            if image["name"] == texture.name:
                image["metadata"] = relative.as_posix()
    return images


def export_images(catalog, output, patterns=(), all_mips=False, progress=None):
    output = Path(output)
    selected = [asset for asset in catalog.selected(patterns) if asset.path.endswith(".uasset")]
    classes = catalog.classes if selected else {}
    report = {
        "schema": "ashley.images.v1",
        "complete": False,
        "inputs": catalog.description(),
        "patterns": list(patterns),
        "assets": [],
        "images": [],
    }
    output.mkdir(parents=True, exist_ok=True)
    for index, asset in enumerate(selected, 1):
        result = {"source": asset.description(), "success": False}
        try:
            images = _export_asset(asset, classes, output, all_mips)
            result.update(success=True, images=images, skipped=not images)
            report["images"].extend(images)
        except (FormatError, OSError, ValueError) as error:
            result["error"] = str(error)
        report["assets"].append(result)
        if progress:
            progress(index, len(selected), result)
    report["complete"] = (
        bool(report["images"])
        and not report["inputs"]["errors"]
        and all(entry["success"] for entry in report["assets"])
    )
    write_json(output / "images-manifest.json", report)
    return report
