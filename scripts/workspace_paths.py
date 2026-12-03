"""Shared, fixed-schema private workspace layout; no implicit moves or writes."""
import json
from pathlib import Path, PurePosixPath

MANIFEST = "workspace.json"
LAYERS = {
    "protocol": "core/protocol", "workflows": "core/workflows",
    "orchestrator": "core/orchestrator", "prompts": "core/prompts",
    "skills": "intelligence/skills", "roles": "intelligence/roles",
    "contexts": "knowledge/contexts", "research-lab": "knowledge/research-lab",
    "benchmarks": "evaluation/benchmarks", "evaluations": "evaluation/tests",
    "calendar.json": "personal/calendar.json", "personal-os": "personal/personal-os",
    "personal-handbook": "personal/personal-handbook", "roadmaps": "personal/roadmaps",
}
MAX_MANIFEST = 4096

def parts(relative):
    raw = str(relative)
    p = PurePosixPath(raw)
    if (p.is_absolute() or not p.parts or ".." in p.parts or
            any("\\" in x or ":" in x or "\x00" in x for x in p.parts)):
        raise ValueError("Invalid workspace-relative path.")
    return p.parts

def checked(root, relative):
    path = Path(root)
    for part in parts(relative):
        path = path / part
        if path.is_symlink():
            raise ValueError("Symlinks are not supported for private workspace operations.")
    return path

def parse_manifest(data):
    if len(data) > MAX_MANIFEST:
        raise ValueError("Workspace manifest too large.")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate manifest key.")
            result[key] = value
        return result
    obj = json.loads(data, object_pairs_hook=unique)
    if (not isinstance(obj, dict) or set(obj) != {"schema", "layout"} or
            type(obj["schema"]) is not int or obj["schema"] != 1 or
            obj["layout"] not in ("legacy", "layered")):
        raise ValueError("Unsupported workspace manifest.")
    return obj["layout"]

class WorkspacePaths:
    def __init__(self, root):
        self.root = Path(root)
        manifest = checked(self.root, MANIFEST)
        if manifest.exists():
            if not manifest.is_file() or manifest.stat().st_size > MAX_MANIFEST:
                raise ValueError("Invalid workspace manifest.")
            self.layout = parse_manifest(manifest.read_bytes())
        else:
            self.layout = "legacy"

    def relative(self, name):
        p = parts(self.logical(name))
        if self.layout == "layered" and p[0] in LAYERS:
            old = checked(self.root, p[0])
            if old.exists():
                raise ValueError("Legacy path still present in layered workspace: " + p[0])
            p = parts(LAYERS[p[0]]) + p[1:]
        return PurePosixPath(*p).as_posix()

    def path(self, name):
        return checked(self.root, self.relative(name))

    def logical(self, name):
        p = parts(name)
        if self.layout == "layered":
            for logical, physical in LAYERS.items():
                prefix = parts(physical)
                if p[:len(prefix)] == prefix:
                    return PurePosixPath(logical, *p[len(prefix):]).as_posix()
        return PurePosixPath(*p).as_posix()

    def prompt_path(self, name):
        return self.path(name).relative_to(self.root).as_posix()

    def route(self, ref, project_root=None):
        scope, sep, value = ref.partition(":")
        if sep and (scope == "workspace" or
                    scope == "project" and project_root == self.root.resolve()):
            path, marker, symbol = value.partition("#")
            return scope + ":" + self.prompt_path(path) + marker + symbol
        return ref
