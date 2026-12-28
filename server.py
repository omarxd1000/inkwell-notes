#!/usr/bin/env python3
"""Local Markdown vault HTTP server for Inkwell Notes."""

from __future__ import annotations

import datetime
import json
import mimetypes
import os
import re
import shutil
import socket
import sys
import tempfile
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
INDEX_PATH = APP_DIR / "index.html"
DEFAULT_VAULT = Path.home() / "Notes"
DEFAULT_PORT = 8787

IGNORED_NAMES = {".git", ".obsidian", ".trash", "__pycache__", "node_modules"}
WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_\-/]+)")
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
FM_TAGS_INLINE_RE = re.compile(r"^tags\s*:\s*\[([^\]]*)\]", re.MULTILINE | re.IGNORECASE)
FM_TAGS_BLOCK_RE = re.compile(r"^tags\s*:\s*\r?\n((?:\s*-\s*[^\r\n]+\r?\n?)+)", re.MULTILINE | re.IGNORECASE)


def load_config() -> dict[str, Any]:
    default = {
        "vault": str(DEFAULT_VAULT),
        "theme": "dark",
        "fontSize": 15,
        "editorMode": "split",
        "starred": [],
        "recent": [],
        "showLineNumbers": False,
        "spellcheck": True,
    }
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                default.update(data)
        except Exception:
            pass
    vault_path = Path(default["vault"]).expanduser()
    vault_path.mkdir(parents=True, exist_ok=True)
    default["vault"] = str(vault_path.resolve())
    return default


def save_config(cfg: dict[str, Any]) -> None:
    atomic_write_text(CONFIG_PATH, json.dumps(cfg, indent=2, ensure_ascii=False))


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".inkwell_tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_vault_root() -> Path:
    cfg = load_config()
    p = Path(cfg["vault"]).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_vault_path(rel_path: str, vault: Path | None = None) -> Path:
    root = (vault or get_vault_root()).resolve()
    cleaned = rel_path.lstrip("/").replace("\\", "/")
    if not cleaned:
        return root
    target = (root / cleaned).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise PermissionError("Path escapes vault root")
    return target


def to_rel_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def build_tree(root: Path, current: Path | None = None) -> list[dict[str, Any]]:
    cur = current or root
    items: list[dict[str, Any]] = []
    try:
        entries = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return items

    for entry in entries:
        if entry.name.startswith(".") or entry.name in IGNORED_NAMES:
            continue
        rel = to_rel_posix(entry, root)
        if entry.is_dir():
            children = build_tree(root, entry)
            items.append({
                "name": entry.name,
                "path": rel,
                "type": "folder",
                "children": children,
            })
        else:
            try:
                st = entry.stat()
                size = st.st_size
                mtime = st.st_mtime
            except OSError:
                size = 0
                mtime = 0
            items.append({
                "name": entry.name,
                "path": rel,
                "type": "file",
                "ext": entry.suffix.lower(),
                "size": size,
                "mtime": mtime,
            })
    return items


def iter_markdown_files(root: Path) -> list[Path]:
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in IGNORED_NAMES)
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            p = Path(dirpath) / fname
            if p.suffix.lower() in {".md", ".markdown"}:
                result.append(p)
    return result


def extract_tags(content: str) -> list[str]:
    tags: set[str] = set()
    body = content
    fm_match = FRONTMATTER_RE.match(content)
    if fm_match:
        fm = fm_match.group(1)
        body = content[fm_match.end():]
        m_inline = FM_TAGS_INLINE_RE.search(fm)
        if m_inline:
            for raw in m_inline.group(1).split(","):
                t = raw.strip().strip("'\"").lstrip("#")
                if t:
                    tags.add(t)
        m_block = FM_TAGS_BLOCK_RE.search(fm)
        if m_block:
            for line in m_block.group(1).splitlines():
                t = re.sub(r"^\s*-\s*", "", line).strip().strip("'\"").lstrip("#")
                if t:
                    tags.add(t)
    # Strip fenced code blocks and inline code before scanning body tags
    stripped = re.sub(r"```.*?```", "", body, flags=re.DOTALL)
    stripped = re.sub(r"`[^`\n]+`", "", stripped)
    # Avoid matching markdown headings like "# Title" (space after #)
    for m in TAG_RE.finditer(stripped):
        t = m.group(1).strip().rstrip(".,;:!?)")
        if t and not re.match(r"^[0-9a-fA-F]{3,8}$", t):
            tags.add(t)
    return sorted(tags)


def extract_wikilinks(content: str) -> list[str]:
    stripped = re.sub(r"```.*?```", "", content, flags=re.DOTALL)
    stripped = re.sub(r"`[^`\n]+`", "", stripped)
    seen: list[str] = []
    seen_set: set[str] = set()
    for m in WIKILINK_RE.finditer(stripped):
        target = m.group(1).strip()
        if target and target.lower() not in seen_set:
            seen_set.add(target.lower())
            seen.append(target)
    return seen


