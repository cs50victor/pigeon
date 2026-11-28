"""Release discovery, reviewed compatibility records, and GitHub reporting."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TARGETS = (
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
    "aarch64-unknown-linux-musl",
    "x86_64-unknown-linux-musl",
)


def run(*args, data=None):
    return subprocess.check_output(args, input=data, text=True).strip()


def gh(*args, data=None):
    return run("gh", *args, data=data)


def api(path, payload=None):
    if payload is None:
        return json.loads(gh("api", path))
    return json.loads(gh("api", path, "--input", "-", data=json.dumps(payload)))


def version(value):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError(f"Expected stable release version, got {value!r}")
    return tuple(map(int, value.split(".")))


def read(path):
    return json.loads((ROOT / path).read_text())


def formatted(value):
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def image_reference(image, repo):
    if not re.fullmatch(
        r"ghcr\.io/" + re.escape(repo.lower()) + r"@sha256:[0-9a-f]{64}", image
    ):
        raise ValueError("Expected an immutable Pigeon GHCR image reference")
    return image


def stable_releases(repo):
    pages = json.loads(
        gh("api", f"repos/{repo}/releases?per_page=100", "--paginate", "--slurp")
    )
    return [r for page in pages for r in page if not r["draft"] and not r["prerelease"]]


def release_manifest(repo, release):
    data = json.loads(
        gh(
            "release",
            "download",
            release["tag_name"],
            "--repo",
            repo,
            "--pattern",
            "release.json",
            "--output",
            "-",
        )
    )
    if release["tag_name"] != "v" + data["pigeon_version"]:
        raise ValueError("Release tag and image manifest version disagree")
    version(data["pigeon_version"])
    image_reference(data["image"], repo)
    return data


def resolve(repo, run_url, revision):
    release = api("repos/openai/codex/releases/latest")
    if (
        release["draft"]
        or release["prerelease"]
        or not release["tag_name"].startswith("rust-v")
    ):
        raise ValueError("Codex latest release is not stable")
    codex = release["tag_name"].removeprefix("rust-v")
    pins = read("tests/compat/pins.json")
    if version(codex) < version(pins["minimum_codex"]):
        raise ValueError("Latest Codex is below the supported minimum")
    context = {
        "codex_version": codex,
        "repo": repo,
        "run_url": run_url,
        "tested_revision": revision,
        "image": "",
        "pigeon_version": "candidate",
    }
    releases = stable_releases(repo)
    if releases:
        newest = max(releases, key=lambda r: version(r["tag_name"].removeprefix("v")))
        manifest = release_manifest(repo, newest)
        context.update(
            image=manifest["image"],
            pigeon_version=manifest["pigeon_version"],
            release_evidence=manifest["codex"],
        )
    records = read("compatibility.json")["images"]
    context["needed"] = not any(
        row["image"] == context["image"] and codex in row["codex"] for row in records
    )
    if not context["image"]:
        # Candidate CI already checks reviewed clients. Only new clients need discovery.
        context["needed"] = codex not in pins["compatibility_versions"]
    return context


def binary_digests(codex):
    version(codex)
    release = api(f"repos/openai/codex/releases/tags/rust-v{codex}")
    if release["draft"] or release["prerelease"]:
        raise ValueError("Only stable Codex binaries can be supported")
    assets = {asset["name"]: asset for asset in release["assets"]}
    result = {}
    for target in TARGETS:
        digest = assets[f"codex-{target}.tar.gz"]["digest"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
            raise ValueError(f"Missing binary checksum for {target}")
        result[target] = digest
    return result


def table(records):
    lines = [
        "# Codex compatibility",
        "",
        f"Minimum supported Codex: `{read('tests/compat/pins.json')['minimum_codex']}`.",
        "",
        "Only passing results against published images appear here. Candidate builds do not establish published-image support.",
        "",
        "Runtime evidence comes from Linux x86_64 CI; archive checksums for other platforms are not runtime verification.",
        "",
    ]
    images = sorted(records["images"], key=lambda row: version(row["pigeon_version"]))
    if not images:
        return "\n".join(
            lines + ["No Pigeon image has been published and recorded yet.", ""]
        )
    versions = sorted({v for row in images for v in row["codex"]}, key=version)
    lines += [
        "| Codex | "
        + " | ".join("Pigeon `" + row["pigeon_version"] + "`" for row in images)
        + " |",
        "| --- | " + " | ".join("---" for _ in images) + " |",
    ]
    for v in versions:
        cells = [
            f"[Pass]({row['codex'][v]['run_url']})"
            if v in row["codex"]
            else "Not verified"
            for row in images
        ]
        lines.append(f"| `{v}` | " + " | ".join(cells) + " |")
    lines += ["", "Exact tested images:", ""]
    lines += [f"- `{row['pigeon_version']}`: `{row['image']}`" for row in images]
    return "\n".join(lines) + "\n"


def validate_records(base=None):
    pins = read("tests/compat/pins.json")
    supported = pins["compatibility_versions"]
    minimum = version(pins["minimum_codex"])
    if not supported or supported != sorted(set(supported), key=version):
        raise ValueError("Supported Codex releases must be unique and ordered")
    if min(map(version, supported)) != minimum:
        raise ValueError("Backward checks must include the minimum Codex release")
    binaries = read("tests/compat/binaries.json")
    for codex in supported:
        if set(binaries[codex]) != set(TARGETS):
            raise ValueError(f"Missing pinned binaries for {codex}")
        if any(
            not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            for digest in binaries[codex].values()
        ):
            raise ValueError("Invalid pinned binary digest")
    records = read("compatibility.json")
    images = set()
    image_versions = set()
    for row in records["images"]:
        version(row["pigeon_version"])
        image_reference(row["image"], "cs50victor/pigeon")
        if row["image"] in images or row["pigeon_version"] in image_versions:
            raise ValueError("Duplicate image record")
        images.add(row["image"])
        image_versions.add(row["pigeon_version"])
        for codex, evidence in row["codex"].items():
            if codex not in supported or not evidence["run_url"].startswith(
                "https://github.com/cs50victor/pigeon/actions/runs/"
            ):
                raise ValueError(
                    "Compatibility record requires a supported client and test run"
                )
            if (
                evidence["binary_sha256"]
                != binaries[codex]["x86_64-unknown-linux-musl"]
            ):
                raise ValueError(
                    "Compatibility record and pinned Linux binary disagree"
                )
    if base:
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            raise ValueError("Base must be a Git commit")
        for path in ("tests/compat/pins.json", "compatibility.json"):
            if not run("git", "ls-tree", "--name-only", base, "--", path):
                continue
            previous = json.loads(run("git", "show", f"{base}:{path}"))
            if path.endswith("pins.json"):
                if (
                    previous.get("minimum_codex", pins["minimum_codex"])
                    != pins["minimum_codex"]
                ):
                    raise ValueError("The minimum supported Codex must not change")
                if any(
                    v not in supported
                    for v in previous["compatibility_versions"]
                    if version(v) >= minimum
                ):
                    raise ValueError(
                        "Backward compatibility checks must not be removed"
                    )
            else:
                for old in previous["images"]:
                    current = next(
                        (
                            row
                            for row in records["images"]
                            if row["image"] == old["image"]
                        ),
                        None,
                    )
                    if (
                        current is None
                        or current["pigeon_version"] != old["pigeon_version"]
                        or not old["codex"].keys() <= current["codex"].keys()
                    ):
                        raise ValueError(
                            "Previously verified image compatibility must be preserved"
                        )
    if (ROOT / "COMPATIBILITY.md").read_text() != table(records):
        raise ValueError(
            "COMPATIBILITY.md is stale; regenerate it from compatibility.json"
        )


def success_files(context, digests, verified):
    codex = context["codex_version"]
    version(codex)
    if (
        verified["version"] != codex
        or verified["target"] != "x86_64-unknown-linux-musl"
        or verified["digest"] != digests[verified["target"]]
    ):
        raise ValueError("Executed binary does not match the release being recorded")
    pins = read("tests/compat/pins.json")
    if version(codex) < version(pins["minimum_codex"]):
        raise ValueError("Cannot support a client below the minimum")
    pins["compatibility_versions"] = sorted(
        set(pins["compatibility_versions"]) | {codex}, key=version
    )
    binaries = read("tests/compat/binaries.json")
    if codex in binaries and binaries[codex] != digests:
        raise ValueError("A reviewed release's binary checksums changed")
    binaries[codex] = digests
    records = read("compatibility.json")
    if context["image"]:
        image_reference(context["image"], context["repo"])
        version(context["pigeon_version"])
        matches = [r for r in records["images"] if r["image"] == context["image"]]
        if matches:
            row = matches[0]
            if row["pigeon_version"] != context["pigeon_version"]:
                raise ValueError("Image version changed for an existing digest")
        else:
            if any(
                r["pigeon_version"] == context["pigeon_version"]
                for r in records["images"]
            ):
                raise ValueError(
                    "Published image version was replaced with another digest"
                )
            row = {
                "image": context["image"],
                "pigeon_version": context["pigeon_version"],
                "codex": {},
            }
            records["images"].append(row)
        for tested, evidence in context.get("release_evidence", {}).items():
            if (
                tested not in pins["compatibility_versions"]
                or evidence["binary_sha256"]
                != binaries[tested]["x86_64-unknown-linux-musl"]
            ):
                raise ValueError(
                    "Published release evidence differs from reviewed binary pins"
                )
            row["codex"].setdefault(tested, evidence)
        row["codex"][codex] = {
            "binary_sha256": verified["digest"],
            "run_url": context["run_url"],
        }
    return {
        "tests/compat/pins.json": formatted(pins),
        "tests/compat/binaries.json": formatted(binaries),
        "compatibility.json": formatted(records),
        "COMPATIBILITY.md": table(records),
    }


def report_identity(context):
    target = context["image"] or "bootstrap"
    return f"<!-- pigeon-compat:{context['codex_version']}:{target} -->"


def existing_issue(context):
    pages = json.loads(
        gh(
            "api",
            f"repos/{context['repo']}/issues?state=all&per_page=100",
            "--paginate",
            "--slurp",
        )
    )
    return next(
        (
            issue
            for page in pages
            for issue in page
            if "pull_request" not in issue
            and report_identity(context) in (issue.get("body") or "")
        ),
        None,
    )


def report(context, outcome, verified=None, publish=False):
    repo, codex = context["repo"], context["codex_version"]
    version(codex)
    target = context["image"] or f"candidate from {context['tested_revision']}"
    body = f"{report_identity(context)}\n\n- Codex: `{codex}`.\n- Pigeon: `{context['pigeon_version']}`, `{target}`.\n- [Test run and evidence]({context['run_url']}).\n"
    if outcome != "success":
        body += "- Compatibility check failed; inspect logs to distinguish behavior changes from infrastructure failures. Previously verified compatibility is unchanged.\n"
        title = f"test: investigate Codex {codex} compatibility with Pigeon {context['pigeon_version']}"
        if not publish:
            return {"action": "issue", "title": title, "body": body}
        issue = existing_issue(context)
        payload = {"title": title, "body": body}
        if issue:
            payload["state"] = "open"
            return json.loads(
                gh(
                    "api",
                    f"repos/{repo}/issues/{issue['number']}",
                    "--method",
                    "PATCH",
                    "--input",
                    "-",
                    data=json.dumps(payload),
                )
            )
        return api(f"repos/{repo}/issues", payload)
    if verified is None:
        raise ValueError("Passing report requires executed-binary evidence")
    files = success_files(context, binary_digests(codex), verified)
    body += "- Native runtime, HTTP edge cases, and reviewed capability coverage passed. Review the records before declaring support.\n"
    if not context["image"]:
        body += "- Bootstrap validation only: no published-image compatibility is claimed.\n"
    title = f"test: record Codex {codex} compatibility with Pigeon {context['pigeon_version']}"
    if not publish:
        return {"action": "pull_request", "title": title, "body": body, "files": files}
    # Never overwrite an existing review branch or human edits.
    suffix = context["image"].split(":")[-1][:12] if context["image"] else "bootstrap"
    branch = f"compat/codex-{codex}-{suffix}"
    prs = json.loads(
        gh(
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "number",
        )
    )
    if prs:
        return {"existing_pr": prs[0]["number"]}
    if run("git", "status", "--porcelain"):
        raise ValueError("Compatibility PR requires a clean checkout")
    base = api(f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
    if base != context["tested_revision"]:
        raise ValueError(
            "Main advanced after the tests; rerun against the current harness"
        )
    run("git", "switch", "-c", branch)
    for path, content in files.items():
        (ROOT / path).write_text(content)
    validate_records()
    run("git", "add", *files)
    if not run("git", "diff", "--cached", "--name-only"):
        return {"unchanged": True}
    run(
        "git",
        "-c",
        "user.name=github-actions[bot]",
        "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit",
        "-m",
        title,
    )
    run("git", "push", "origin", f"HEAD:refs/heads/{branch}")
    body_path = ROOT / ".cache/compatibility-pr.md"
    body_path.parent.mkdir(parents=True, exist_ok=True)
    body_path.write_text(body)
    url = gh(
        "pr",
        "create",
        "--repo",
        repo,
        "--base",
        "main",
        "--head",
        branch,
        "--title",
        title,
        "--body-file",
        str(body_path),
    )
    # GITHUB_TOKEN-created PRs do not trigger pull_request workflows themselves.
    gh("workflow", "run", "checks.yml", "--repo", repo, "--ref", branch)
    return {"pull_request": url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["resolve", "report", "validate", "table"])
    parser.add_argument(
        "--context", type=Path, default=Path(".cache/release-context.json")
    )
    parser.add_argument("--result", choices=["success", "failure"])
    parser.add_argument("--verified", type=Path)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--base")
    args = parser.parse_args()
    if args.command == "validate":
        validate_records(args.base)
    elif args.command == "table":
        (ROOT / "COMPATIBILITY.md").write_text(table(read("compatibility.json")))
    elif args.command == "resolve":
        repo = os.environ["GITHUB_REPOSITORY"]
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        context = resolve(repo, run_url, os.environ["GITHUB_SHA"])
        args.context.parent.mkdir(parents=True, exist_ok=True)
        args.context.write_text(formatted(context))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key in ("codex_version", "image", "needed"):
                output.write(
                    f"{key}={str(context[key]).lower() if isinstance(context[key], bool) else context[key]}\n"
                )
    else:
        if args.result is None:
            parser.error("report requires --result")
        verified = json.loads(args.verified.read_text()) if args.verified else None
        print(
            formatted(
                report(
                    json.loads(args.context.read_text()),
                    args.result,
                    verified,
                    args.publish,
                )
            )
        )


if __name__ == "__main__":
    main()
