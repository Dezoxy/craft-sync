# Craft Sync

Publish selected Markdown files and Structurizr C4 views from GitHub Actions to existing Craft pages. GitHub owns the source. Each manifest entry owns one text block on a designated page. People can maintain notes in sibling blocks and keep linking to the same page.

## Preview from a caller

1. Copy [the manual caller](examples/caller.yml) to `.github/workflows/craft-preview.yml` in a public or private repository. Review the pinned publisher commit before adopting it. Update the full 40-character SHA after reviewing later changes. The job checks out its implementation at the called workflow SHA and its inputs at the caller commit. This requires GitHub.com workflow identity contexts. [GitHub workflow contexts](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts)
2. Create `craft-sync.json` using [the synthetic manifest](examples/manifest.json). Paths are relative to the caller checkout. Give each entry a unique key and a Markdown file. For a diagram, also specify the standalone workspace DSL and exact view key. The Markdown is the human-readable synopsis.
3. Run **Preview Craft content** from Actions. Preview reads the exact mapped sources, renders requested PNGs, and reports counts. Missing files, unsupported paths, invalid configuration or missing views fail the job. No Craft credentials are needed. A preview checks source coverage only.

## Configure a publishing caller

Create a **Selected Documents** API connection with read/write access to only the intended Craft documents. Keep those documents private when publishing private inputs. Inside each destination page create a disposable text block, then obtain its ID and its parent page ID from the connection’s structured `GET /blocks?id=…&maxDepth=1` response. Keep human notes in other blocks. Use a separate page per entry and a single caller per destination. [Craft Selected Documents API](https://connect.craft.do/api-docs/documents/)

Store the following JSON as a GitHub Actions secret named `CRAFT_CONNECTION` in the caller. The values below are placeholders. Treat the entire URL as a credential. If the connection uses a bearer token, add a `token` field. For an organization secret, restrict repository access to the selected callers. [GitHub Actions secrets](https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions)

```json
{
  "url": "https://connect.craft.do/links/EXAMPLE/api/v1",
  "targets": {
    "guide":   {"page": "example-guide-page", "block": "example-guide-body"},
    "context": {"page": "example-context-page", "block": "example-context-body"}
  }
}
```

To opt in after reviewing a preview, use this job in a manually dispatched caller workflow with `permissions: {contents: read}`. Apply accepts pushes or manual runs on the caller’s default branch. Protect that branch and restrict who can change the manifest, workflow and source. Pass the named secret explicitly. [GitHub reusable workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows)

```yaml
jobs:
  publish:
    uses: Dezoxy/craft-sync/.github/workflows/publish.yml@9768896b552612cbaac4d50b18360fdb7be684b2
    with:
      manifest: craft-sync.json
      apply: true
    secrets:
      craft_connection: ${{ secrets.CRAFT_CONNECTION }}
```

For publishing after merges, change the caller trigger to `on: {push: {branches: [main]}}` after validating the destination. Substitute the actual default branch. Each push rechecks the allowlist, so a rename or removed source is visible as a coverage error.

The job uses an ephemeral GitHub-hosted runner. Caller content and the manifest stay in the caller’s run and the configured Craft destination. The renderer sees a disposable directory containing only the selected DSL, has outbound networking disabled, and receives no Craft secret. Run output reports the count of unmapped README/docs Markdown files and the count of other PNGs (including legends) omitted from each view export. The workflow uploads no artifacts and uses no shared cache.

## What gets updated

- All local inputs and remote mappings are checked before any write. The publisher compares the managed text block’s Markdown and updates changed blocks by ID. Updating that block replaces its text, including edits people made inside it.
- For a diagram, Structurizr exports a PNG. The publisher creates a child revision page for the renderer version, view and workspace content, uploads the PNG there, and then updates the stable synopsis with a link to the revision. A changed synopsis alone reuses the image. An edit elsewhere in the same DSL can create a new revision. The reserved `Diagram <hash>` pages are publisher-owned. Earlier revisions remain accessible. [Structurizr export](https://docs.structurizr.com/export) · [Playwright-enabled binary](https://docs.structurizr.com/binaries) · [Craft block links and uploads](https://connect.craft.do/api-docs/documents/)
- Removing a mapping leaves its page, text and images in Craft. After an interruption, inspect the affected page and run the current default-branch commit. Apply checks the caller’s default-branch name and current SHA immediately before publishing. A stale run skips the write step. A current run rereads managed state, resumes an empty image revision, and reuses an already uploaded image. Ambiguous revisions, missing blocks and unexpected response shapes stop the run. Earlier pages may have been updated when a later write fails. Each caller has separate preview and apply queues. Keep one publishing repository per destination.
- Coverage is explicit. Unlisted files and views are outside the manifest. There is no recursive Markdown discovery, relative asset upload, link rewriting, interactive diagram, theme download, multi-file DSL, or round-trip editing. Markdown is sent to Craft as text-block Markdown. Complex constructs depend on Craft’s parser. If its returned Markdown differs, apply stops for inspection. Text and DSL sources are limited to 1 MiB each and exported images to 10 MiB.

## Run the synthetic checks

```sh
python3 -m unittest discover -s tests -v
ruby tests/workflow_test.rb
python3 -I publisher.py prepare --root . --manifest examples/manifest.json --stage /tmp/craft-preview-example
```

Use a fresh staging path for each run. Diagram rendering requires Docker and pulls the pinned Structurizr Playwright image on first use. CI invokes the reusable workflow with the same synthetic manifest. The API tests use an in-memory double and mocked HTTP transport. Live Craft formatting, authentication, uploads and link navigation require validation in a dedicated test document before adoption.
