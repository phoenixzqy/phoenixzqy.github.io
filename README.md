# Qiyu Zhao — apps and portfolio

Source for [phoenixzqy.github.io](https://phoenixzqy.github.io/), a static app
catalog with downloads and documentation. The résumé and portfolio are at
[/about/](https://phoenixzqy.github.io/about/).

## Apps

| App | Description |
| --- | --- |
| [BPlayer](https://phoenixzqy.github.io/apps/app/?id=bplayer) | A local-first audiobook player. |
| [zai](https://phoenixzqy.github.io/apps/app/?id=zai-cli) | A workspace for coding agents, with terminal and browser interfaces. |
| [zai-editor](https://phoenixzqy.github.io/apps/app/?id=zai-editor) | A terminal code editor. |
| [zai-gitter](https://phoenixzqy.github.io/apps/app/?id=zai-gitter) | A terminal Git review tool. |
| [zai-codex](https://phoenixzqy.github.io/apps/app/?id=zai-codex) | A customized Codex build with GitHub Copilot subscription support. |

App pages list available packages, installation instructions, and documentation.
This repository hosts the website and release metadata; app source and builds
are maintained separately.

## Local development

The site uses plain HTML, CSS, and JavaScript. **No site build is required.**
Use Node.js 24.21.0 or a newer 24.x release, and Python 3 for the local server.
With nvm:

```sh
nvm install
nvm use
npm ci
npm run hooks:install
npm start
```

Open <http://127.0.0.1:4173>. GitHub Pages serves the files as-is with `.nojekyll`.

## Repository layout

- `index.html`: app catalog homepage; `/apps/` is a compatible alias.
- `about/index.html`, `styles.css`, `script.js`: résumé and portfolio.
- `apps/catalog.json`, `apps/locales.js`: app content and UI translations.
- `apps/media/<app-id>/`: app screenshots, videos, and artwork.
- `apps/docs/`: generated user-documentation mirrors.
- `releases/<app-id>/latest/manifest.json`: current release metadata.
- `install/templates/`: installer and uninstaller templates.
- `scripts/`, `tests/`: maintenance tools and automated checks.

## Local validation

```sh
npm run validate:apps                       # Catalog, manifests, local packages
npm run test:unit                           # Node tests
npx playwright install --with-deps chromium webkit
npm test                                   # Full suite, including browser/PDF checks
```

The pre-push hook installed above selects checks for every outgoing commit:
contributor prose runs hook regression tests; mirrored docs also run metadata,
integrity, and privacy checks; code or unclassified changes run the full suite.
It requires a clean worktree and outgoing tips matching HEAD. Stop the local
preview server and commit intended changes before pushing. See
[contributor instructions](AGENTS.md#local-checks) for focused checks.

## Publish the website

GitHub Pages publishes the repository root from `main`. Commit and push the
validated changes to `main`, then check the `pages-build-deployment` workflow.
Keep the public tree limited to static site files and approved release assets.

## Release apps

Follow the [publishing contract](releases/README.md) for package layout,
manifests, checksums, signing notices, and public download verification.

1. Build approved packages in the app's source repository using its release tools.
2. Publish immutable versioned assets and update the app's latest manifest with
   the final URLs, sizes, and SHA-256 checksums.
3. If installer templates change, run `npm run build:installers`; do not edit the
   generated installers directly. Sync documentation using the
   [docs mirror workflow](.github/skills/app-docs-sync/SKILL.md).
4. Run `npm run validate:apps` and the applicable checks, then commit and push
   the website changes to `main`.
5. Verify the Pages deployment and public package downloads before announcing
   the release.

The [scripted release guide](scripts/app-release/README.md) covers the release
commands for all five apps. For zai-codex, also follow its
[release instructions](releases/zai-codex/README.md); its source branch is
`zai-codex`, while this website publishes from `main`.
