import logging
import os
from pathlib import Path

from ghastoolkit import Dependencies

from cpdsa import __name__ as tool_name
from cpdsa.cocoapods import parseLockFile

logger = logging.getLogger(tool_name)


def createSnapshot(lockfiles: list[str], sha: str = "", ref: str = "") -> dict:
    """Build one authoritative snapshot containing every selected lockfile."""
    workspace = os.environ.get("GITHUB_WORKSPACE") or os.getcwd()
    snapshot = Dependencies().exportBOM(tool_name, "", sha=sha, ref=ref)
    snapshot["job"]["id"] = os.environ.get("GITHUB_RUN_ID") or tool_name
    # Retain the existing detector/correlator so removed lockfiles, including
    # the last one, are removed by the next successful replacement snapshot.
    snapshot["manifests"] = {}

    for lockfile in lockfiles:
        relative_path = Path(os.path.relpath(lockfile, workspace)).as_posix()
        if relative_path in snapshot["manifests"]:
            raise ValueError(f"Duplicate lockfile path: {relative_path}")

        logger.info(f"Lockfile found :: {lockfile}")
        dependencies = parseLockFile(lockfile)
        logger.info(f"Dependencies Count :: {len(dependencies)}")
        manifest = dependencies.exportBOM(tool_name, relative_path)["manifests"][
            tool_name
        ]
        manifest["name"] = relative_path
        snapshot["manifests"][relative_path] = manifest

    return snapshot