def resolve_wikilink(target: str, notes_map: dict[str, str]) -> str | None:
    key = target.strip().replace("\\", "/").lower()
    if key in notes_map:
        return notes_map[key]
    if f"{key}.md" in notes_map:
        return notes_map[f"{key}.md"]
    base = Path(key).name
    if base in notes_map:
        return notes_map[base]
    if f"{base}.md" in notes_map:
        return notes_map[f"{base}.md"]
    return None


def compute_meta(root: Path) -> dict[str, Any]:
    files = iter_markdown_files(root)
    notes: list[dict[str, Any]] = []
    notes_map: dict[str, str] = {}
    contents: dict[str, str] = {}
    tags_index: dict[str, list[str]] = {}

    for f in files:
        rel = to_rel_posix(f, root)
        stem = f.stem
        notes_map[rel.lower()] = rel
        notes_map[f.name.lower()] = rel
        notes_map.setdefault(stem.lower(), rel)
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
            mtime = f.stat().st_mtime
        except OSError:
            continue
        contents[rel] = text
        file_tags = extract_tags(text)
        links = extract_wikilinks(text)
        for t in file_tags:
            tags_index.setdefault(t, []).append(rel)
        notes.append({
            "path": rel,
            "name": stem,
            "tags": file_tags,
            "links": links,
            "mtime": mtime,
            "words": len(text.split()),
        })

    backlinks: dict[str, list[dict[str, str]]] = {n["path"]: [] for n in notes}
    edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()

    for n in notes:
        src = n["path"]
        text = contents.get(src, "")
        for target in n["links"]:
            dest = resolve_wikilink(target, notes_map)
            if dest and dest != src:
                pair = (src, dest)
                if pair not in seen_edges:
                    seen_edges.add(pair)
                    edges.append({"source": src, "target": dest})
                snippet = ""
                for line in text.splitlines():
                    if f"[[{target}" in line:
                        snippet = line.strip()[:140]
                        break
                backlinks.setdefault(dest, []).append({
                    "source": src,
                    "name": Path(src).stem,
                    "snippet": snippet,
                })

    return {
        "notes": notes,
        "tags": {k: sorted(set(v)) for k, v in sorted(tags_index.items())},
        "backlinks": backlinks,
        "edges": edges,
    }


def search_vault(root: Path, query: str) -> list[dict[str, Any]]:
    q = query.strip().lower()
    if not q:
        return []
    results: list[dict[str, Any]] = []
    for f in iter_markdown_files(root):
        rel = to_rel_posix(f, root)
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title_match = q in rel.lower()
        matches: list[dict[str, Any]] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            if q in line.lower():
                matches.append({"line": idx, "text": line.strip()[:180]})
                if len(matches) >= 5:
                    break
        if title_match or matches:
            results.append({
                "path": rel,
                "name": f.stem,
                "titleMatch": title_match,
                "matches": matches,
            })
    results.sort(key=lambda r: (not r["titleMatch"], -len(r["matches"]), r["name"].lower()))
    return results[:80]


def ensure_unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    for i in range(1, 500):
        cand = parent / f"{stem} {i}{suffix}"
        if not cand.exists():
            return cand
    return path


