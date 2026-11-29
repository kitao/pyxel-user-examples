"""Collect gallery apps without executing downloaded code or publishing it."""

import argparse
import ast
import base64
import hashlib
import io
import json
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

import yaml
from catalog import ROOT_DIR, CatalogLoader, load_entries

MARKER = ".pyxapp_startup_script"
MAX_DOWNLOAD = 40 * 1024 * 1024
MAX_EXPANDED = 200 * 1024 * 1024
RESOURCE_SUFFIXES = {
    ".pyxres",
    ".png",
    ".jpg",
    ".jpeg",
    ".wav",
    ".mp3",
    ".ogg",
    ".json",
    ".csv",
    ".tmx",
    ".txt",
    ".bdf",
    ".ttf",
}
_cache = {}
_cache_lock = threading.Lock()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def public_url(url):
    """Only unauthenticated public URLs belong in the archive's provenance."""
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or any(c.isspace() for c in url)
    ):
        raise ValueError("not an unauthenticated HTTP(S) URL")
    if any(
        re.search(
            r"token|secret|signature|credential|password|^key$|^sig$",
            key,
            re.IGNORECASE,
        )
        for key in parse_qs(parts.query)
    ):
        raise ValueError("URL contains authentication parameters")
    return url


def fetch(url):
    public_url(url)
    with _cache_lock:
        cached = _cache.get(url)
    if cached is not None:
        if isinstance(cached, Exception):
            raise cached
        return cached
    try:
        request = Request(
            url, headers={"User-Agent": "Pyxel-User-Examples-Archive/1.0"}
        )
        with urlopen(request, timeout=20) as response:
            final_url = public_url(response.url)
            data = response.read(MAX_DOWNLOAD + 1)
        result = (
            ValueError("download exceeds 40 MiB")
            if len(data) > MAX_DOWNLOAD
            else (data, final_url)
        )
    except (
        HTTPError,
        URLError,
        TimeoutError,
        OSError,
        ValueError,
        HTTPException,
    ) as error:
        # Do not retain error strings, which can contain redirected URLs.
        result = ValueError(
            f"HTTP {error.code}"
            if isinstance(error, HTTPError)
            else type(error).__name__
        )
    with _cache_lock:
        _cache[url] = result
    if isinstance(result, Exception):
        raise result
    return result


