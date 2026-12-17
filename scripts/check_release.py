"""Read-only checks for the target GitHub Release and its Git tag."""

import os
import subprocess


def check_destination(repo: str, tag: str) -> None:
    # A network/authentication failure must not count as a free version.
    releases = subprocess.check_output(
        ["gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100", "--jq", ".[].tag_name"],
        text=True,
    )
    if tag in releases.splitlines():
        raise SystemExit(
            f"::error::Release {tag} already exists. Check Releases and drafts. "
            "Use a new version for changes to a published release."
        )

    ref = f"refs/tags/{tag}"
    remote = subprocess.check_output(
        ["git", "ls-remote", "--tags", "origin", ref, ref + "^{}"], text=True
    )
    refs = {name: sha for sha, name in (line.split() for line in remote.splitlines())}
    # An annotated tag has a separate peeled commit ID.
    target = refs.get(ref + "^{}", refs.get(ref))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if target and target != head:
        raise SystemExit(
            f"::error::Tag {tag} points to {target}, but this run builds {head}. "
            "Run on the matching commit or choose a new version."
        )
    print(f"Release {tag} is available for {head}.")


if __name__ == "__main__":
    check_destination(os.environ["GITHUB_REPOSITORY"], os.environ["RELEASE_TAG"])
