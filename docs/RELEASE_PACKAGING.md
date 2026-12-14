# Validate a checkout release before tagging

Run the distribution checks on the final candidate after SDK postprocessing and
signing, before committing the new binary or creating its release tag.

```sh
python3 ci_scripts/validate_release.py --verify-signatures
python3 ci_scripts/test_validate_release.py
pod lib lint ReepayCheckoutSheet.podspec --allow-warnings
```

The integrity check runs `codesign --verify --strict --all-architectures` on
sealed framework bundles. Unsigned CI frameworks are supported, including
universal simulator binaries combining an unsigned Intel slice with an Apple
Silicon linker ad-hoc signature. These have no resource seal. An ordinary signed
framework with a missing seal fails validation. Check the publisher identity separately in the signing environment.

CI runs the integrity check for changes under `ReepayCheckoutSheet/`, every tag,
and manual dispatch. The default validator checks metadata, manifests and physical
binary slices, so podspec or documentation PRs can run against historical
artifacts without claiming their signatures are valid. Run the local strict check and binary PR checks before tagging.

## Stage the next release

Set the new version in the SDK source first. Build the final candidate with its
normal signing configuration using `./build.sh` in `reepay-ios-checkout-sheet`.
`CODE_SIGNING_ALLOWED=NO ./build.sh` produces an unsigned CI candidate. For signed
output, postprocessing must preserve or recreate the final resource seal using
the original signing identity. Complete all file changes before signing.

The following stages a committed distribution manifest and a newly built
candidate without replacing the currently tracked binary. Set the three checkout
paths and the intended next version before running the commands.

```sh
DIST_REPO=/path/to/reepay-ios
SDK_REPO=/path/to/reepay-ios-checkout-sheet
DEMO_REPO=/path/to/reepay-checkout-demo-app-ios-swift
NEXT_VERSION=1.1.13
STAGED_RELEASE=$(mktemp -d)
git -C "$DIST_REPO" archive HEAD Package.swift ReepayCheckoutSheet.podspec VERSION LICENSE ci_scripts |
  tar -xf - -C "$STAGED_RELEASE"
printf '%s\n' "$NEXT_VERSION" > "$STAGED_RELEASE/VERSION"
(cd "$STAGED_RELEASE" && ./ci_scripts/update_version.sh)
mkdir -p "$STAGED_RELEASE/ReepayCheckoutSheet"
ditto "$SDK_REPO/build/ReepayCheckoutSheet.xcframework" \
  "$STAGED_RELEASE/ReepayCheckoutSheet/ReepayCheckoutSheet.xcframework"
python3 "$STAGED_RELEASE/ci_scripts/validate_release.py" --verify-signatures
(cd "$STAGED_RELEASE" && pod lib lint ReepayCheckoutSheet.podspec --allow-warnings)
"$DEMO_REPO/scripts/verify-candidate.sh" "$STAGED_RELEASE" \
  "$STAGED_RELEASE/ReepayCheckoutSheet/ReepayCheckoutSheet.xcframework"
```

The source framework versions must match the selected release version.
The commands above use `1.1.13` as an example. Keep the staged directory
for review. Only transfer the verified candidate into a new release change and
rerun strict validation after the transfer and before tagging.

## Historical 1.1.12 integrity finding

Both frameworks in the 1.1.12 tag fail the following checks.

```sh
codesign --verify --strict --verbose=4 \
  ReepayCheckoutSheet/ReepayCheckoutSheet.xcframework/ios-arm64/ReepayCheckoutSheet.framework
codesign --verify --strict --verbose=4 \
  ReepayCheckoutSheet/ReepayCheckoutSheet.xcframework/ios-arm64_x86_64-simulator/ReepayCheckoutSheet.framework
```

Both report `a sealed resource is missing or invalid`. The detailed diagnostics
identify modified architecture-specific `.abi.json` resources and missing
architecture-specific `.swiftmodule` files. Keep the historical release intact and validate a freshly packaged
candidate before publishing a new version.
