#!/usr/bin/env python3
"""Exercise release validation against temporary copies of the real package."""

import importlib.util
import plistlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


SOURCE = Path(__file__).resolve().parent.parent
sys.dont_write_bytecode = True
module = importlib.util.spec_from_file_location("release", SOURCE / "ci_scripts/validate_release.py")
release = importlib.util.module_from_spec(module)
module.loader.exec_module(release)


class ReleaseValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for name in ("VERSION", "Package.swift", "ReepayCheckoutSheet.podspec"):
            shutil.copy2(SOURCE / name, self.root / name)
        shutil.copytree(SOURCE / "ReepayCheckoutSheet", self.root / "ReepayCheckoutSheet")
        release.ROOT = self.root

    def change_plist(self, relative, update):
        path = self.root / release.BUNDLE / relative
        data = plistlib.loads(path.read_bytes())
        update(data)
        path.write_bytes(plistlib.dumps(data))

    def test_real_package(self):
        release.validate()

    def test_original_invalid_podspec_source(self):
        path = self.root / "ReepayCheckoutSheet.podspec"
        path.write_text(path.read_text().replace("reepay-ios.git", "reepay-ios.gi"))
        with self.assertRaisesRegex(ValueError, "release tag"):
            release.validate()

    def test_version_drift(self):
        (self.root / "VERSION").write_text("99.0.0\n")
        with self.assertRaisesRegex(ValueError, "match VERSION"):
            release.validate()

    def test_swiftpm_target_drift(self):
        path = self.root / "Package.swift"
        path.write_text(path.read_text().replace(release.BUNDLE, "Other.xcframework"))
        with self.assertRaisesRegex(ValueError, "packaged XCFramework"):
            release.validate()

    def test_cocoapods_target_drift(self):
        path = self.root / "ReepayCheckoutSheet.podspec"
        path.write_text(path.read_text().replace(release.BUNDLE, "Other.xcframework"))
        with self.assertRaisesRegex(ValueError, "same XCFramework"):
            release.validate()

    def test_missing_device_slice(self):
        self.change_plist("Info.plist", lambda data: data["AvailableLibraries"].pop())
        with self.assertRaisesRegex(ValueError, "device arm64"):
            release.validate()

    def test_manifest_cannot_hide_missing_binary_architecture(self):
        binary = (self.root / release.BUNDLE / "ios-arm64_x86_64-simulator" /
                  release.FRAMEWORK / release.NAME)
        thinned = binary.with_suffix(".thin")
        subprocess.run(["xcrun", "lipo", str(binary), "-thin", "arm64", "-output", str(thinned)],
                       check=True)
        thinned.replace(binary)
        with self.assertRaisesRegex(ValueError, "binary architectures differ"):
            release.validate()

    def test_framework_version_drift(self):
        self.change_plist(f"ios-arm64/{release.FRAMEWORK}/Info.plist",
                          lambda data: data.update(CFBundleShortVersionString="99.0.0"))
        with self.assertRaisesRegex(ValueError, "framework version"):
            release.validate()

    def test_simulator_binary_cannot_masquerade_as_device(self):
        bundle = self.root / release.BUNDLE
        simulator = bundle / "ios-arm64_x86_64-simulator" / release.FRAMEWORK / release.NAME
        device = bundle / "ios-arm64" / release.FRAMEWORK / release.NAME
        subprocess.run(["xcrun", "lipo", str(simulator), "-thin", "arm64", "-output", str(device)],
                       check=True)
        with self.assertRaisesRegex(ValueError, "binary platform"):
            release.validate()

    def test_missing_public_interface(self):
        interface = (self.root / release.BUNDLE / "ios-arm64" / release.FRAMEWORK /
                     "Modules/ReepayCheckoutSheet.swiftmodule/arm64-apple-ios.swiftinterface")
        interface.unlink()
        with self.assertRaisesRegex(ValueError, "public Swift interface"):
            release.validate()

    def sign_candidate(self):
        frameworks = list((self.root / release.BUNDLE).glob(f"*/{release.FRAMEWORK}"))
        for framework in frameworks:
            subprocess.run(["codesign", "--force", "--sign", "-", str(framework)], check=True)
        return frameworks

    def test_signed_candidate_integrity(self):
        self.sign_candidate()
        release.validate(verify_signatures=True)

    def test_changed_sealed_resource(self):
        framework = self.sign_candidate()[0]
        resource = next(framework.glob("Modules/**/*.abi.json"))
        resource.write_text(resource.read_text() + "\n")
        with self.assertRaises(subprocess.CalledProcessError):
            release.validate(verify_signatures=True)

    def test_unsigned_ci_candidate(self):
        for framework in self.sign_candidate():
            subprocess.run(["codesign", "--remove-signature", str(framework)], check=True)
            shutil.rmtree(framework / "_CodeSignature")
        release.validate(verify_signatures=True)

    def test_mixed_linker_signed_and_unsigned_ci_framework(self):
        framework = self.root / release.BUNDLE / "ios-arm64_x86_64-simulator" / release.FRAMEWORK
        if (framework / "_CodeSignature").exists():
            shutil.rmtree(framework / "_CodeSignature")
        sdk = subprocess.check_output(
            ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-path"], text=True).strip()
        slices = []
        for arch in ("arm64", "x86_64"):
            binary = self.root / f"{arch}.dylib"
            subprocess.run(["xcrun", "clang", "-dynamiclib", "-target",
                            f"{arch}-apple-ios15.0-simulator", "-isysroot", sdk,
                            "-x", "c", "-", "-o", str(binary)],
                           input="int fixture(void) { return 1; }\n", text=True, check=True)
            slices.append(str(binary))
        subprocess.run(["xcrun", "lipo", "-create", *slices, "-output", str(framework / release.NAME)],
                       check=True)
        release.verify_signature(framework)

    def test_missing_resource_seal_is_not_unsigned(self):
        framework = self.sign_candidate()[0]
        shutil.rmtree(framework / "_CodeSignature")
        with self.assertRaisesRegex(ValueError, "missing resource seal"):
            release.verify_signature(framework)


class ReleaseCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "-b", "base")
        self.git("config", "user.name", "Release test")
        self.git("config", "user.email", "release@example.invalid")
        (self.root / "ReepayCheckoutSheet").mkdir()
        self.artifact = self.root / "ReepayCheckoutSheet/artifact"
        self.artifact.write_text("original")
        self.commit("initial")
        self.stale_base = self.git("rev-parse", "HEAD").strip()
        self.artifact.write_text("current")
        self.commit("advance base")
        self.git("checkout", "-b", "candidate")
        workflow = (SOURCE / ".github/workflows/validate-release.yml").read_text()
        step = workflow.split("      - name: Detect release candidates\n", 1)[1]
        self.script = textwrap.dedent(step.split("        run: |\n", 1)[1].split("      - name:", 1)[0])

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True,
                                       stderr=subprocess.DEVNULL)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-m", message)

    def detect(self, event="pull_request", before=None):
        import os
        output = self.root / "output"
        environment = dict(os.environ, EVENT_NAME=event, REF_TYPE="branch",
                           BASE_SHA=self.stale_base if before is None else before,
                           GITHUB_OUTPUT=str(output))
        subprocess.run(["bash", "-e", "-c", self.script], cwd=self.root,
                       env=environment, check=True)
        return output.read_text().strip()

    def merge_candidate(self):
        self.git("checkout", "base")
        self.git("merge", "--no-ff", "candidate", "-m", "test merge")

    def test_unrelated_pr_after_base_artifact_change(self):
        (self.root / "README.md").write_text("unrelated")
        self.commit("documentation")
        self.merge_candidate()
        self.assertEqual(self.detect(), "verify=false")

    def test_restored_candidate_after_base_artifact_change(self):
        self.artifact.write_text("original")
        self.commit("restore candidate")
        self.merge_candidate()
        self.assertEqual(self.detect(), "verify=true")

    def test_push_still_compares_before_commit(self):
        before = self.git("rev-parse", "HEAD").strip()
        self.artifact.write_text("release")
        self.commit("new release")
        self.assertEqual(self.detect(event="push", before=before), "verify=true")

    def test_manual_run_always_verifies(self):
        self.assertEqual(self.detect(event="workflow_dispatch", before=""), "verify=true")


if __name__ == "__main__":
    unittest.main()
