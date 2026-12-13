# fullio: the replacement portfolio

A one-page static portfolio generated from the brand source of truth (`brand/brand.yaml`) by
`elastic_match/site.py` and the Jinja2 templates in `templates/site/`. It replaces
`portfolio/developerFolio` (milestone M7, spec 5.4; stack and host are still spec Q9).

- Plain HTML and CSS. No JavaScript and no Node build step, so it runs on any static host.
- Every fact on the page comes from `brand.yaml`. The templates hold only headings and labels.
- Only the brand's **public** contact fields are rendered (email, phone, city, http(s) links).
  The private block is never passed to the templates, and the street address is never shown.
- Each fact element carries `data-fact="<brand id>"`, and the page has
  `<meta name="brand-version">`, so the drift checker can compare the live site with the brand.

## Build and preview

    python -m elastic_match.site build                      # brand/brand.yaml -> portfolio/fullio/dist
    python -m elastic_match.site build --file F --out DIR   # another brand file or output folder
    python -m elastic_match.site serve [--port 8000]        # build, then preview at http://127.0.0.1:8000/
    python -m elastic_match.site serve --no-build           # preview the existing build as-is

`dist/` holds `index.html`, `style.css`, `.nojekyll` (GitHub Pages serves the files as they are)
and `manifest.json`: the brand file's version hash, the fact IDs the page renders, the public
contact fields shown and a SHA-256 for each file. The `brand_changes` audit and the drift checker
refer to it.

The unapproved draft (`brand/brand.draft.yaml`) is refused for `dist/`. To look at it, build it to
a scratch folder with `--out`.

The build only deletes a folder that is empty or holds a previous build (one with `manifest.json`).

`dist/` is git-ignored. It is built from `brand.yaml`, which is itself local and git-ignored, so
committing the output here would only add a second copy that drifts. What gets deployed is a
reviewed build, copied out (see below).

## Deploying (needs owner approval)

These are notes only. Nothing is deployed until the owner approves a specific build. Each deploy
is logged in `brand_changes` with the `manifest.json` of the build that went out.

Before a deploy: build from the approved `brand.yaml`, preview it, review the diff against the
live site (or the last deployed manifest), and get the owner's explicit OK.

GitHub Pages options:

1. **User site repo** (`<user>.github.io`, public): copy `dist/` to the repo root and push.
   This gives the cleanest URL, and the build stays on this machine. Recommended.
2. **Separate public project repo** (for example `portfolio`) with Pages set to "deploy from a
   branch" (`main`, `/`, or a `gh-pages` branch). URL: `<user>.github.io/portfolio/`. The site uses
   relative paths, so it works under a subpath without changes.
3. **GitHub Actions from this repo**: not possible as things stand. `brand.yaml` isn't
   committed (PII, spec Q4), and Pages on a private repo needs a paid plan. Only revisit this if
   Q4 moves the brand to a private repo and a workflow pushes only `dist/` to a public one.

A custom domain needs a `CNAME` file in the deployed folder. Add it at deploy time, not here.

### developerFolio redirect plan

The old site is served from developerFolio's `gh-pages` branch at `<user>.github.io/developerFolio/`.
After the new site is live and approved:

1. Disable developerFolio's `deploy.yml` workflow (its weekly cron would otherwise rebuild the
   old site).
2. Replace the `gh-pages` contents with a single `index.html` and a `404.html` that redirect to
   the new URL: `<meta http-equiv="refresh" content="0; url=NEW_URL">` plus
   `<link rel="canonical" href="NEW_URL">` and a plain link for no-meta clients. GitHub Pages can't
   send real 301s, so this is the standard workaround.
3. Remove the published `resume.pdf` from the old repo (spec 2.5, Q3). It will stay in the git
   history unless that history is rewritten, which is the owner's call.
4. Later, archive the repo (or delete it, which ends the redirect too).

Each of these steps is a public action and needs its own approval.
