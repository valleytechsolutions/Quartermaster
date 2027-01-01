# Releasing Quartermaster

CardputerZero and the two Waveshare DIY profiles share application source, with separate packages
and release tags. Their published versions can differ. Publish only the platforms included in the
release scope. Existing tag workflows build and publish the artifacts; the distribution status
workflow checks what a user can actually download afterward.

## Prepare once, build the same source

1. Check the current releases, open PRs and branch heads before selecting a newer version. Reuse an
   existing combined release PR and an existing RaspyJack integration PR when they already cover the work.
2. Update `app-builder.json`, `quartermaster/__init__.py`, the changelog and current-version guides.
   Follow [the contribution guide](../CONTRIBUTING.md) to regenerate all tracked screenshots after the
   version change, including the store-size pictures. Commit the complete preparation before running CI.
3. Use the successful **Tests** run for the exact source commit. A success on an earlier commit is not
   release evidence. Fix failures before tagging. Preserve saved configuration and platform boundaries:
   Standard is CardputerZero's default; PALPack is CardputerZero-only; rotation and HG are Waveshare-only.
4. For a combined release, tag the same validated commit as `v<version>` and `pi-v<version>`. For a
   CardputerZero-only release, create only `v<version>` and keep the existing DIY package and image
   versions in the download guides. The existing **Release**, **Raspberry Pi prerelease** and
   **Raspberry Pi images** workflows build their respective platforms. Do not dispatch a second build
   while the first is queued or running. Resume by inspecting its run ID.
5. Keep CardputerZero as GitHub's **Latest** release. Leave DIY marked prerelease until physical acceptance
   supports promotion. Image publication requires both image builds and both emulated boot checks.
   Emulated startup does not verify a physical screen, power delivery, GPS, RTC or RF reception.

Published tags and versioned packages are immutable. A source correction needs a new version; do not
overwrite a package already installed by users. The image workflow has its existing paired replacement
mechanism for monthly OS rebuilds. Keep previous release assets available for recovery.

An image-builder-only failure can be repaired without replacing the tagged application package. Review
and test the builder repair first, then dispatch **Raspberry Pi images** from that validated workflow
commit with the explicit existing Pi tag and `repair_builder: true`. This cannot be combined with
practice mode. The workflow still checks out the application tag and downloads its checksum-verified
published `.deb`. It accepts only the reviewed `tools/build_image.sh` override among inputs that create
image contents; application, packaging, boot-test and other image inputs must match the tag. Test,
documentation, repair-workflow and verifier changes are permitted as separate release tooling.

Both images and both boot checks must pass before publication. The paired image release includes
`image-build.json`, recording the unchanged app tag/commit and package checksum separately from the
builder/workflow commit, run ID and image checksums. The distribution verifier validates this receipt
and the successful image, boot and publication jobs from that same run. A failed repair run publishes
no images. Never move the application tag, replace its `.deb`, or treat this repair as new hardware
acceptance. Ordinary tag-triggered and scheduled builds retain their existing source path.
Consequently, rebuilding an existing repaired tag requires `repair_builder` again: a default monthly
run still uses that tag's original builder. A later application release can carry the corrected builder
in its own immutable tag and return to the normal rebuild path.

## Publish each destination

- **Stock CardputerZero:** use the official AppBuilder `czdev publish` workflow with the checksum-verified
  CardputerZero release package. Follow its submission through validation, merge and deployment. A PR
  alone does not mean the package is live. Existing package updates normally merge automatically.
- **Gh0st OS 0.6.0 and newer:** verify the direct M5 registry and its package download after stock
  deployment. These versions read the [M5 registry directly](https://github.com/therezor/CardPuterZeroOS/blob/v0.6.0/crates/gh0st-core/src/registry.rs).
  The device may need Store refresh before offering the update.
- **Older Gh0st OS:** check the separate signed catalog. If stale, update the existing catalog refresh
  request with the new official package URL, size and SHA-256. Its maintainer runs the signing workflow.
  Never report a requested refresh as live availability. Keep the direct CardputerZero package and
  installation guide available during this interval.
- **Wiki:** update the current installation/version pages and hardware guides after their downloads
  exist. Read back the published pages; web caches can briefly show an earlier revision.
- **RaspyJack:** update the existing integration PR with the exact released source, provenance and
  licenses. Run its launcher tests and both package builds. Compare installed file contents, permissions,
  owners and control files with the standalone packages; archive timestamps can differ. Upstream merge
  and physical acceptance are separate from this verification.

Stock deployment can retire its old package URLs before the legacy Gh0st catalog refreshes. The direct
M5 registry and stock website can also have different cache lifetimes. Check and report all three feeds.

## One distribution check

For an aligned CardputerZero and DIY release, run this from a checkout containing the tool:

```sh
python tools/release_status.py --version 1.5.18 --json build/release-status.json --markdown build/release-status.md
```

This command assumes both platforms use the specified version. The 1.5.20 CardputerZero release keeps
DIY downloads at 1.5.18. Verify the requested CardputerZero destinations and the existing DIY links
separately; do not publish a new Pi package or image to make the combined-version check pass.

Use `--download-images` once when accepting newly published images to stream and hash their full bytes.
Without it, the report explicitly says image metadata only: it compares GitHub digests, SHA-256 sidecars,
download sizes and Raspberry Pi Imager URLs/hashes. Packages and the stock primary download are fetched
in either mode. A read-only `GH_TOKEN` or `GITHUB_TOKEN` is optional for API rate limits; do not put a token
in a command, source file or report.

The same check is available under **Actions > Release distribution status > Run workflow**. Enter the
published version and optionally enable full image downloads. Its summary and downloadable JSON show
each destination separately. It needs only the workflow's built-in read permissions and publishes nothing.

| Result | Meaning |
| --- | --- |
| PASS | The named software/download check completed successfully. |
| PENDING | A required artifact, workflow or external catalog update is not available yet. |
| FAIL | Published evidence disagrees: for example, a wrong checksum, source tag or Imager URL. |
| UNKNOWN | A request failed or its format could not be verified; this is not a pass. |

Exit status is **1** for any integrity failure, **2** for incomplete or unknown owned-release checks,
and **0** when owned-release checks pass. Exit 0 can still include pending or unreachable external stores:
read the rows before announcing availability. The tool does not verify Gh0st's cryptographic signature,
regional mirrors, physical hardware, wiki content or upstream PR acceptance.

## Resume and finish

Use live release assets, workflow runs, submissions and catalog versions as the record of completed
steps. Keep a private receipt of the source commit, run IDs, store submission and upstream PR. Resume only
the missing step; a pending maintainer response is not a reason to rebuild or republish working artifacts.
Stop a one-time scheduled release after this attempt, report the actual live/pending destinations and
remove its one-time schedule. Future publication requires a new release request.
