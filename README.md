# Local Face Search

Local Face Search indexes faces in an image folder you own or are authorized to organize, then ranks images against one or more reference photos. It is intended for personal photo organization. Get consent from the people in the photos before indexing or searching them. Do not use it to identify or track people without their knowledge or permission.

Image files and face embeddings stay on this machine. There is no network search, telemetry, or runtime model download. InsightFace model files must already be installed locally before the first run.

## Install

Python 3.10 or newer is required. Create and activate a virtual environment, then install the package and its dependencies:

```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```
python -m face_search.web --port 8511
On Linux or macOS, use `python3 -m venv .venv`, activate with `source .venv/bin/activate`, and run `python -m pip install -e '.[dev]'`.

The default backend is InsightFace ArcFace. Install the InsightFace `buffalo_l` model pack into `~/.insightface/models/buffalo_l/` (the directory should contain its `.onnx` model files) before indexing. Obtain the model pack separately from a trusted source and observe its license. This application checks for local model files and will not fetch them. The configured ONNX Runtime package prefers CUDA when its provider is available and otherwise uses CPU; GPU use requires compatible NVIDIA drivers and CUDA libraries. For strict air-gapped deployment, install Python wheels and the model pack from approved local media.

### Platform notes

- **Windows:** use a supported 64-bit Python. InsightFace and ONNX Runtime wheels are generally the simplest backend path. The optional dlib dependency may require Visual Studio C++ Build Tools and a compatible CMake setup; prebuilt wheels must match your Python version and architecture.
- **Linux:** install the platform's compiler/build tools if pip must build native dependencies. CPU-only ONNX Runtime is sufficient; no CUDA setup is needed.
- **macOS:** use a Python version supported by ONNX Runtime wheels. On Apple Silicon, ensure Python, NumPy, and native packages all use the same architecture. dlib may need CMake and Xcode Command Line Tools.

To use the alternative dlib HOG backend, install its optional extra with `python -m pip install -e ".[dlib]"` and pass `--backend dlib`. dlib installation is platform-sensitive; if a source build fails, install compiler/CMake prerequisites or a matching trusted wheel. The two backends produce incompatible embedding dimensions, so switching backends rebuilds the index.

## Browser UI

For the complete Windows setup and startup walkthrough, see
[startproject.md](startproject.md).

Start the local HTML/CSS/JavaScript interface with:

```powershell
python -m face_search.web --port 8511
```.\.venv\Scripts\python.exe -m face_search.web --port 8511

Then open `http://127.0.0.1:8511`. The browser UI includes a home photo search, an all-photos grid that loads more as you scroll, similarity-grouped face collection, and swipeable photo viewer with likes and feedback. Open a person from Collection to browse that person's photo gallery, select multiple photos, and save them to a chosen folder where supported. Use Download ZIP as an alternative or in browsers without folder-picker support. Person and collection names are editable and stored in the local index database. Face groups are approximate and use a cosine-similarity threshold; review groups and rename them as needed. The Collection screen can update the index and choose InsightFace or dlib. Text search matches collection names first, opening a unique person or showing filtered collection results, then falls back to indexed photo paths. Search also supports uploading or taking a photo; tune similarity and result limit under Search settings. The UI server binds to localhost only; images and embeddings are not sent to a remote service.

The previous Streamlit interface remains available if its optional dependency is installed: `python -m pip install -e '.[ui]'`, then `streamlit run face_search/streamlit_app.py`.

See [architecture.md](architecture.md) for deployment options, current hosting limitations, and a staged frontend/API split plan. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for contribution and vulnerability-reporting guidance.

## Repository and privacy

The project ignores local image collections, SQLite indexes, ONNX model weights, virtual environments, caches, and common local secrets. Review `git status` and inspect all staged files before pushing; ignore rules do not remove files that were already committed or force-added. Do not publish photos, face embeddings, or other personal data.

No project license has been selected. Until a license is chosen, GitHub visibility does not grant other people permission to reuse, modify, or redistribute the code. InsightFace and model-pack licensing is separate.

## Commands

The default database is `~/.face_search/index.sqlite3`. `--db` can select a different SQLite file.

Index or incrementally update a folder (supports jpg, jpeg, png, webp, and bmp):

```text
face-search index --images "C:\Users\me\Pictures" --db .\photos.sqlite3 --workers 2
```

Search by one query photo, interactively choosing a face if multiple are detected:

```text
face-search search --query .\reference.jpg --db .\photos.sqlite3 --threshold 0.45 --top 25
```

Average embeddings from multiple query photos and write machine-readable output; CSV is also available with `--format csv`:

```text
face-search search --query .\ref1.jpg --query .\ref2.jpg --db .\photos.sqlite3 --format json
```

Copy matching images while preserving their collection-relative folders, and create a boxed contact sheet:

```text
face-search search --query .\reference.jpg --db .\photos.sqlite3 --copy-to .\matches --contact-sheet .\matches.jpg
```

Show indexed file/face counts and source/backend metadata:

```text
face-search stats --db .\photos.sqlite3
```

Remove all indexed metadata and embeddings (the original photos are untouched):

```text
face-search clear --db .\photos.sqlite3
```

For a checkout without an installed console script, replace `face-search` with `python -m face_search.cli` after installing the package in editable mode.

## Threshold and accuracy

Cosine scores range from -1 to 1; higher means more similar. The default threshold is 0.45, but the useful value depends on the backend, camera, and collection. Start higher to favor precision, inspect the returned examples, then lower the threshold if true matches are missing. `--top` limits the number of distinct images returned after thresholding. A score is a similarity measure, not a probability or proof of identity.

Face matching is fallible. Lighting, pose, age changes, image quality, occlusion, and detector errors can reduce accuracy. Embedding models can also perform unevenly across demographic groups. Review results manually; do not use this tool for consequential decisions, surveillance, access control, or sole-source identity verification.

## Design decisions

- **Backends:** InsightFace ArcFace is the default for practical embedding quality; its model and ONNX execution are local and CPU-only. dlib/face_recognition remains an optional alternative behind the same `detect()`/`embed()` interface.
- **Index:** SQLite stores file metadata, one row per detected face, normalized float32 embeddings, and oriented-image bounding boxes. SHA-256 is checked alongside modification time and size, so same-timestamp content changes are still detected. SQLite keeps setup simple and is appropriate for local collections; indexing workers compute in separate processes while one parent process writes the database.
- **100k+ images:** use FAISS (or another ANN index) for vector candidate retrieval, retain SQLite as the durable metadata store, and add index versioning/rebuild and recall benchmarks. For a large collection, batch embedding, tune worker count for memory, and persist an ANN index to avoid repeatedly scanning all face vectors.

## Tests

The pytest suite uses synthetic images and a deterministic fake backend; it does not download model weights or require GPU/dlib:

```text
python -m pytest
```#   f i n d y o u r p i c . e x e  
 