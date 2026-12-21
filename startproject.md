# Start Local Face Search on Windows

Follow these steps from a PowerShell terminal to set up and run the browser app.
Run the commands from the project root: the `ceremony` folder containing
`pyproject.toml`.

## 1. Open the project folder

If the terminal is not already at the project root, run:

```powershell
Set-Location "C:\Users\shubh\OneDrive\Desktop\Projects\ceremony"
```

For a copy of the project in a different location, replace that path with your
project's folder.

## 2. Check Python

Python 3.10 or newer is required. Python 3.11 is a good choice for installing
the native machine-learning dependencies on Windows:

```powershell
py -3.11 --version
```

If that command is not found, install 64-bit Python 3.11 and reopen PowerShell.

## 3. Create and activate a virtual environment

Create the environment once:

```powershell
py -3.11 -m venv .venv
```

Activate it whenever you open a new terminal for this project:

```powershell
.\.venv\Scripts\Activate.ps1
```

The terminal prompt should now begin with `(.venv)`.

## 4. Install the project

Run these commands while the virtual environment is active:

```powershell
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

This installs the project and its Python dependencies into `.venv`.

## 5. Install the local face-recognition model

Before indexing or searching with the default InsightFace backend, install the
InsightFace `buffalo_l` model pack separately. Place its `.onnx` model files in:

```text
%USERPROFILE%\.insightface\models\buffalo_l\
```

The application does not download model files at runtime. Get the model pack
from a trusted source and follow its license. The app can start without the
model, but face indexing and searches that use InsightFace need it.

## 6. Start the browser app

From the project root, with `.venv` active, run:

```powershell
python -m face_search.web --port 8511
```

Keep this terminal open while using the app. Then open
<http://127.0.0.1:8511> in your browser. The included sample photos are in the
project's `images\` folder; use **Collection** and **Update index** to index the
default collection.
If port 8511 is already in use, start the app on another port, for example:

```powershell
python -m face_search.web --port 8512
```

In that case, open <http://127.0.0.1:8512> instead.

## 7. Stop and restart

To stop the server, focus its PowerShell window and press **Ctrl+C**. To run it
again later, open PowerShell, return to the project root, activate `.venv`, and
repeat the command in step 6.

## Troubleshooting

- **`python` is not found:** activate `.venv` as in step 3, or run
  `.\.venv\Scripts\python.exe -m face_search.web --port 8511` directly from the
  project root.
- **The port is unavailable or access is denied:** another process may already
  be using that port. Try `--port 8512` and open the matching URL.
- **The camera is unavailable:** open the app at `http://127.0.0.1:8511` (or
  `localhost`), allow camera access in the browser, and wait for the preview
  before taking a photo. Camera access requires localhost or HTTPS.
- **Indexing reports a missing model:** confirm the `buffalo_l` `.onnx` files
  are in `%USERPROFILE%\.insightface\models\buffalo_l\`.
- **PowerShell blocks activation:** use the direct `.venv` Python command shown
  above; it does not require activating the environment.

The app binds to localhost. Photos and embeddings remain on this machine.
