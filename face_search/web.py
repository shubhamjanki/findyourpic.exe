"""Local browser interface for Local Face Search."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import mimetypes
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image, ImageOps

from face_search.backends import create_backend
from face_search.index import IndexReport, clear_index, index_directory, index_stats
from face_search.search import (
    NoFaceError,
    average_embeddings,
    query_face_embeddings,
    search_index,
)
from face_search.utils import DEFAULT_DATABASE, SUPPORTED_EXTENSIONS

LOGGER = logging.getLogger("face_search.web")
MAX_REQUEST_BYTES = 64 * 1024 * 1024
MAX_CACHED_QUERIES = 64
QUERY_TTL_SECONDS = 15 * 60
PERSON_MATCH_THRESHOLD = 0.48
MAX_PAGE_SIZE = 60

_query_lock = threading.Lock()
_query_cache: OrderedDict[str, tuple[float, list[Any]]] = OrderedDict()


def _default_collection(database: Path) -> Path:
    indexed_root = index_stats(database).get("root")
    if isinstance(indexed_root, str) and indexed_root:
        return Path(indexed_root)
    local_images = Path.cwd() / "images"
    if local_images.is_dir():
        return local_images
    return Path.home() / "Pictures"


def _remember_faces(faces: list[Any]) -> str:
    now = time.monotonic()
    token = uuid.uuid4().hex
    with _query_lock:
        expired = [
            key for key, (created, _) in _query_cache.items()
            if now - created > QUERY_TTL_SECONDS
        ]
        for key in expired:
            del _query_cache[key]
        _query_cache[token] = (now, faces)
        while len(_query_cache) > MAX_CACHED_QUERIES:
            _query_cache.popitem(last=False)
    return token


def _get_faces(token: str) -> list[Any]:
    with _query_lock:
        cached = _query_cache.get(token)
        if cached is None or time.monotonic() - cached[0] > QUERY_TTL_SECONDS:
            _query_cache.pop(token, None)
            raise ValueError("This query photo has expired. Upload it again to search.")
        _query_cache.move_to_end(token)
        return cached[1]


class FaceSearchHandler(BaseHTTPRequestHandler):
    server_version = "LocalFaceSearch/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send_file(Path(__file__).parent / "web" / "index.html")
            return
        if parsed.path == "/assets/app.css":
            self._send_file(Path(__file__).parent / "web" / "app.css")
            return
        if parsed.path == "/assets/app.js":
            self._send_file(Path(__file__).parent / "web" / "app.js")
            return
        if parsed.path == "/api/config":
            params = parse_qs(parsed.query)
            database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
            self._send_json(
                200,
                {
                    "database": str(database),
                    "collection": str(_default_collection(database)),
                    "stats": index_stats(database),
                    "backends": ["insightface", "dlib"],
                },
            )
            return
        if parsed.path == "/api/image":
            self._serve_indexed_image(parse_qs(parsed.query))
            return
        if parsed.path == "/api/face":
            self._serve_face(parse_qs(parsed.query))
            return
        if parsed.path == "/api/photos":
            self._list_photos(parse_qs(parsed.query))
            return
        if parsed.path == "/api/people":
            self._list_people(parse_qs(parsed.query))
            return
        if parsed.path == "/api/collection-name":
            database = Path(parse_qs(parsed.query).get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
            self._send_json(200, {"name": self._collection_name(database)})
            return
        if parsed.path == "/api/feedback":
            self._list_feedback(parse_qs(parsed.query))
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            payload = self._read_json()
            if parsed.path == "/api/index":
                self._index(payload)
            elif parsed.path == "/api/detect":
                self._detect(payload)
            elif parsed.path == "/api/search":
                self._search(payload)
            elif parsed.path == "/api/person-name":
                self._set_person_name(payload)
            elif parsed.path == "/api/collection-name":
                self._set_collection_name(payload)
            elif parsed.path == "/api/feedback":
                self._set_feedback(payload)
            elif parsed.path == "/api/delete-photo":
                self._delete_photo(payload)
            elif parsed.path == "/api/download-zip":
                self._download_zip(payload)
            elif parsed.path == "/api/clear":
                database = self._database(payload)
                clear_index(database)
                self._send_json(200, {"cleared": True, "stats": index_stats(database)})
            else:
                self._send_json(404, {"error": "Not found"})
        except (
            binascii.Error,
            ImportError,
            json.JSONDecodeError,
            NoFaceError,
            OSError,
            RuntimeError,
            sqlite3.Error,
            TypeError,
            ValueError,
        ) as exc:
            LOGGER.exception("Request failed: %s", exc)
            self._send_json(400, {"error": str(exc)})

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Invalid request length.") from exc
        if length < 1 or length > MAX_REQUEST_BYTES:
            raise ValueError("Request body is empty or exceeds the 64 MB limit.")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    @staticmethod
    def _database(payload: dict[str, Any]) -> Path:
        raw_database = payload.get("database", str(DEFAULT_DATABASE))
        if not isinstance(raw_database, str) or not raw_database.strip():
            raise ValueError("Enter a valid index database path.")
        return Path(raw_database).expanduser()

    def _index(self, payload: dict[str, Any]) -> None:
        collection_value = payload.get("collection")
        if not isinstance(collection_value, str) or not collection_value.strip():
            raise ValueError("Enter an image folder to index.")
        backend = payload.get("backend", "insightface")
        if backend not in ("insightface", "dlib"):
            raise ValueError("Unsupported face backend.")
        workers = payload.get("workers", 1)
        if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
            raise ValueError("Workers must be a positive integer.")
        collection_path = Path(collection_value).expanduser()
        database = self._database(payload)
        current_root = index_stats(database).get("root")
        if (
            collection_path.is_dir()
            and isinstance(current_root, str)
            and Path(current_root).resolve() != collection_path.resolve()
        ):
            clear_index(database)
        report: IndexReport = index_directory(
            collection_path,
            database,
            backend,
            workers=workers,
            show_progress=False,
        )
        self._send_json(
            200,
            {
                "report": {
                    "scanned": report.scanned,
                    "indexed": report.indexed,
                    "skipped": report.skipped,
                    "removed": report.removed,
                    "face_count": report.face_count,
                    "failed": report.failed,
                    "backend_changed": report.backend_changed,
                    "source_changed": report.source_changed,
                    "errors": report.errors,
                },
                "stats": index_stats(database),
            },
        )

    def _decode_upload(self, payload: dict[str, Any]) -> tuple[bytes, str]:
        encoded = payload.get("data")
        filename = payload.get("name", "query.jpg")
        if not isinstance(encoded, str) or not isinstance(filename, str):
            raise ValueError("Upload a supported image file.")
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise ValueError("Supported image types: JPG, PNG, WEBP, and BMP.")
        try:
            contents = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("The uploaded image data is invalid.") from exc
        if not contents:
            raise ValueError("The uploaded image is empty.")
        return contents, suffix

    def _detect(self, payload: dict[str, Any]) -> None:
        contents, suffix = self._decode_upload(payload)
        backend_name = payload.get("backend", "insightface")
        if backend_name not in ("insightface", "dlib"):
            raise ValueError("Unsupported face backend.")
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as image_file:
                image_file.write(contents)
                temporary_path = Path(image_file.name)
            faces = query_face_embeddings(temporary_path, create_backend(backend_name))
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        token = _remember_faces([embedding for _, embedding in faces])
        self._send_json(
            200,
            {
                "token": token,
                "faces": [
                    {
                        "index": index,
                        "bbox": {
                            "x1": bbox.x1,
                            "y1": bbox.y1,
                            "x2": bbox.x2,
                            "y2": bbox.y2,
                        },
                    }
                    for index, (bbox, _) in enumerate(faces)
                ],
            },
        )

    def _search(self, payload: dict[str, Any]) -> None:
        queries = payload.get("queries")
        if not isinstance(queries, list) or not queries:
            raise ValueError("Select at least one detected query face.")
        selected_embeddings = []
        for selection in queries:
            if not isinstance(selection, dict):
                raise ValueError("Invalid face selection.")
            token = selection.get("token")
            face_index = selection.get("face_index")
            if not isinstance(token, str) or isinstance(face_index, bool) or not isinstance(face_index, int):
                raise ValueError("Invalid face selection.")
            faces = _get_faces(token)
            if face_index < 0 or face_index >= len(faces):
                raise ValueError("Selected face does not exist.")
            selected_embeddings.append(faces[face_index])
        threshold = payload.get("threshold", 0.45)
        top_n = payload.get("top_n", 50)
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise ValueError("Similarity threshold must be numeric.")
        if isinstance(top_n, bool) or not isinstance(top_n, int):
            raise ValueError("Maximum results must be an integer.")
        database = self._database(payload)
        matches = search_index(
            average_embeddings(selected_embeddings),
            database,
            float(threshold),
            top_n,
        )
        self._send_json(
            200,
            {
                "matches": [
                    {
                        "score": match.score,
                        "path": match.path,
                        "face_index": match.face_index,
                        "bbox": {
                            "x1": match.bbox.x1,
                            "y1": match.bbox.y1,
                            "x2": match.bbox.x2,
                            "y2": match.bbox.y2,
                        },
                    }
                    for match in matches
                ],
                "stats": index_stats(database),
            },
        )

    def _serve_indexed_image(self, params: dict[str, list[str]]) -> None:
        database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
        requested = params.get("path", [""])[0]
        if not requested:
            self._send_json(400, {"error": "Missing image path."})
            return
        image_path = self._safe_indexed_path(database, requested)
        if image_path is None:
            return
        self._send_file(image_path)

    def _download_zip(self, payload: dict[str, Any]) -> None:
        database = self._database(payload)
        requested_paths = payload.get("paths")
        if not isinstance(requested_paths, list) or not requested_paths:
            raise ValueError("Select at least one photo to download.")
        if any(not isinstance(path, str) or not path for path in requested_paths):
            raise ValueError("Invalid photo path in download request.")
        stats = index_stats(database)
        root_value = stats.get("root")
        if not isinstance(root_value, str) or not root_value:
            raise ValueError("No indexed image collection is available.")
        root = Path(root_value).resolve()
        unique_paths = list(dict.fromkeys(requested_paths))

        with tempfile.TemporaryFile() as archive_file:
            with zipfile.ZipFile(archive_file, "w", zipfile.ZIP_DEFLATED) as archive:
                for requested in unique_paths:
                    image_path = self._safe_indexed_path(database, requested)
                    if image_path is None:
                        return
                    archive_name = image_path.relative_to(root).as_posix()
                    archive.write(image_path, archive_name)

            archive_file.seek(0, 2)
            length = archive_file.tell()
            archive_file.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Disposition", 'attachment; filename="selected-photos.zip"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            shutil.copyfileobj(archive_file, self.wfile, length=1024 * 1024)

    def _serve_face(self, params: dict[str, list[str]]) -> None:
        database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
        requested = params.get("path", [""])[0]
        if not requested:
            self._send_json(400, {"error": "Missing face image path."})
            return
        image_path = self._safe_indexed_path(database, requested)
        if image_path is None:
            return
        try:
            box = tuple(int(params.get(name, [""])[0]) for name in ("x1", "y1", "x2", "y2"))
        except ValueError:
            self._send_json(400, {"error": "Invalid face bounding box."})
            return
        try:
            with Image.open(image_path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                x1, y1, x2, y2 = box
                padding = max(12, (x2 - x1) // 3, (y2 - y1) // 3)
                crop = image.crop((
                    max(0, x1 - padding),
                    max(0, y1 - padding),
                    min(image.width, x2 + padding),
                    min(image.height, y2 + padding),
                ))
                crop.thumbnail((320, 320))
                from io import BytesIO

                output = BytesIO()
                crop.save(output, format="JPEG", quality=88)
        except OSError as exc:
            self._send_json(404, {"error": f"Could not read image: {exc}"})
            return
        body = output.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=300")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _safe_indexed_path(self, database: Path, requested: str) -> Path | None:
        source_root_value = index_stats(database).get("root")
        if not isinstance(source_root_value, str) or not source_root_value:
            self._send_json(404, {"error": "No indexed image collection is available."})
            return None
        source_root = Path(source_root_value).resolve()
        requested_path = Path(requested).expanduser()
        image_path = (
            requested_path.resolve()
            if requested_path.is_absolute()
            else (source_root / requested_path).resolve()
        )
        try:
            image_path.relative_to(source_root)
        except ValueError:
            self._send_json(403, {"error": "Image is outside the indexed collection."})
            return None
        if image_path.suffix.lower() not in SUPPORTED_EXTENSIONS or not image_path.is_file():
            self._send_json(404, {"error": "Indexed image is missing or unsupported."})
            return None
        return image_path

    def _list_photos(self, params: dict[str, list[str]]) -> None:
        database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
        try:
            page = max(1, int(params.get("page", ["1"])[0]))
            page_size = min(MAX_PAGE_SIZE, max(1, int(params.get("page_size", ["24"])[0])))
        except ValueError:
            self._send_json(400, {"error": "Page and page size must be integers."})
            return
        query = params.get("q", [""])[0].strip().lower()
        kind = params.get("kind", ["all"])[0].strip().lower() or "all"
        sort = params.get("sort", ["newest"])[0].strip().lower() or "newest"
        if kind in {"liked", "disliked", "deleted"}:
            source_root = index_stats(database).get("root") if database.exists() else None
            root = Path(source_root).expanduser().resolve() if isinstance(source_root, str) and source_root else _default_collection(database).resolve()
            folder = root / kind
            if not folder.exists():
                self._send_json(200, {"photos": [], "total": 0, "page": page, "page_size": page_size, "kind": kind})
                return
            entries = [
                path for path in folder.iterdir()
                if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
            ]
            entries.sort(key=lambda path: (path.stat().st_mtime_ns, str(path)), reverse=True if sort == "newest" else False)
            if sort == "name":
                entries.sort(key=lambda path: path.name.lower())
            total = len(entries)
            paged = entries[(page - 1) * page_size: page * page_size]
            photos = [{"path": str(path.relative_to(root)), "faces": 1} for path in paged]
            self._send_json(200, {"photos": photos, "total": total, "page": page, "page_size": page_size, "kind": kind})
            return
        if not database.exists():
            self._send_json(200, {"photos": [], "total": 0, "page": page, "page_size": page_size, "kind": kind})
            return
        with sqlite3.connect(database) as connection:
            if query:
                pattern = f"%{query}%"
                total = connection.execute(
                    "SELECT COUNT(*) FROM files WHERE lower(path) LIKE ?", (pattern,)
                ).fetchone()[0]
                rows = connection.execute(
                    """SELECT f.path, (SELECT COUNT(*) FROM faces x WHERE x.path = f.path)
                       FROM files f WHERE lower(f.path) LIKE ?
                       ORDER BY f.path LIMIT ? OFFSET ?""",
                    (pattern, page_size, (page - 1) * page_size),
                ).fetchall()
            else:
                ordering = "mtime_ns DESC, path ASC" if sort == "newest" else "path ASC"
                total = connection.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                rows = connection.execute(
                    f"""SELECT f.path, (SELECT COUNT(*) FROM faces x WHERE x.path = f.path)
                       FROM files f ORDER BY {ordering} LIMIT ? OFFSET ?""",
                    (page_size, (page - 1) * page_size),
                ).fetchall()
        self._send_json(
            200,
            {
                "photos": [{"path": path, "faces": face_count} for path, face_count in rows],
                "total": total,
                "page": page,
                "page_size": page_size,
                "kind": kind,
            },
        )

    def _list_people(self, params: dict[str, list[str]]) -> None:
        database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
        try:
            page = max(1, int(params.get("page", ["1"])[0]))
            page_size = min(MAX_PAGE_SIZE, max(1, int(params.get("page_size", ["24"])[0])))
        except ValueError:
            self._send_json(400, {"error": "Page and page size must be integers."})
            return
        query = params.get("q", [""])[0].strip().casefold()
        if not database.exists():
            self._send_json(200, {"people": [], "total": 0, "page": page, "page_size": page_size, "threshold": PERSON_MATCH_THRESHOLD})
            return
        with sqlite3.connect(database) as connection:
            rows = connection.execute(
                """SELECT path, face_index, x1, y1, x2, y2, dimension, embedding
                   FROM faces ORDER BY path, face_index"""
            ).fetchall()
            labels = dict(connection.execute(
                "SELECT person_key, name FROM person_labels"
            ).fetchall()) if self._table_exists(connection, "person_labels") else {}
        groups: list[dict[str, Any]] = []
        dimension = rows[0][6] if rows else 0
        centroid_matrix = np.empty((len(rows), dimension), dtype=np.float32)
        sums = np.empty_like(centroid_matrix)
        for path, face_index, x1, y1, x2, y2, dimension, blob in rows:
            vector = np.frombuffer(blob, dtype=np.float32, count=dimension)
            if not groups:
                best_index, best_score = None, -1.0
            else:
                scores = centroid_matrix[:len(groups)] @ vector
                best_index = int(np.argmax(scores))
                best_score = float(scores[best_index])
            member = {
                "path": path,
                "face_index": face_index,
                "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
            }
            if best_index is None or best_score < PERSON_MATCH_THRESHOLD:
                key = f"{path}#{face_index}"
                group_index = len(groups)
                groups.append({"key": key, "members": [member]})
                sums[group_index] = vector
                centroid_matrix[group_index] = vector
            else:
                group = groups[best_index]
                group["members"].append(member)
                sums[best_index] += vector
                centroid = sums[best_index] / len(group["members"])
                centroid_matrix[best_index] = centroid / max(float(np.linalg.norm(centroid)), 1e-12)
        groups.sort(key=lambda group: (-len(group["members"]), group["key"]))
        people = []
        for index, group in enumerate(groups, start=1):
            first = group["members"][0]
            photos = list({member["path"]: member for member in group["members"]}.values())
            people.append({
                "key": group["key"],
                "name": labels.get(group["key"], f"P{index}"),
                "count": len(photos),
                "preview": first,
                "photos": photos,
            })
        if query:
            people = [person for person in people if query in person["name"].casefold()]
            people.sort(key=lambda person: person["name"].casefold() != query)
        start = (page - 1) * page_size
        end = start + page_size
        self._send_json(
            200,
            {
                "people": people[start:end],
                "total": len(people),
                "page": page,
                "page_size": page_size,
                "threshold": PERSON_MATCH_THRESHOLD,
            },
        )

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
        return connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone() is not None

    @staticmethod
    def _ensure_custom_tables(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS person_labels (person_key TEXT PRIMARY KEY, name TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS photo_feedback (path TEXT PRIMARY KEY, value TEXT NOT NULL CHECK(value IN ('like', 'up', 'down')))"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS ui_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )

    def _collection_name(self, database: Path) -> str:
        root = index_stats(database).get("root")
        fallback = Path(root).name if isinstance(root, str) and root else "My collection"
        if not database.exists():
            return fallback
        with sqlite3.connect(database) as connection:
            if not self._table_exists(connection, "ui_settings"):
                return fallback
            row = connection.execute(
                "SELECT value FROM ui_settings WHERE key = 'collection_name'"
            ).fetchone()
        return row[0] if row else fallback

    def _set_collection_name(self, payload: dict[str, Any]) -> None:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Collection name cannot be empty.")
        name = name.strip()[:80]
        database = self._database(payload)
        database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            self._ensure_custom_tables(connection)
            connection.execute(
                "INSERT OR REPLACE INTO ui_settings(key, value) VALUES ('collection_name', ?)",
                (name,),
            )
        self._send_json(200, {"name": name})

    def _set_person_name(self, payload: dict[str, Any]) -> None:
        key, name = payload.get("key"), payload.get("name")
        if not isinstance(key, str) or not key:
            raise ValueError("Invalid person group.")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Person name cannot be empty.")
        database = self._database(payload)
        with sqlite3.connect(database) as connection:
            self._ensure_custom_tables(connection)
            connection.execute(
                "INSERT OR REPLACE INTO person_labels(person_key, name) VALUES (?, ?)",
                (key, name.strip()[:80]),
            )
        self._send_json(200, {"key": key, "name": name.strip()[:80]})

    def _list_feedback(self, params: dict[str, list[str]]) -> None:
        database = Path(params.get("db", [str(DEFAULT_DATABASE)])[0]).expanduser()
        if not database.exists():
            self._send_json(200, {"feedback": {}})
            return
        with sqlite3.connect(database) as connection:
            if not self._table_exists(connection, "photo_feedback"):
                feedback = {}
            else:
                feedback = dict(connection.execute("SELECT path, value FROM photo_feedback"))
        self._send_json(200, {"feedback": feedback})

    def _copy_to_feedback_folder(self, database: Path, path: str, folder_name: str) -> None:
        source_root = index_stats(database).get("root")
        root = Path(source_root).expanduser().resolve() if isinstance(source_root, str) and source_root else _default_collection(database).resolve()
        source_path = Path(path).expanduser().resolve()
        try:
            source_path.relative_to(root)
        except ValueError:
            return
        target_dir = root / folder_name
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / source_path.name
        counter = 1
        while target_path.exists() and target_path.resolve() != source_path.resolve():
            target_path = target_dir / f"{source_path.stem}_{counter}{source_path.suffix}"
            counter += 1
        if target_path.resolve() != source_path.resolve():
            shutil.copy2(source_path, target_path)

    def _remove_feedback_folder_copy(self, database: Path, path: str) -> None:
        source_root = index_stats(database).get("root")
        root = Path(source_root).expanduser().resolve() if isinstance(source_root, str) and source_root else _default_collection(database).resolve()
        for folder_name in ("liked", "disliked"):
            candidate = (root / folder_name / Path(path).expanduser().name)
            if candidate.exists():
                candidate.unlink(missing_ok=True)

    def _delete_photo(self, payload: dict[str, Any]) -> None:
        path = payload.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Invalid photo path.")
        database = self._database(payload)
        source_root = index_stats(database).get("root")
        root = Path(source_root).expanduser().resolve() if isinstance(source_root, str) and source_root else _default_collection(database).resolve()
        target = Path(path).expanduser().resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError("Photo is outside the indexed collection.") from None
        trash_dir = root / "deleted"
        trash_dir.mkdir(parents=True, exist_ok=True)
        safe_name = target.name
        counter = 1
        while (trash_dir / safe_name).exists():
            safe_name = f"{target.stem}_{counter}{target.suffix}"
            counter += 1
        moved = trash_dir / safe_name
        if target.exists() and target.is_file():
            shutil.copy2(target, moved)
            target.unlink()
        with sqlite3.connect(database) as connection:
            self._ensure_custom_tables(connection)
            connection.execute("DELETE FROM files WHERE path = ?", (str(target),))
            connection.execute("DELETE FROM faces WHERE path = ?", (str(target),))
            connection.execute("DELETE FROM photo_feedback WHERE path = ?", (str(target),))
            connection.commit()
        self._send_json(200, {"deleted": True, "path": str(target), "trash": str(moved.relative_to(root)), "message": "Photo moved to trash."})

    def _set_feedback(self, payload: dict[str, Any]) -> None:
        path, value = payload.get("path"), payload.get("value")
        if not isinstance(path, str) or value not in ("like", "up", "down", None):
            raise ValueError("Invalid photo feedback.")
        database = self._database(payload)
        if value is None:
            self._remove_feedback_folder_copy(database, path)
        else:
            self._remove_feedback_folder_copy(database, path)
            if value in ("like", "up"):
                self._copy_to_feedback_folder(database, path, "liked")
            elif value == "down":
                self._copy_to_feedback_folder(database, path, "disliked")
        with sqlite3.connect(database) as connection:
            self._ensure_custom_tables(connection)
            if value is None:
                connection.execute("DELETE FROM photo_feedback WHERE path = ?", (path,))
            else:
                connection.execute(
                    "INSERT OR REPLACE INTO photo_feedback(path, value) VALUES (?, ?)",
                    (path, value),
                )
        self._send_json(200, {"path": path, "value": value})

    def _send_file(self, path: Path) -> None:
        try:
            body = path.read_bytes()
        except OSError:
            self._send_json(404, {"error": "File not found."})
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format_string: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), format_string % args)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Start the Local Face Search browser UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("The browser UI only supports localhost binding.")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), FaceSearchHandler)
    print(f"Local Face Search UI: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Local Face Search UI.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
