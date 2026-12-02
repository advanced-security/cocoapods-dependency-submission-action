import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml

from ghastoolkit import GitHub
from ghastoolkit.octokit.octokit import RestRequest


class TestSubmission(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.workspace)
        for directory, dependency in (("first", "FirstPod"), ("second", "SecondPod")):
            lockfile = self.workspace / directory / "Podfile.lock"
            lockfile.parent.mkdir()
            lockfile.write_text(f"PODS:\n  - {dependency} (1.0.0)\n", encoding="utf-8")
        for name in (
            "repository",
            "owner",
            "token",
            "token_type",
            "instance",
            "api_rest",
            "api_graphql",
            "enterprise",
        ):
            patcher = patch.object(GitHub, name, getattr(GitHub, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_action(
        self, lockfile=None, dry_run=False, environment=None, expected_error=None
    ):
        arguments = [
            "cpdsa",
            "--github-repository",
            "example/project",
            "--github-token",
            "unit-test-token",
            "--sha",
            "1" * 40,
            "--ref",
            "refs/heads/main",
        ]
        if lockfile is not None:
            arguments.extend(["--cocoapods-lock", str(lockfile)])
        if dry_run:
            arguments.append("--dry-run")
        variables = {
            "GITHUB_WORKSPACE": str(self.workspace),
            "GITHUB_WORKFLOW": "Dependency submission",
            "GITHUB_JOB": "cocoapods",
            "GITHUB_RUN_ID": "12345",
        }
        variables.update(environment or {})
        variables = {
            key: value for key, value in variables.items() if value is not None
        }
        output = io.StringIO()
        with (
            patch.dict(os.environ, variables, clear=True),
            patch.object(sys, "argv", arguments),
            patch.object(RestRequest, "postJson") as post,
            patch(
                "requests.sessions.Session.request",
                side_effect=AssertionError("Unexpected network request"),
            ),
            contextlib.redirect_stdout(output),
        ):
            if expected_error:
                with self.assertRaises(expected_error):
                    runpy.run_module("cpdsa", run_name="__main__")
                self.assertEqual(post.call_count, 0)
            else:
                runpy.run_module("cpdsa", run_name="__main__")
        snapshots = []
        for call in post.call_args_list:
            self.assertEqual(
                call.args[0], "/repos/{owner}/{repo}/dependency-graph/snapshots"
            )
            self.assertEqual(call.kwargs["expected"], 201)
            snapshots.append(call.args[1])
        if dry_run:
            self.assertEqual(snapshots, [])
            remaining = output.getvalue().strip()
            decoder = json.JSONDecoder()
            while remaining:
                snapshot, end = decoder.raw_decode(remaining)
                snapshots.append(snapshot)
                remaining = remaining[end:].strip()
        return snapshots

    def test_discovered_lockfiles_share_one_complete_snapshot(self):
        snapshots = self.run_action()
        self.assertEqual(len(snapshots), 1)
        snapshot = snapshots[0]
        self.assertEqual(snapshot["detector"]["name"], "cpdsa")
        self.assertEqual(snapshot["job"]["correlator"], "cpdsa")
        self.assertEqual(snapshot["sha"], "1" * 40)
        self.assertEqual(snapshot["ref"], "refs/heads/main")
        manifests = snapshot["manifests"]
        self.assertEqual(set(manifests), {"first/Podfile.lock", "second/Podfile.lock"})
        for path, manifest in manifests.items():
            self.assertEqual(manifest["name"], path)
            self.assertEqual(manifest["file"]["source_location"], path)
        self.assertEqual(
            manifests["first/Podfile.lock"]["resolved"],
            {"FirstPod": {"package_url": "pkg:cocoapods/FirstPod@1.0.0"}},
        )
        self.assertEqual(
            manifests["second/Podfile.lock"]["resolved"],
            {"SecondPod": {"package_url": "pkg:cocoapods/SecondPod@1.0.0"}},
        )

    def test_removed_lockfile_is_omitted_from_replacement_snapshot(self):
        first = self.run_action()[0]
        (self.workspace / "second/Podfile.lock").unlink()
        second = self.run_action()[0]
        self.assertEqual(first["job"]["correlator"], second["job"]["correlator"])
        self.assertEqual(first["detector"], second["detector"])
        self.assertEqual(
            set(first["manifests"]), {"first/Podfile.lock", "second/Podfile.lock"}
        )
        self.assertEqual(set(second["manifests"]), {"first/Podfile.lock"})

    def test_removing_all_lockfiles_submits_empty_replacement(self):
        first = self.run_action()[0]
        for path in self.workspace.glob("*/Podfile.lock"):
            path.unlink()
        snapshots = self.run_action()
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["job"]["correlator"], first["job"]["correlator"])
        self.assertEqual(snapshots[0]["detector"], first["detector"])
        self.assertEqual(snapshots[0]["manifests"], {})

    def test_explicit_lockfile_selects_only_that_file(self):
        snapshots = self.run_action("first/Podfile.lock")
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(set(snapshots[0]["manifests"]), {"first/Podfile.lock"})

    def test_equivalent_paths_have_the_same_identity(self):
        first = self.run_action("first/Podfile.lock")[0]
        for path in (
            "./first/Podfile.lock",
            "first/../first/Podfile.lock",
            self.workspace / "first/Podfile.lock",
        ):
            with self.subTest(path=path):
                actual = self.run_action(path)[0]
                self.assertEqual(actual["job"], first["job"])
                self.assertEqual(actual["manifests"], first["manifests"])
        os.chdir(self.workspace / "first")
        actual = self.run_action("Podfile.lock")[0]
        self.assertEqual(actual["job"], first["job"])
        self.assertEqual(actual["manifests"], first["manifests"])

    def test_identity_is_stable_across_runs_and_checkout_locations(self):
        first = self.run_action("first/Podfile.lock")[0]
        second_workspace = self.workspace / "another-checkout"
        lockfile = second_workspace / "first/Podfile.lock"
        lockfile.parent.mkdir(parents=True)
        lockfile.write_text("PODS:\n  - FirstPod (2.0.0)\n", encoding="utf-8")
        os.chdir(second_workspace)
        second = self.run_action(
            "first/Podfile.lock",
            environment={
                "GITHUB_WORKSPACE": str(second_workspace),
                "GITHUB_RUN_ID": "67890",
            },
        )[0]
        self.assertEqual(first["job"]["correlator"], second["job"]["correlator"])
        self.assertEqual(first["job"]["id"], "12345")
        self.assertEqual(second["job"]["id"], "67890")

    def test_duplicate_normalized_paths_are_rejected_before_submission(self):
        with patch(
            "cpdsa.cocoapods.findCocoaPods",
            return_value=["first/Podfile.lock", "./first/Podfile.lock"],
        ):
            self.run_action(expected_error=ValueError)

    def test_invalid_lockfile_does_not_submit_partial_inventory(self):
        (self.workspace / "second/Podfile.lock").write_text(
            "PODS: [invalid", encoding="utf-8"
        )
        with patch(
            "cpdsa.cocoapods.findCocoaPods",
            return_value=["first/Podfile.lock", "second/Podfile.lock"],
        ):
            self.run_action(expected_error=yaml.YAMLError)

    def test_dry_run_matches_submitted_payload(self):
        submitted = self.run_action()[0]
        snapshots = self.run_action(dry_run=True)
        self.assertEqual(len(snapshots), 1)
        dry_run = snapshots[0]
        submitted.pop("scanned")
        dry_run.pop("scanned")
        self.assertEqual(submitted, dry_run)

    def test_cli_without_actions_environment(self):
        snapshots = self.run_action(
            environment={
                "GITHUB_WORKSPACE": None,
                "GITHUB_WORKFLOW": None,
                "GITHUB_JOB": None,
                "GITHUB_RUN_ID": None,
            }
        )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0]["job"], {"correlator": "cpdsa", "id": "cpdsa"})
        self.assertEqual(
            set(snapshots[0]["manifests"]),
            {"first/Podfile.lock", "second/Podfile.lock"},
        )
