# Signed XBPS repository (x86_64)

Publication is manual, uses only admissible x86_64 packages from Check build,
and never executes package code. Build jobs use disjoint groups of source
packages for every architecture. The x86_64 group manifests are verified and
assembled into the canonical `packages-x86_64` artifact; other outputs remain
in the individual group artifacts. A full matrix must pass for the selected
sources, including manual builds with an explicit package list and
`architectures=all`. An older main SHA is accepted only
when it is an ancestor and its package/build tree is identical: differences are
limited to the explicit publication, fixture/test, and generated documentation
paths in release.py. Current main is rechecked before promotion. The initial
snapshot requires all source packages; subsequent snapshots require all changed
sources since the previous snapshot, or all sources after shared build changes.

## One-time owner setup

In Settings → Environments create **xbps-publication**. Restrict its deployment
branches to main, add an authorized required reviewer, and do not bypass the
review. If you are the sole owner/reviewer, allow self-review. Never put the key
in repository secrets, source files, PRs or chat.

On a trusted local machine, outside the Git checkout:

```sh
umask 077
openssl genrsa -traditional -out xbps-private.pem 3072
openssl pkey -in xbps-private.pem -pubout -out xbps-public.pem
sha256sum xbps-public.pem
ssh-keygen -i -m PKCS8 -f xbps-public.pem > xbps-public.ssh
ssh-keygen -l -E md5 -f xbps-public.ssh
```

Record the SHA256 of the public PEM and the XBPS/OpenSSH MD5 fingerprint
independently. Keep the private key offline in a secure backup. In the environment
(not repository-wide), set secret `XBPS_SIGNING_KEY` to the complete private PEM
and variable `XBPS_PUBLIC_KEY_SHA256` to the 64 lowercase hex characters of the
public PEM SHA256. The MD5 fingerprint is for XBPS's import prompt, not the
cryptographic verification of release assets.

## Publish

1. Select the successful **Check build** run on accepted main. Run **Publish
   XBPS repository**, branch main, with its numeric `build_run`, leaving both
   checkboxes unchecked. For a manual build, select all architectures and at
   least all sources changed since the previous snapshot. Validation rejects PR,
   incomplete architecture matrices, stale or corrupt builds.
2. Perform appropriate runtime acceptance on a disposable x86_64 Void system
   using the verified packages from the validation run. If needed, use
   `gh run download VALIDATION_RUN_ID -n publication-input-x86_64 -D ./accepted-packages`,
   index the local directory using `xbps-rindex -a ./accepted-packages/*.xbps`
   and install/test the affected packages from this local repository. No need to
   perform another CI build merely for publication.
3. Dispatch the same workflow with the same build run ID and both `publish`
   and `runtime_accepted` checked. Approve the protected environment only after
   checking the run, attempt and manifest SHA256 against the runtime-tested
   validation result. The job rechecks the input and
   source coverage before signing.
4. Verify the resulting release and the configured client, including installation
   or update and the key identity. The repository URL is constant.

```sh
echo 'repository=https://github.com/okedokii/void-packages-extra/releases/latest/download' |
  sudo tee /etc/xbps.d/20-void-packages-extra.conf
sudo xbps-install -S
sudo xbps-install PACKAGE
sudo xbps-install -Su
```

Replace PACKAGE with an actual published package. On first sync, compare the
displayed XBPS fingerprint with the one recorded during key creation; accept
only if it matches. Do not disable signature verification. Clients do not
download or unpack Actions artifacts during ordinary use.

## Snapshot and rollback

The staged signed manifest, package checksums/signatures and exactly one
x86_64-repodata are verified before publication. A draft receives all files
first; then the tag URL is checked before latest is assigned. Previous snapshots
are left intact (at least two when there are two); the new snapshot also
contains the previous active versions of still-eligible packages, without
indexing them. A removed/restricted package is not carried forward. The same
filename with a different checksum is rejected; bump the package revision if
the binary intentionally changed. Upload failure leaves the previous latest
untouched; failure during promotion attempts to restore the previous latest.
An incomplete draft is safe to remove manually. No automatic release deletion.
Do not change main or release settings concurrently with publication. GitHub
redirect/cache updates are not strictly atomic.

To restore an intact previous release, first verify its tag and signed snapshot,
then (as an authorized maintainer):

```sh
repo=okedokii/void-packages-extra
tag=xbps-PREVIOUS_RUN-PREVIOUS_ATTEMPT
id=$(gh api "repos/$repo/releases/tags/$tag" --jq .id)
gh api -X PATCH "repos/$repo/releases/$id" -f make_latest=true
```

Check the latest URL and run `sudo xbps-install -S` on clients. This changes
the repository index, not installed versions; downgrades must be deliberate.
If rollback follows a first-publication failure, there is no previous release.

For planned key rotation, record the old public PEM SHA256, generate a new RSA
key and independently distribute the new fingerprints. Set the environment
variable `XBPS_PREVIOUS_PUBLIC_KEY_SHA256` to the old fingerprint, update the
normal fingerprint and private key to the new ones, then publish an accepted
snapshot. This verifies old assets with the old pinned key and re-signs packages
with the new key. After successful client acceptance remove the temporary
variable. Clients must resync and explicitly trust the new key; rollback to an
old signed snapshot requires trust in its old key. Never bypass verification if
the previous key cannot be authenticated.
