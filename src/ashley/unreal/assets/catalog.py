"""Catalog named IoStore packages and resolve their bulk chunks and classes."""

import fnmatch
import hashlib
from dataclasses import dataclass
from functools import cached_property

from ashley.core.binary import FormatError
from ashley.unreal.containers.iostore import IoStore
from ashley.unreal.reflection.scriptobjects import parse_script_objects


def matches(path: str, patterns) -> bool:
    return not patterns or any(fnmatch.fnmatchcase(path.casefold(), p.casefold()) for p in patterns)


@dataclass(frozen=True)
class Asset:
    store: IoStore
    path: str
    chunk_index: int

    def description(self):
        return {
            "path": self.path,
            "container": self.store.path.name,
            "chunk_index": self.chunk_index,
            "chunk_id": self.store.chunk_ids[self.chunk_index].hex(),
            "bytes": self.store.locations[self.chunk_index][1],
        }

    def payload(self, chunk_type):
        source = self.store.chunk_ids[self.chunk_index]
        candidates = [
            i
            for i, cid in enumerate(self.store.chunk_ids)
            if cid[:8] == source[:8] and cid[8:11] == source[8:11] and cid[11] == chunk_type
        ]
        if len(candidates) != 1:
            raise FormatError(f"Expected one package bulk chunk of type {chunk_type}")
        return self.store.read_chunk(candidates[0])


class AssetCatalog:
    def __init__(self, paths, keys, oodle, global_utoc):
        self.stores, self.errors = [], []
        assets = {}
        self.global_store = IoStore(global_utoc, keys, oodle) if global_utoc else None
        for path in paths:
            try:
                store = IoStore(path, keys, oodle)
                entries = store.directory[1]
                self.stores.append(store)
                for entry in entries:
                    path_key = entry.path.replace("\\", "/").casefold()
                    assets[path_key] = Asset(store, entry.path, entry.chunk_index)
            except (FormatError, OSError, UnicodeError) as error:
                self.errors.append({"container": str(path), "error": str(error)})

        self.assets = list(assets.values())

    @cached_property
    def classes(self):
        if self.global_store is None:
            raise FormatError("Provide global.utoc/global.ucas to resolve export classes")
        result = parse_script_objects(self.global_store.script_objects())
        return {int(entry["id"], 16): entry["path"] for entry in result["objects"]}

    def selected(self, patterns=()):
        return [asset for asset in self.assets if matches(asset.path, patterns)]

    def description(self):
        return {
            "containers": [
                {
                    "name": store.path.name,
                    "version": store.version,
                    "guid": store.guid.hex(),
                    "flags": store.flags,
                    "toc_sha256": hashlib.sha256(store.data).hexdigest(),
                    "signature_verified": False,
                }
                for store in self.stores
            ],
            "errors": self.errors,
        }
