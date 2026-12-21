# Architecture and deployment

## Current application

Find Your Pic indexes an authorized photo folder, stores file metadata and face embeddings in SQLite, and searches that index using a face detected in a reference photo. The browser UI is plain HTML, CSS, and JavaScript.

```text
Browser
  ├── HTML/CSS/JavaScript
  └── /api/* requests
         │ same origin today
         ▼
Python HTTP server (face_search.web)
  ├── Photo indexing (face_search.index)
  ├── InsightFace or optional dlib backend
  ├── Query embedding + cosine search (face_search.search)
  ├── SQLite metadata and face embeddings
  └── Original images read from the local filesystem

Local persistent data
  ├── ~/.face_search/index.sqlite3
  ├── indexed photos
  └── ~/.insightface/models/buffalo_l/ (InsightFace model pack)
```

## Search-only deployment: reuse the existing embeddings

The photo collection is fixed and already indexed. **The corpus does not need to be re-embedded for every deployment or search.** Copy/import the existing database's face rows and vectors once, retaining the bounding boxes and backend identity. On each image search, the API only needs to:

1. Detect and embed the face in the uploaded reference image.
2. Compare that one query vector with the already-stored collection vectors.
3. Return matching photo keys, scores, and bounding boxes.

At the current scale of roughly 4,500 indexed faces, a regular cosine scan should be a reasonable first version. Measure before adding pgvector or another vector engine. The query backend/model must be compatible with the index's backend/model; changing the index backend would require rebuilding the corpus embeddings.

### Suggested cloud layout

```text
Browser
  ├── Cloudflare Pages: static frontend
  ├── Cloudflare R2 private bucket: original photos + display thumbnails
  └── Google Cloud Run: Python search API (CPU; scale down when idle)
        ├── InsightFace model: query photos only
        ├── one-time imported face vectors and metadata
        └── authenticated matching photo object keys

Supabase Postgres (or another durable database)
  └── imported face vectors, boxes, photo keys, labels, feedback
```

Suggested responsibilities:

- **Frontend — Cloudflare Pages:** serves the static interface. It does not run face recognition or need access to the user's computer. Add a configurable API base URL; current requests are relative same-origin paths.
- **Photo storage — Cloudflare R2:** upload the existing collection once and store opaque object keys in the index. Keep the bucket private. Use the API to authorize image requests or issue short-lived signed URLs. Generate small display thumbnails once from the same originals for the All/Collection grids; this is image resizing, not face-embedding generation. Load originals for the viewer.
- **Existing index — durable DB:** migrate the existing SQLite face/file rows once to a persistent database. Supabase Postgres is one possible hosted option; pgvector is optional at this corpus size. Metadata edits (person names, collection title, feedback) also need durable storage. Keep a source backup until the migrated index has been verified.
- **API/inference — Cloud Run:** run the Python API on CPU for query-face detection and embedding, then search the stored vectors. Bundle/install model weights during deployment and load the model once per service process; do not download weights at request time. A service that scales to zero can have a cold start while Python and model weights load. A free GPU is not assumed.

The API still does inference for each uploaded reference photo, but it does **not** recompute embeddings for the whole library. Do not expose the current local API publicly without the changes below.

### Storage reality check

Cloudflare R2 currently lists a free allowance of 10 GB-month of Standard storage, monthly request allowances, and free internet egress; verify the live quota before deployment: [R2 pricing](https://developers.cloudflare.com/r2/pricing/). Five sampled originals averaged about 8.3 MB. If that sample is representative, 1,173 originals would occupy about 9.7 GB before thumbnails or growth. This is only an estimate; measure the full library. If it exceeds the free allowance, either pay for storage or decide whether compressed/resized copies are acceptable in place of keeping every original in cloud storage.

Cloud Run's free CPU/request allowances can make a low-traffic CPU-only prototype inexpensive, but no free-tier provider guarantees that this entire stack will remain free. Cold-start time, outbound image delivery, storage, database quotas, and model/container size all matter. Set budget alerts and check each provider's current terms. Cloud Run pricing: [Google Cloud Run pricing](https://cloud.google.com/run/pricing#free-tier). Cloudflare's static Pages limits: [Pages limits](https://developers.cloudflare.com/pages/platform/limits/).

## Changes required before splitting hosts

The current application is a trusted local app, not a hosted multi-user service:

- It serves UI and API from one origin and has no API-origin configuration or CORS.
- It intentionally binds to loopback and uses Python's standard-library development server.
- It has no authentication, user separation, or authorization. API clients can supply database and collection paths.
- Image endpoints read local files; hosted storage must use authorized object keys instead.
- Uploaded query embeddings are held in process memory, not shared across instances.
- Indexing runs synchronously, although a fixed-corpus search deployment can disable indexing after its one-time import.

Before internet deployment:

1. Add frontend API-base configuration and exact-origin CORS.
2. Add authentication and authorization. Derive the user's index and object prefix from their authenticated identity; never trust a submitted filesystem/database path.
3. Import existing embeddings once and verify counts, dimensions, backend, sample searches, and photo-to-key mappings.
4. Move photos to private object storage; implement authorized thumbnails/original retrieval.
5. Use a production server with health checks, platform port binding, request-size limits, rate limits, and safe logs.
6. Keep the model initialized once per API process. Store feedback/labels and migrated vectors durably.
7. Back up and test restore of database and photo objects before retiring the local source.

## Optional later scaling

- Add an indexing job only if new or changed photos are later added. Initial migration and embedding creation can be performed offline once.
- Add a background queue only if query processing or future indexing needs exceed synchronous request limits.
- Add pgvector/ANN only after measured vector-search latency warrants it.
- Use thumbnails for grids and fetch originals only for the selected viewer image.

## Deployment checklist

- [ ] Choose private single-user, household, or multi-user access; implement authentication before remote personal-photo access.
- [ ] Keep images, databases, and model weights out of Git.
- [ ] Measure collection storage size; verify free-tier limits and configure budget alerts.
- [ ] Migrate and verify the existing face vectors once; do not regenerate the corpus embeddings unnecessarily.
- [ ] Confirm query model/backend compatibility with the existing index.
- [ ] Keep photo objects private and test signed/authenticated image access.
- [ ] Test HTTPS, query-photo detection, search latency including cold starts, result thumbnails, labels, feedback, and restore.
- [ ] Review face matches manually; embeddings and similarity scores are not proof of identity.

## Licensing

No repository license is selected. Choose one before accepting outside contributions or granting reuse permissions. Check dependency and model-pack licenses separately; a project license does not grant rights to photos or model weights.