class InkwellHandler(BaseHTTPRequestHandler):
    server_version = "InkwellNotes/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return  # quiet console

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, message: str, status: int = 400) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if route in {"/", "/index.html"}:
            try:
                content = INDEX_PATH.read_bytes()
            except OSError as exc:
                self._send_error(f"Missing index.html: {exc}", 500)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)
            return

        if route == "/api/health":
            self._send_json({"ok": True, "vault": str(get_vault_root())})
            return

        if route == "/api/config":
            self._send_json(load_config())
            return

        if route == "/api/tree":
            root = get_vault_root()
            self._send_json({"vault": str(root), "name": root.name, "tree": build_tree(root)})
            return

        if route == "/api/note":
            rel = qs.get("path", [""])[0]
            if not rel:
                self._send_error("Missing path", 400)
                return
            try:
                target = safe_vault_path(rel)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            if not target.exists() or not target.is_file():
                self._send_error("Note not found", 404)
                return
            try:
                content = target.read_text(encoding="utf-8", errors="replace")
                st = target.stat()
            except OSError as exc:
                self._send_error(str(exc), 500)
                return
            self._send_json({
                "path": to_rel_posix(target, get_vault_root()),
                "name": target.name,
                "content": content,
                "mtime": st.st_mtime,
                "size": st.st_size,
            })
            return

        if route == "/api/search":
            q = qs.get("q", [""])[0]
            self._send_json({"query": q, "results": search_vault(get_vault_root(), q)})
            return

        if route == "/api/meta":
            self._send_json(compute_meta(get_vault_root()))
            return

        if route == "/api/daily":
            root = get_vault_root()
            today = datetime.date.today().isoformat()
            daily_path = root / "Daily" / f"{today}.md"
            created = False
            if not daily_path.exists():
                template = (
                    f"---\ndate: {today}\ntags: [daily]\n---\n\n"
                    f"# {today}\n\n"
                    f"## Tasks\n- [ ] \n\n"
                    f"## Notes\n\n"
                )
                atomic_write_text(daily_path, template)
                created = True
            self._send_json({
                "path": to_rel_posix(daily_path, root),
                "created": created,
                "content": daily_path.read_text(encoding="utf-8", errors="replace"),
            })
            return

        if route == "/api/asset":
            rel = qs.get("path", [""])[0]
            if not rel:
                self._send_error("Missing path", 400)
                return
            try:
                target = safe_vault_path(rel)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            if not target.exists() or not target.is_file():
                # Fallback: search by filename inside vault (Obsidian ![[image.png]] style)
                root = get_vault_root()
                found = None
                for dp, dns, fns in os.walk(root):
                    dns[:] = [d for d in dns if not d.startswith(".") and d not in IGNORED_NAMES]
                    if Path(rel).name in fns:
                        found = Path(dp) / Path(rel).name
                        break
                if found is None:
                    self._send_error("Asset not found", 404)
                    return
                target = found
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        self._send_error("Not found", 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        route = parsed.path
        try:
            body = self._read_json()
        except Exception:
            self._send_error("Invalid JSON body", 400)
            return

        if route == "/api/config":
            cfg = load_config()
            if "vault" in body and body["vault"]:
                vp = Path(str(body["vault"])).expanduser().resolve()
                vp.mkdir(parents=True, exist_ok=True)
                cfg["vault"] = str(vp)
            for key in ("theme", "fontSize", "editorMode", "starred", "recent", "showLineNumbers", "spellcheck"):
                if key in body:
                    cfg[key] = body[key]
            save_config(cfg)
            self._send_json(cfg)
            return

        if route == "/api/note":
            rel = str(body.get("path", "")).strip()
            content = body.get("content", "")
            if not rel:
                self._send_error("Missing path", 400)
                return
            try:
                target = safe_vault_path(rel)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            try:
                atomic_write_text(target, str(content))
                st = target.stat()
            except OSError as exc:
                self._send_error(str(exc), 500)
                return
            self._send_json({
                "ok": True,
                "path": to_rel_posix(target, get_vault_root()),
                "mtime": st.st_mtime,
                "size": st.st_size,
            })
            return

        if route == "/api/create":
            kind = str(body.get("type", "note"))
            rel = str(body.get("path", "")).strip()
            if not rel:
                self._send_error("Missing path", 400)
                return
            if kind == "note" and not rel.lower().endswith((".md", ".markdown", ".txt")):
                rel += ".md"
            try:
                target = safe_vault_path(rel)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            target = ensure_unique_path(target)
            try:
                if kind == "folder":
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    default_content = body.get("content")
                    if default_content is None:
                        default_content = f"# {target.stem}\n\n"
                    atomic_write_text(target, str(default_content))
            except OSError as exc:
                self._send_error(str(exc), 500)
                return
            self._send_json({
                "ok": True,
                "type": kind,
                "path": to_rel_posix(target, get_vault_root()),
                "name": target.name,
            })
            return

        if route == "/api/rename":
            old_rel = str(body.get("oldPath", "")).strip()
            new_rel = str(body.get("newPath", "")).strip()
            if not old_rel or not new_rel:
                self._send_error("Missing oldPath or newPath", 400)
                return
            try:
                src = safe_vault_path(old_rel)
                dst = safe_vault_path(new_rel)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            if not src.exists():
                self._send_error("Source not found", 404)
                return
            if dst.exists() and src.resolve() != dst.resolve():
                self._send_error("Destination already exists", 409)
                return
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
            except OSError as exc:
                self._send_error(str(exc), 500)
                return
            self._send_json({
                "ok": True,
                "oldPath": old_rel,
                "newPath": to_rel_posix(dst, get_vault_root()),
            })
            return

        if route == "/api/delete":
            rel = str(body.get("path", "")).strip()
            permanent = bool(body.get("permanent", False))
            if not rel:
                self._send_error("Missing path", 400)
                return
            root = get_vault_root()
            try:
                target = safe_vault_path(rel, root)
            except PermissionError:
                self._send_error("Forbidden path", 403)
                return
            if not target.exists():
                self._send_error("Not found", 404)
                return
            if target.resolve() == root.resolve():
                self._send_error("Cannot delete vault root", 403)
                return
            try:
                if permanent:
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                else:
                    trash_dir = root / ".trash"
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    dest = trash_dir / f"{stamp}_{target.name}"
                    shutil.move(str(target), str(dest))
            except OSError as exc:
                self._send_error(str(exc), 500)
                return
            self._send_json({"ok": True, "deleted": rel, "trashed": not permanent})
            return

        self._send_error("Not found", 404)


def pick_port(preferred: int = DEFAULT_PORT) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> int:
    port = DEFAULT_PORT
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
    port = pick_port(port)
    server = ThreadingHTTPServer(("127.0.0.1", port), InkwellHandler)
    print(f"INKWELL_URL=http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
