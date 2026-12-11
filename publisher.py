"""Prepare explicitly mapped inputs, then reconcile dedicated Craft blocks."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

IMAGE = ("structurizr/structurizr@sha256:"
         "c89b54231c42da90484e6bf4e398f36a40123cb4b12c9d5f09c27eef3dc9644c")
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}")
PNG = b"\x89PNG\r\n\x1a\n"


class SyncError(Exception):
    pass


def check(condition, message):
    if not condition:
        raise SyncError(message)


def source(root, name, suffix):
    check(isinstance(name, str), "expected a relative file path")
    path = Path(name)
    check(not path.is_absolute() and all(not p.startswith(".") for p in path.parts)
          and path.suffix == suffix, "unsupported source path or extension")
    full = root / path
    check(full.resolve() == full and full.is_file(), "source missing or symlinked")
    check(full.stat().st_size <= 1024 * 1024, "source exceeds 1 MiB")
    return full.read_text(encoding="utf-8")


def render(dsl, view):
    check(not re.search(r"(?im)^\s*!|\bworkspace\s+extends\b", dsl),
          "only standalone DSL without directives or workspace extension is supported")
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        (work / "workspace.dsl").write_text(dsl, encoding="utf-8")
        # Mount only the selected DSL and disposable output, never the checkout.
        command = ["docker", "run", "--rm", "--network=none", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=512",
                   "--memory=4g", "--user", f"{os.getuid()}:{os.getgid()}",
                   "-e", "HOME=/tmp", "-v", f"{work}:/usr/local/structurizr",
                   IMAGE, "export", "-workspace", "workspace.dsl", "-output", "out"]

        def export(fmt):
            subprocess.run([*command, "-format", fmt], check=True, timeout=450,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        export("json")
        model = work / "out" / "workspace.json"
        check(not model.parent.is_symlink() and not model.is_symlink() and model.is_file(),
              "compiled workspace JSON missing")
        views = json.loads(model.read_text(encoding="utf-8"))["views"]
        keys = {v["key"] for group, entries in views.items() if group.endswith("Views")
                for v in entries}
        check(view in keys, "requested view is absent from the compiled workspace")
        check(not (view.endswith("-key") and view[:-4] in keys),
              "requested view filename collides with another view's legend")
        export("png")
        path = work / "out" / (view + ".png")
        check(not path.parent.is_symlink() and not path.is_symlink() and path.is_file(),
              "requested view PNG missing from Structurizr export")
        check(0 < path.stat().st_size <= 10 * 1024 * 1024, "render exceeds 10 MiB")
        data = path.read_bytes()
        check(data.startswith(PNG), "renderer returned invalid PNG")
        other_pngs = sum(1 for other in path.parent.glob("*.png") if other != path)
        return data, other_pngs


def prepare(root, manifest, stage):
    config = json.loads(source(root, manifest, ".json"))
    check(isinstance(config, dict) and set(config) == {"entries"}
          and isinstance(config["entries"], list) and 0 < len(config["entries"]) <= 50,
          "manifest must contain 1–50 entries")
    stage.mkdir(mode=0o700, parents=False, exist_ok=False)
    plan = {}
    selected_md = set()
    for index, row in enumerate(config["entries"], 1):
        try:
            check(isinstance(row, dict) and set(row) in (
                {"key", "markdown"}, {"key", "markdown", "workspace", "view"}),
                "expected key and markdown, optionally workspace and view")
            key = row["key"]
            check(isinstance(key, str) and KEY.fullmatch(key) and key not in plan,
                  "invalid or duplicate entry key")
            body = source(root, row["markdown"], ".md")
            check(body.strip(), "empty Markdown")
            selected_md.add(root / row["markdown"])
            item = {"markdown": body}
            if "workspace" in row:
                check(isinstance(row["view"], str) and KEY.fullmatch(row["view"]),
                      "invalid view key")
                dsl = source(root, row["workspace"], ".dsl")
                data, other_pngs = render(dsl, row["view"])
                print(f"Entry {index}: selected one view; omitted {other_pngs} other PNGs (views or legends) from this export.")
                # Exported metadata can vary between runs. Identify the rendering inputs.
                identity = json.dumps([IMAGE, row["view"], dsl]).encode()
                digest = hashlib.sha256(identity).hexdigest()
                (stage / (digest + ".png")).write_bytes(data)
                item["image"] = digest
            plan[key] = item
        except (SyncError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
            detail = str(exc) if isinstance(exc, SyncError) else "cannot read input or render view"
            raise SyncError(f"entry {index}: {detail}") from None
    (stage / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    images = sum("image" in item for item in plan.values())
    print(f"Prepared {len(plan)} Markdown blocks and {images} view PNGs. Only mapped inputs are covered.")
    candidates = {root / "README.md"} if (root / "README.md").is_file() else set()
    docs = root / "docs"
    if docs.is_dir() and not docs.is_symlink():
        candidates.update(p for p in docs.rglob("*.md") if p.is_file() and not p.is_symlink())
    print(f"Coverage: {len(candidates - selected_md)} README/docs Markdown files outside the allowlist.")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Craft:
    def __init__(self, url, token=None):
        check(isinstance(url, str) and re.fullmatch(
            r"https://connect\.craft\.do/links?/[A-Za-z0-9_-]+/api/v1", url),
            "invalid Selected Documents connection URL")
        self.url = url
        self.headers = {"Accept": "application/json"}
        if token:
            self.headers["Authorization"] = "Bearer " + token
        self.http = build_opener(NoRedirect())

    def request(self, method, path, *, query=None, body=None):
        url = self.url + path
        if query:
            url += "?" + urlencode(query)
        headers = dict(self.headers)
        if isinstance(body, bytes):
            headers["Content-Type"] = "image/png"
        elif body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        req = Request(url, data=body, headers=headers, method=method)
        try:
            with self.http.open(req, timeout=45) as response:
                return json.load(response)
        except HTTPError as exc:
            raise SyncError(f"Craft {method} {path} returned HTTP {exc.code}; inspect target before retry") from None
        except (URLError, OSError, ValueError):
            raise SyncError(f"Craft {method} {path} response unavailable; inspect target before retry") from None


def children(api, page):
    result = api.request("GET", "/blocks", query={"id": page, "maxDepth": 1})
    check(result.get("id") == page and result.get("type") == "page"
          and isinstance(result.get("content"), list), "expected the configured Craft page and children")
    return result["content"]


def returned_item(response):
    items = response.get("items")
    check(isinstance(items, list) and len(items) == 1 and items[0].get("id"),
          "Craft returned an unexpected block response")
    return items[0]


def inspect_target(api, target, item):
    blocks = children(api, target["page"])
    owned = [b for b in blocks if b.get("id") == target["block"] and b.get("type") == "text"]
    check(len(owned) == 1 and isinstance(owned[0].get("markdown"), str),
          "managed text block missing, moved or converted to another type")
    state = {"current": owned[0]["markdown"]}
    if "image" in item:
        title = "Diagram " + item["image"]
        revisions = [b for b in blocks if b.get("type") == "page" and
                     (b.get("title", {}).get("value") == title or b.get("markdown") == title)]
        check(len(revisions) <= 1, "ambiguous diagram revision pages")
        state["title"] = title
        if revisions:
            state["revision"] = revisions[0]["id"]
            contents = children(api, state["revision"])
            check(not contents or (len(contents) == 1 and contents[0].get("type") == "image"),
                  "unexpected contents in managed revision page")
            state["uploaded"] = bool(contents)
    return state


def reconcile(api, plan, targets, stage):
    check(isinstance(targets, dict) and set(plan) == set(targets),
          "target keys must match the manifest exactly")
    ids = set()
    states = {}
    # Validate every mapping before the first write.
    for index, (key, target) in enumerate(targets.items(), 1):
        check(isinstance(target, dict) and set(target) == {"page", "block"}
              and all(isinstance(v, str) and KEY.fullmatch(v) for v in target.values())
              and target["page"] != target["block"] and not ids.intersection(target.values()),
              f"target {index}: expected unique page and owned text block IDs")
        ids.update(target.values())
        try:
            states[key] = inspect_target(api, target, plan[key])
        except SyncError as exc:
            raise SyncError(f"target for manifest entry {list(plan).index(key)+1}: {exc}") from None
    changed = 0
    for key, item in plan.items():
        target, state = targets[key], states[key]
        markdown = item["markdown"]
        if "image" in item:
            revision = state.get("revision")
            if not revision:
                new = api.request("POST", "/blocks", body={
                    "blocks": [{"type": "page", "markdown": state["title"]}],
                    "position": {"position": "end", "pageId": target["page"]}})
                revision = returned_item(new)["id"]
            check(isinstance(revision, str) and KEY.fullmatch(revision), "invalid revision ID")
            if not state.get("uploaded"):
                data = (stage / (item["image"] + ".png")).read_bytes()
                upload = api.request("POST", "/upload", body=data,
                                     query={"position": "end", "pageId": revision})
                check(upload.get("blockId"), "Craft did not acknowledge the image upload")
            markdown = markdown.rstrip("\n") + f"\n\n[Current diagram](block://{revision})"
        if state["current"].rstrip("\n") != markdown.rstrip("\n"):
            result = api.request("PUT", "/blocks", body={
                "blocks": [{"id": target["block"], "markdown": markdown}]})
            block = returned_item(result)
            check(block["id"] == target["block"] and isinstance(block.get("markdown"), str)
                  and block["markdown"].rstrip("\n") == markdown.rstrip("\n"),
                  "Craft returned different Markdown; inspect formatting before retry")
            changed += 1
    print(f"Updated {changed} of {len(plan)} managed text blocks.")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="cmd", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--root", type=Path, required=True)
    prep.add_argument("--manifest", default="craft-sync.json")
    for command in (prep, commands.add_parser("apply")):
        command.add_argument("--stage", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "prepare":
        prepare(args.root.resolve(), args.manifest, args.stage)
    else:
        config = json.loads(os.environ.get("CRAFT_CONNECTION") or "{}")
        check(isinstance(config, dict) and {"url", "targets"} <= set(config)
              and set(config) <= {"url", "targets", "token"}, "invalid connection secret")
        api = Craft(config["url"], config.get("token"))
        plan = json.loads((args.stage / "plan.json").read_text(encoding="utf-8"))
        reconcile(api, plan, config["targets"], args.stage)


if __name__ == "__main__":
    try:
        main()
    except SyncError as error:
        sys.exit(str(error))
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        sys.exit("Invalid configuration, staged data, or Craft response.")
