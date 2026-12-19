# Launch decisions

Open questions that need a founder/controller ruling before the app is deployed.
Each lists what is true today and the options. Nothing here is decided yet.

## Upload request size (Task 21 review, minor 4)

**Today.** Uploads go through Next.js server actions. The web caps match the
worker's (`web/lib/upload-limits.ts`, `worker/app.py`): at most 20 files of 20 MB
each, so one request can be up to `MAX_REQUEST_BYTES` = 20 × 20 MB + 1 MB ≈ 401 MiB
(421 MB). `web/next.config.ts` sets `serverActions.bodySizeLimit` and
`proxyClientMaxBodySize` to that value.

**Why it matters.**

- Next buffers server-action bodies in memory. Any signed-up trader can send
  that much per request.
- The flow re-sends the files at every step: preview, each source time zone
  change, confirm, and the needs_accounts retry. One upload is several such requests.
- On Vercel, serverless functions accept about **4.5 MB** of request body, so
  larger uploads fail there whatever these caps say.

**Options.**

1. **Lower the web cap** (e.g. 25 MB in total per request) in
   `lib/upload-limits.ts`, and keep the worker's caps as the outer bound. Simple.
   It still doesn't fit Vercel's 4.5 MB unless the cap goes under that, and real
   multi-month exports can be larger.
2. **Upload straight to storage** (e.g. presigned S3/R2/Vercel Blob URLs): the
   browser uploads once, and the web passes a reference to the worker, which
   fetches the files. This removes the body limit from the web tier and stops
   the re-sends. It needs a storage bucket, a retention and deletion policy for
   raw files (today the server never keeps them; delete-all would have to cover
   the bucket), and changes to `docs/worker-contract.md`.
3. **Host the web outside Vercel's function limits** (a container or VM behind a
   proxy with an explicit body cap), keeping today's flow, with a lower cap as in option 1.

**Recommendation for the ruling:** option 1 now (a cap the host accepts), and
option 2 before uploads of real multi-month exports are expected.