def safe_path(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", str(path)):
        raise ValueError("unsafe archive path")
    return path


def read_zip(data, allow_symlinks=False):
    archive = zipfile.ZipFile(io.BytesIO(data))
    infos = archive.infolist()
    if len(infos) > 20000 or sum(i.file_size for i in infos) > MAX_EXPANDED:
        raise ValueError("archive exceeds inspection limits")
    names = set()
    for info in infos:
        path = safe_path(info.filename)
        if info.filename in names or (
            not allow_symlinks and (info.external_attr >> 16) & 0o170000 == 0o120000
        ):
            raise ValueError("duplicate archive member or symbolic link")
        names.add(info.filename)
        if not path.parts:
            raise ValueError("empty archive member")
    return archive


def inspect_app(data):
    """Validate ZIP structure, CRCs and the startup target, without running it."""
    with read_zip(data) as archive:
        names = archive.namelist()
        markers = [
            name
            for name in names
            if len(PurePosixPath(name).parts) == 2
            and PurePosixPath(name).name == MARKER
        ]
        if len(markers) != 1:
            raise ValueError("expected one Pyxel startup marker")
        marker = markers[0]
        startup = archive.read(marker).decode("utf-8").strip()
        startup_path = safe_path(startup)
        target = (PurePosixPath(marker).parent / startup_path).as_posix()
        if not startup or target not in names or not target.endswith(".py"):
            raise ValueError("missing startup script")
        if archive.testzip() is not None:
            raise ValueError("ZIP checksum mismatch")
        return {"startup": startup, "members": len(names)}


def package_files(files, startup, app_name, *, bootstrap=False, module=None):
    """Make a deterministic Pyxel app from source bytes, keeping paths intact."""
    if startup not in files:
        raise ValueError("startup is absent from the source snapshot")
    tree = ast.parse(files[startup].decode("utf-8-sig"))
    if bootstrap:
        files = dict(files)
        original = startup
        startup = "__archive_start__.py"
        if startup in files:
            raise ValueError("source conflicts with the archive startup wrapper")
        if module is None and any(
            isinstance(node, ast.ImportFrom) and node.level for node in ast.walk(tree)
        ):
            module = (
                PurePosixPath(original).with_suffix("").as_posix().replace("/", ".")
            )
        code = (
            "import os, runpy, sys\nfrom pathlib import Path\n"
            "root = Path(__file__).resolve().parent\n"
            f"script = root / {original!r}\n"
            "sys.path.insert(0, str(root))\n"
            "sys.path.insert(0, str(script.parent))\n"
        )
        if module:
            code += f"os.chdir(root)\nrunpy.run_module({module!r}, run_name='__main__', alter_sys=True)\n"
        else:
            code += "os.chdir(script.parent)\nrunpy.run_path(str(script), run_name='__main__')\n"
        files[startup] = code.encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in [(MARKER, startup.encode()), *sorted(files.items())]:
            safe_path(name)
            # Keep hidden credentials and generated environments out of packages.
            if name != MARKER and any(
                part.startswith(".") or part in {"__pycache__", "node_modules"}
                for part in PurePosixPath(name).parts
            ):
                continue
            if name != MARKER and name.lower().endswith((".pyxapp", ".zip", ".pyc")):
                continue
            if re.search(
                rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----|(?:ghp_|github_pat_)[A-Za-z0-9_]{30,}",
                data,
            ):
                raise ValueError(
                    "source contains a possible credential; manual review required"
                )
            info = zipfile.ZipInfo(
                f"{app_name}/{name}", date_time=(1980, 1, 1, 0, 0, 0)
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    result = output.getvalue()
    inspect_app(result)
    return result


class Page(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.apps = []
        self.scripts = []
        self.frames = []
        self.links = []
        self.script_sources = []
        self.feed(content)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if attrs.get("data-iframe"):
            # itch.io stores a complete HTML fragment in this attribute.
            self.frames.extend(Page(attrs["data-iframe"]).frames)
        if tag == "pyxel-play":
            self.apps.append(attrs)
        if tag == "pyxel-run":
            self.scripts.append(attrs)
        if tag == "script" and attrs.get("src"):
            self.script_sources.append(attrs["src"])
        if tag == "iframe":
            src = attrs.get("src") or attrs.get("data-src")
            if src:
                self.frames.append(src)
        if tag in {"a", "link"} and attrs.get("href"):
            self.links.append(attrs["href"])


def literal_property(obj, name):
    match = re.search(r"\b" + name + r"\s*:\s*(['\"])(.*?)\1", obj, re.DOTALL)
    return match[2] if match else None


def launcher(url):
    parts = urlsplit(url)
    if (
        parts.hostname not in {"kitao.dev", "kitao.github.io"}
        or "/launcher" not in parts.path
    ):
        return None
    query = parse_qs(parts.query)
    for command in ("play", "run"):
        if command in query:
            path = query[command][0]
            extension = ".pyxapp" if command == "play" else ".py"
            if not path.endswith(extension):
                path += extension
            return (
                command,
                "https://raw.githubusercontent.com/" + quote(path, safe="/"),
                query.get("packages", []),
            )
    return None


def repo_location(url):
    parts = urlsplit(url)
    path = unquote(parts.path).strip("/").split("/")
    if parts.hostname == "github.com" and len(path) >= 2:
        if path[0] in {"sponsors", "topics", "features", "settings"}:
            return None
        if len(path) == 2 or (len(path) >= 4 and path[2] in {"tree", "blob"}):
            return (
                "/".join(path[:2]),
                path[3] if len(path) >= 4 else "HEAD",
                "/".join(path[4:]),
            )
    if parts.hostname == "raw.githubusercontent.com" and len(path) >= 4:
        return "/".join(path[:2]), path[2], "/".join(path[3:])
    if parts.hostname and parts.hostname.endswith(".github.io") and path[0]:
        return parts.hostname.split(".")[0] + "/" + path[0], "HEAD", "/".join(path[1:])
    return None


def source_snapshot(repository, ref):
    url = f"https://codeload.github.com/{repository}/zip/{quote(ref, safe='')}"
    data, _ = fetch(url)
    with read_zip(data, allow_symlinks=True) as archive:
        files = {}
        omitted = []
        for info in archive.infolist():
            if info.is_dir():
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                omitted.append(info.filename.split("/", 1)[-1])
                continue
            parts = PurePosixPath(info.filename).parts[1:]
            if not parts or any(
                p.startswith(".") or p in {"__pycache__", "node_modules"} for p in parts
            ):
                continue
            files["/".join(parts)] = archive.read(info)
        comment = archive.comment.decode("ascii", errors="ignore")
    provenance = {"source_url": url, "source_sha256": digest(data)}
    if omitted:
        provenance["omitted_symlinks"] = omitted
    if re.fullmatch(r"[0-9a-f]{40}", comment):
        provenance["source_commit"] = comment
    return files, provenance


def choose_startup(files, hint):
    if hint.endswith(".py") and hint in files:
        return hint
    folder = hint.rstrip("/") + "/" if hint else ""
    scripts = [
        name for name in files if name.startswith(folder) and name.endswith(".py")
    ]
    candidates = [
        name
        for name in scripts
        if re.search(rb"(?:import\s+pyxel\b|from\s+pyxel\b)", files[name])
    ]
    if not candidates:
        raise ValueError("no Pyxel Python startup found")
    readmes = [
        data.decode("utf-8", errors="replace")
        for name, data in files.items()
        if PurePosixPath(name).name.lower().startswith("readme")
    ]
    explicit = set()
    for readme in readmes:
        for match in re.finditer(
            r"(?:pyxel\s+run|python3?)\s+(?:[\"']?)([\w./-]+\.py)", readme
        ):
            if match[1] in scripts:
                explicit.add(match[1])
            else:
                matching = [name for name in scripts if name.endswith("/" + match[1])]
                if len(matching) == 1:
                    explicit.add(matching[0])
    if len(explicit) == 1:
        return explicit.pop()
    obvious = [
        name
        for name in scripts
        if name in {folder + "main.py", folder + "app.py", folder + "game.py"}
    ]
    if len(obvious) == 1:
        return obvious[0]
    if len(candidates) == 1:
        return candidates[0]
    if len(scripts) == 1:
        return scripts[0]
    raise ValueError("startup script needs manual selection")


def from_repository(url, require_startup=False):
    location = repo_location(url)
    if not location:
        raise ValueError("no source repository")
    repo, ref, hint = location
    require_startup = require_startup or hint.endswith(".py")
    files, provenance = source_snapshot(repo, ref)
    apps = [name for name in files if name.endswith(".pyxapp")]
    if not require_startup:
        if hint.endswith(".pyxapp") and hint in apps:
            apps = [hint]
        elif hint:
            candidates = [
                name for name in apps if name.startswith(hint.rstrip("/") + "/")
            ]
            if candidates:
                apps = candidates
        if len(apps) == 1:
            name = apps[0]
            inspect_app(files[name])
            return files[name], dict(
                provenance, method="repository-pyxapp", member=name
            )
    startup = choose_startup(files, hint)
    data = package_files(files, startup, repo.split("/")[-1], bootstrap=True)
    return data, dict(provenance, method="source-package", source_startup=startup)


def from_inline(script, page_url):
    """Archive an inline Pyxel script and statically named local resources."""
    tree = ast.parse(script)
    files = {"main.py": script.encode("utf-8")}
    resources = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        name = node.value
        if PurePosixPath(name).suffix.lower() not in RESOURCE_SUFFIXES or "\n" in name:
            continue
        if urlsplit(name).scheme or name.startswith("/"):
            raise ValueError("inline script uses external or absolute resource paths")
        safe_path(name)
        if name not in files:
            files[name], resource_url = fetch(urljoin(page_url, name))
            resources.append(
                {
                    "path": name,
                    "source_url": resource_url,
                    "sha256": digest(files[name]),
                }
            )
    data = package_files(files, "main.py", "app", bootstrap=True)
    provenance = {
        "method": "inline-source",
        "source_url": page_url,
        "source_sha256": digest(script.encode("utf-8")),
        "source_startup": "main.py",
    }
    if resources:
        provenance["resources"] = resources
    return data, provenance


def from_python_url(url):
    source, final = fetch(url)
    location = repo_location(final)
    if location:
        repository, ref, source_path = location
        folder = PurePosixPath(source_path).parent.as_posix()
        listing_url = f"https://api.github.com/repos/{repository}/contents/{quote(folder, safe='/')}?ref={quote(ref, safe='')}"
        listing = json.loads(fetch(listing_url)[0])
        files = {PurePosixPath(source_path).name: source}
        supplements = []
        for item in listing:
            name = item["name"]
            if (
                item["type"] != "file"
                or name in files
                or PurePosixPath(name).suffix not in RESOURCE_SUFFIXES | {".py"}
            ):
                continue
            data, source_url = fetch(item["download_url"])
            files[name] = data
            supplements.append(
                {"path": name, "source_url": source_url, "sha256": digest(data)}
            )
        app = package_files(
            files, PurePosixPath(source_path).name, "app", bootstrap=True
        )
        return app, {
            "method": "standalone-source",
            "source_url": final,
            "source_sha256": digest(source),
            "source_startup": PurePosixPath(source_path).name,
            "supplemental_sources": supplements,
        }
    app, provenance = from_inline(source.decode("utf-8-sig"), final)
    provenance.update(method="standalone-source", source_sha256=digest(source))
    return app, provenance


def ephemeral_request(url, payload=None):
    """Use transient player URLs only in memory; never log or cache them."""
    try:
        headers = {"User-Agent": "Pyxel-User-Examples-Archive/1.0"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        with urlopen(Request(url, data=body, headers=headers), timeout=20) as response:
            data = response.read(MAX_DOWNLOAD + 1)
        if len(data) > MAX_DOWNLOAD:
            raise ValueError("player download exceeds 40 MiB")
        return data
    except (HTTPError, URLError, OSError, HTTPException, ValueError):
        raise ValueError("public player download unavailable") from None


def from_public_player(url):
    """Read Code & Magic's ordinary anonymous player, without retaining sessions."""
    origin = "https://codeandmagic.samurai-apps.com"
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    anonymous = str(uuid4())
    session = json.loads(
        ephemeral_request(
            origin + "/api/v1/public/sessions", {"slug": slug, "anonymousId": anonymous}
        )
    )
    try:
        data = ephemeral_request(session["sessionUrl"])
        inspect_app(data)
        return data, {
            "method": "public-player-pyxapp",
            "source_url": url,
            "source_packages": session.get("pyodidePackages", []),
        }
    finally:
        try:
            ephemeral_request(
                origin
                + "/api/v1/sessions/"
                + quote(session["sessionId"], safe="")
                + "/close",
                {"anonymousId": anonymous},
            )
        except ValueError:
            pass


def from_page(url, depth=0, visited=None):
    """Follow player embeds and app links, keeping traversal small and local."""
    visited = set() if visited is None else visited
    if url in visited or depth > 3:
        raise ValueError("player traversal limit reached")
    visited.add(url)
    if urlsplit(url).hostname == "codeandmagic.samurai-apps.com" and urlsplit(
        url
    ).path.startswith("/works/"):
        return from_public_player(url)
    launch = launcher(url)
    if launch:
        command, target, packages = launch
        if command == "play":
            data, final = fetch(target)
            inspect_app(data)
            return data, {
                "method": "download",
                "source_url": final,
                "source_packages": packages,
            }
        try:
            data, provenance = from_repository(target, require_startup=True)
        except ValueError:
            data, provenance = from_python_url(target)
        provenance["source_packages"] = packages
        return data, provenance
    data, final = fetch(url)
    if urlsplit(final).path.endswith(".py"):
        return from_python_url(final)
    if data.startswith(b"PK"):
        inspect_app(data)
        return data, {"method": "download", "source_url": final}
    content = data.decode("utf-8", errors="replace")
    page = Page(content)
    # Some players keep the encoded app in a JS variable rather than a literal
    # launchPyxel property. Validate the startup marker before accepting a ZIP.
    for match in re.finditer(r"""["'](UEsDB[A-Za-z0-9+/=]{60,})["']""", content):
        try:
            app = base64.b64decode(match[1], validate=True)
            inspect_app(app)
            return app, {
                "method": "embedded-pyxapp",
                "source_url": final,
                "source_sha256": digest(data),
            }
        except (ValueError, zipfile.BadZipFile, UnicodeError):
            continue
    candidates = []
    for attrs in page.apps:
        if attrs.get("base64"):
            app = base64.b64decode(attrs["base64"], validate=True)
            inspect_app(app)
            return app, {
                "method": "embedded-pyxapp",
                "source_url": final,
                "source_sha256": digest(data),
            }
        if attrs.get("name"):
            root = (
                urljoin(final, attrs.get("root", "").rstrip("/") + "/")
                if attrs.get("root")
                else final
            )
            candidates.append(urljoin(root, attrs["name"]))
    for obj in re.findall(r"launchPyxel\s*\(\s*\{(.*?)\}\s*\)", content, re.DOTALL):
        encoded = literal_property(obj, "base64")
        if encoded:
            app = base64.b64decode(encoded, validate=True)
            inspect_app(app)
            return app, {
                "method": "embedded-pyxapp",
                "source_url": final,
                "source_sha256": digest(data),
            }
        if literal_property(obj, "command") == "play" and literal_property(obj, "name"):
            root = literal_property(obj, "root")
            base = urljoin(final, root.rstrip("/") + "/") if root else final
            candidates.append(urljoin(base, literal_property(obj, "name")))
    candidates += [
        urljoin(final, link)
        for link in page.links
        if urlsplit(link).path.endswith(".pyxapp")
    ]
    candidates += [urljoin(final, frame) for frame in page.frames]
    # Follow a page's own loader scripts, not third-party runtimes or analytics.
    candidates += [
        urljoin(final, src)
        for src in page.script_sources
        if urlsplit(urljoin(final, src)).netloc == urlsplit(final).netloc
        and not re.search(
            r"pyxel|jquery|analytics|bootstrap|bundle|_nuxt/", src, re.IGNORECASE
        )
    ]
    html_links = [
        urljoin(final, link)
        for link in page.links
        if urlsplit(link).path.endswith((".html", ".htm"))
        and urlsplit(urljoin(final, link)).netloc == urlsplit(final).netloc
    ]
    if len(set(html_links)) == 1:
        candidates.extend(html_links)
    for candidate in list(dict.fromkeys(candidates))[:12]:
        if any(
            host in urlsplit(candidate).netloc
            for host in ("youtube", "vimeo", "twitter", "facebook")
        ):
            continue
        try:
            return from_page(candidate, depth + 1, visited)
        except (ValueError, zipfile.BadZipFile, UnicodeError, SyntaxError):
            continue
    if len(page.scripts) == 1:
        attrs = page.scripts[0]
        if attrs.get("script"):
            return from_inline(attrs["script"], final)
        if attrs.get("name"):
            root = (
                urljoin(final, attrs.get("root", "").rstrip("/") + "/")
                if attrs.get("root")
                else final
            )
            target = urljoin(root, attrs["name"])
            try:
                return from_repository(target, require_startup=True)
            except ValueError:
                return from_python_url(target)
    raise ValueError("no downloadable app or unambiguous source found")


def collect_entry(entry, source_url=None):
    attempts = []
    urls = (
        [source_url]
        if source_url
        else list(dict.fromkeys(entry[key] for key in ("play", "site") if key in entry))
    )
    for url in urls:
        try:
            data, provenance = from_page(url)
            return data, dict(provenance, entry_url=url)
        except (ValueError, zipfile.BadZipFile, UnicodeError, SyntaxError) as error:
            attempts.append(
                {
                    "url": url,
                    "result": str(error)
                    if type(error) is ValueError
                    else type(error).__name__,
                }
            )
    for url in urls:
        if not repo_location(url):
            continue
        try:
            data, provenance = from_repository(url)
            return data, dict(provenance, entry_url=url)
        except (ValueError, zipfile.BadZipFile, UnicodeError, SyntaxError) as error:
            attempts.append(
                {
                    "url": url,
                    "result": str(error)
                    if isinstance(error, ValueError)
                    else type(error).__name__,
                }
            )
    record = {"status": "unresolved", "attempts": attempts}
    if not urls:
        record["reason"] = "no public play or project URL in catalog"
    return None, record


def load_manifest(root):
    path = root / "apps/manifest.yml"
    if not path.exists():
        return {}
    manifest = yaml.load(path.read_text(encoding="utf-8"), Loader=CatalogLoader)
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("unsupported apps manifest")
    records = manifest["apps"]
    if len({record["id"] for record in records}) != len(records):
        raise ValueError("duplicate app IDs")
    return {record["id"]: record for record in records}


def save_manifest(root, records):
    path = root / "apps/manifest.yml"
    payload = {
        "version": 1,
        "apps": [records[key] for key in sorted(records, reverse=True)],
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, width=1000),
        encoding="utf-8",
    )
    temporary.replace(path)


def app_filename(entry):
    return f"{entry['id']}.pyxapp"


def store_app(root, entry, data, provenance, previous=None):
    entry_id = entry["id"]
    record = dict(id=entry_id, **provenance)
    # This describes the external Play page, independently of collected bytes.
    if previous is not None and "external_mobile" in previous:
        record["external_mobile"] = previous["external_mobile"]
    record["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if data is not None:
        record.update(
            status="stored", sha256=digest(data), bytes=len(data), **inspect_app(data)
        )
        record.setdefault("controls", "desktop")
        record.setdefault("controls_reviewed", False)
        record.setdefault("browser", {"status": "not-tested"})
        target = root / "apps" / app_filename(entry)
        if target.exists() or target.is_symlink():
            raise ValueError(f"#{entry_id}: refusing to overwrite an existing app")
        target.write_bytes(data)
    return record


def check_archive(root=ROOT_DIR):
    entries = {entry["id"]: entry for entry in load_entries(root)}
    records = load_manifest(root)
    if entries.keys() != records.keys():
        raise ValueError("manifest IDs do not match examples.yml")
    expected = set()
    for entry_id, record in records.items():
        if record["status"] == "unresolved":
            continue
        if record["status"] != "stored":
            raise ValueError(f"#{entry_id}: unknown archive status")
        if record.get("controls") not in {"desktop", "touch", "gamepad"}:
            raise ValueError(f"#{entry_id}: unknown controls classification")
        path = root / "apps" / app_filename(entries[entry_id])
        if path.is_symlink():
            raise ValueError(f"#{entry_id}: app must not be a symlink")
        data = path.read_bytes()
        if digest(data) != record["sha256"] or len(data) != record["bytes"]:
            raise ValueError(f"#{entry_id}: archive checksum or size mismatch")
        if inspect_app(data) != {key: record[key] for key in ("startup", "members")}:
            raise ValueError(f"#{entry_id}: archive contents do not match manifest")
        public_url(record["source_url"])
        expected.add(path.name)
    actual = {path.name for path in (root / "apps").glob("*.pyxapp")}
    if actual != expected:
        raise ValueError("untracked apps or missing files in archive")
    return len(expected), len(records) - len(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the local archive without network access",
    )
    parser.add_argument(
        "--ids", type=int, nargs="+", help="collect only these gallery IDs"
    )
    parser.add_argument(
        "--source-url",
        help="use a manually verified source URL for a single --ids entry",
    )
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    args = parser.parse_args()
    if args.source_url and (not args.ids or len(args.ids) != 1):
        parser.error("--source-url requires exactly one --ids entry")
    try:
        if args.check:
            stored, unresolved = check_archive()
            print(f"Archive verified: {stored} stored, {unresolved} unresolved")
            return
        entries = load_entries()
        records = load_manifest(ROOT_DIR)
        (ROOT_DIR / "apps").mkdir(exist_ok=True)
        for entry in entries:
            records.setdefault(
                entry["id"], {"id": entry["id"], "status": "unresolved", "attempts": []}
            )
        selected = [
            entry
            for entry in entries
            if records[entry["id"]]["status"] != "stored"
            and (args.ids is None or entry["id"] in args.ids)
        ]
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = {
                executor.submit(collect_entry, entry, args.source_url): entry
                for entry in selected
            }
            for future in as_completed(futures):
                entry = futures[future]
                data, record = future.result()
                record = store_app(ROOT_DIR, entry, data, record, records[entry["id"]])
                records[entry["id"]] = record
                save_manifest(ROOT_DIR, records)
                print(
                    f"#{entry['id']}: {record['status']}"
                    + (
                        f" ({record['method']}, {len(data)} bytes)"
                        if data is not None
                        else ""
                    ),
                    flush=True,
                )
        stored, unresolved = check_archive()
        print(f"Archive verified: {stored} stored, {unresolved} unresolved")
    except (OSError, ValueError, zipfile.BadZipFile, yaml.YAMLError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
