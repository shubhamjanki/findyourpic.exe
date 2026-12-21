from __future__ import annotations

import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from PIL import Image

from face_search import web as web_module
from face_search.index import index_directory
from face_search.web import FaceSearchHandler
from test_support import FakeBackend


def _write_image(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (20, 12), color).save(path)


def test_people_search_matches_custom_names_case_insensitively(tmp_path: Path) -> None:
    collection = tmp_path / "photos"
    _write_image(collection / "first.jpg", (255, 0, 0))
    database = tmp_path / "index.sqlite3"
    index_directory(collection, database, backend=FakeBackend(), show_progress=False)

    with sqlite3.connect(database) as connection:
        FaceSearchHandler._ensure_custom_tables(connection)
        path, face_index = connection.execute(
            "SELECT path, face_index FROM faces LIMIT 1"
        ).fetchone()
        connection.execute(
            "INSERT INTO person_labels (person_key, name) VALUES (?, ?)",
            (f"{path}#{face_index}", "Aarav"),
        )

    server = ThreadingHTTPServer(("127.0.0.1", 0), FaceSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = (
            f"http://127.0.0.1:{server.server_port}/api/people"
            f"?db={database}&q=AARAV&page=1&page_size=60"
        )
        with urllib.request.urlopen(url) as response:
            result = json.loads(response.read())

        assert result["total"] == 1
        assert result["people"][0]["name"] == "Aarav"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_photo_pages_do_not_repeat_when_timestamps_match(tmp_path: Path) -> None:
    collection = tmp_path / "photos"
    collection.mkdir()
    timestamp_ns = 1_700_000_000_000_000_000
    for index in range(25):
        path = collection / f"photo-{index:02}.jpg"
        _write_image(path, (index, 0, 0))
        os.utime(path, ns=(timestamp_ns, timestamp_ns))
    database = tmp_path / "index.sqlite3"
    index_directory(collection, database, backend=FakeBackend(), show_progress=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), FaceSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        pages = []
        for page in (1, 2):
            url = (
                f"http://127.0.0.1:{server.server_port}/api/photos"
                f"?db={database}&page={page}&page_size=24&sort=newest"
            )
            with urllib.request.urlopen(url) as response:
                pages.append(json.loads(response.read())["photos"])

        first_paths = [photo["path"] for photo in pages[0]]
        second_paths = [photo["path"] for photo in pages[1]]
        assert len(first_paths) == 24
        assert len(second_paths) == 1
        assert set(first_paths).isdisjoint(second_paths)
        assert len(set(first_paths + second_paths)) == 25
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_index_replaces_previous_web_collection_when_root_changes(
    tmp_path: Path, monkeypatch,
) -> None:
    previous_collection = tmp_path / "previous"
    collection = tmp_path / "current"
    _write_image(previous_collection / "old.jpg", (255, 0, 0))
    current_image = collection / "new.jpg"
    _write_image(current_image, (0, 255, 0))
    database = tmp_path / "index.sqlite3"
    index_directory(previous_collection, database, backend=FakeBackend(), show_progress=False)

    real_index_directory = index_directory

    def index_with_fake_backend(
        image_root: Path, database: Path, backend_name: str,
        workers: int, show_progress: bool,
    ):
        return real_index_directory(
            image_root, database, backend=FakeBackend(), workers=workers,
            show_progress=show_progress,
        )

    monkeypatch.setattr(web_module, "index_directory", index_with_fake_backend)
    server = ThreadingHTTPServer(("127.0.0.1", 0), FaceSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = json.dumps({
            "database": str(database),
            "collection": str(collection),
            "backend": "insightface",
            "workers": 1,
        }).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/index",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request) as response:
            result = json.loads(response.read())

        assert result["stats"]["root"] == str(collection.resolve())
        assert result["stats"]["files"] == 1
        with urllib.request.urlopen(
            f"http://127.0.0.1:{server.server_port}/api/photos?db={database}"
        ) as response:
            photos = json.loads(response.read())["photos"]
        assert [photo["path"] for photo in photos] == [str(current_image.resolve())]

        image_url = (
            f"http://127.0.0.1:{server.server_port}/api/image"
            f"?db={database}&path={current_image}"
        )
        with urllib.request.urlopen(image_url) as response:
            assert response.read() == current_image.read_bytes()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_download_zip_contains_selected_photos_and_preserves_folders(tmp_path: Path) -> None:
    collection = tmp_path / "photos"
    _write_image(collection / "event" / "first.jpg", (255, 0, 0))
    _write_image(collection / "second.jpg", (0, 255, 0))
    database = tmp_path / "index.sqlite3"
    index_directory(collection, database, backend=FakeBackend(), show_progress=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), FaceSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = json.dumps({
            "database": str(database),
            "paths": ["event/first.jpg", "second.jpg"],
        }).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/download-zip",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request) as response:
            archive_bytes = response.read()

        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            assert archive.namelist() == ["event/first.jpg", "second.jpg"]
            assert archive.read("event/first.jpg") == (collection / "event" / "first.jpg").read_bytes()
            assert archive.read("second.jpg") == (collection / "second.jpg").read_bytes()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_download_zip_rejects_paths_outside_indexed_collection(tmp_path: Path) -> None:
    collection = tmp_path / "photos"
    _write_image(collection / "first.jpg", (255, 0, 0))
    database = tmp_path / "index.sqlite3"
    index_directory(collection, database, backend=FakeBackend(), show_progress=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), FaceSearchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = json.dumps({"database": str(database), "paths": ["../outside.jpg"]}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/download-zip",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(request)
        except urllib.error.HTTPError as error:
            assert error.code == 403
        else:
            raise AssertionError("Download unexpectedly accepted a path outside the collection.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
