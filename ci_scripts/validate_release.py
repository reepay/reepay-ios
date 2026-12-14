#!/usr/bin/env python3
"""Validate the distribution manifest and every advertised consumer binary slice."""

import argparse
import json
import plistlib
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
NAME = "ReepayCheckoutSheet"
FRAMEWORK = f"{NAME}.framework"
BUNDLE = f"{NAME}/{NAME}.xcframework"
EXPECTED = {
    "ios-arm64": (None, {"arm64"}, "IOS", "iphoneos"),
    "ios-arm64_x86_64-simulator": (
        "simulator", {"arm64", "x86_64"}, "IOSSIMULATOR", "iphonesimulator"
    ),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True)


def plist(path):
    with path.open("rb") as source:
        return plistlib.load(source)


def verify_signature(framework):
    if not (framework / "_CodeSignature").exists():
        for arch in run("xcrun", "lipo", "-archs", str(framework / NAME)).split():
            signature = subprocess.run(
                ["codesign", "--display", "--verbose=4", "--architecture", arch, str(framework)],
                capture_output=True, text=True)
            unsigned = signature.returncode and "code object is not signed at all" in signature.stderr
            linker_signed = (signature.returncode == 0 and
                             "linker-signed" in signature.stderr and
                             "Signature=adhoc" in signature.stderr and
                             "Sealed Resources=none" in signature.stderr)
            require(unsigned or linker_signed,
                    f"{framework}/{arch}: missing resource seal for a signed framework")
        print(f"Unsigned CI framework: {framework.name}")
        return
    subprocess.run(["codesign", "--verify", "--strict", "--all-architectures", str(framework)],
                   check=True)
    print(f"Verified sealed framework: {framework}")


def validate(verify_signatures=False):
    version = (ROOT / "VERSION").read_text().strip()
    require(re.fullmatch(r"\d+\.\d+\.\d+", version), "VERSION must be a release version")
    package = json.loads(run("swift", "package", "dump-package"))
    targets = [target for target in package["targets"] if target["name"] == NAME]
    require(len(targets) == 1, "SwiftPM must declare one checkout target")
    require(targets[0]["type"] == "binary" and targets[0]["path"] == BUNDLE,
            "SwiftPM must consume the packaged XCFramework")
    require(any(product["name"] == NAME and product["targets"] == [NAME]
                for product in package["products"]), "SwiftPM checkout product is missing")
    require(any(platform["platformName"] == "ios" and platform["version"] == "15.0"
                for platform in package["platforms"]), "SwiftPM must support iOS 15")

    spec = json.loads(run("pod", "ipc", "spec", f"{NAME}.podspec"))
    require(spec["name"] == NAME and spec["version"] == version,
            "Podspec identity/version must match VERSION")
    require(spec["source"] == {
        "git": "https://github.com/reepay/reepay-ios.git", "tag": version
    }, "Podspec must fetch this repository's release tag")
    require(spec["vendored_frameworks"] == BUNDLE,
            "CocoaPods must consume the same XCFramework as SwiftPM")
    require(spec["platforms"]["ios"] == "15.0", "CocoaPods must support iOS 15")

    bundle = ROOT / BUNDLE
    libraries = plist(bundle / "Info.plist")["AvailableLibraries"]
    require(len(libraries) == len(EXPECTED) and
            {library["LibraryIdentifier"] for library in libraries} == set(EXPECTED),
            "XCFramework must contain device arm64 and simulator arm64/x86_64 slices")
    for library in libraries:
        identifier = library["LibraryIdentifier"]
        variant, architectures, platform, sdk = EXPECTED[identifier]
        require(library["SupportedPlatform"] == "ios" and
                library.get("SupportedPlatformVariant") == variant,
                f"{identifier}: incorrect platform")
        require(set(library["SupportedArchitectures"]) == architectures,
                f"{identifier}: incorrect advertised architectures")
        require(library["LibraryPath"] == FRAMEWORK and
                library["BinaryPath"] == f"{FRAMEWORK}/{NAME}",
                f"{identifier}: incorrect binary path")
        framework = bundle / identifier / FRAMEWORK
        binary = framework / NAME
        require(set(run("xcrun", "lipo", "-archs", str(binary)).split()) == architectures,
                f"{identifier}: binary architectures differ from its manifest")
        info = plist(framework / "Info.plist")
        require(info["CFBundleShortVersionString"] == version and
                info["CFBundleVersion"] == version,
                f"{identifier}: framework version must match VERSION")
        require(info["CFBundleExecutable"] == NAME and info["MinimumOSVersion"] == "15.0",
                f"{identifier}: incorrect executable or minimum OS")
        if verify_signatures:
            verify_signature(framework)
        for arch in sorted(architectures):
            build = run("xcrun", "vtool", "-arch", arch, "-show-build", str(binary))
            require(re.search(rf"\bplatform\s+{platform}\s", build) and
                    re.search(r"\bminos\s+15\.0\s", build),
                    f"{identifier}/{arch}: binary platform or minimum OS mismatch")
            triple = f"{arch}-apple-ios" + ("-simulator" if variant else "")
            interface = framework / "Modules" / f"{NAME}.swiftmodule" / f"{triple}.swiftinterface"
            require(interface.is_file(), f"{identifier}/{arch}: public Swift interface is missing")
            print(f"Validated {identifier}/{arch} ({sdk}, iOS 15, {version})")

    print(f"Release {version}: SwiftPM, CocoaPods and packaged binaries agree")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-signatures", action="store_true",
                        help="verify sealed frameworks before publication; allow unsigned CI artifacts")
    arguments = parser.parse_args()
    try:
        validate(verify_signatures=arguments.verify_signatures)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"Release validation failed: {error}", file=sys.stderr)
        sys.exit(1)
