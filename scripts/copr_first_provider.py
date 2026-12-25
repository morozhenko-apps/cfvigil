"""Read COPR status and submit a separately authorized first build once.

No background dispatch, provider policy changes or repeat POST. A submission
receipt is never repository visibility or installed-machine acceptance.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from copr_release_admission import NoRedirect, admit, require, read_pointer, read_api
from public_release_manifest import version_parts, unique_pairs
from rpm_channel_recipe import PROFILES, read_bounded, MAX_SPEC
from verify_linux_channel_recipes import MAX_SOURCE_PACKAGE

API = "https://copr.fedorainfracloud.org/api_3"
OWNER = "morozhenko"
CHROOT = "fedora-45-x86_64"
PROJECTS = {"RepoTicker": "repoticker", "CFVigil": "cfvigil"}
PENDING = {"pending", "starting", "running", "importing", "waiting", "forked"}
FAILED = {"failed", "canceled", "cancelled", "skipped"}


def request_json(path, *, data=None, headers=None):
    url = API + path
    request = urllib.request.Request(url, data=data, headers={"Accept": "application/json",
        "Accept-Encoding": "identity", "User-Agent": "COPR-ReleaseVerifier/1.0", **(headers or {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=120 if data is not None else 30) as response:
        require(response.status == 200 and response.geturl() == url and
                response.headers.get("Content-Encoding", "identity").lower() == "identity", "provider-response")
        raw = response.read(1024 * 1024 + 1)
    require(0 < len(raw) <= 1024 * 1024, "provider-response-size")
    return json.loads(raw, object_pairs_hook=unique_pairs)


def project_query(product):
    require(product in PROJECTS, "product")
    return {"ownername": OWNER, "projectname": PROJECTS[product]}


def project_read(product, request=request_json):
    row = request("/project?" + urllib.parse.urlencode(project_query(product)))
    name = PROJECTS[product]
    require(isinstance(row, dict) and row.get("ownername") == OWNER and row.get("name") == name and
            row.get("full_name") == OWNER + "/" + name and row.get("follow_fedora_branching") is False and
            row.get("enable_net") is False and isinstance(row.get("chroot_repos"), dict) and
            set(row["chroot_repos"]) == {CHROOT}, "provider-project")
    return row


def build_identity(row, product):
    name = PROJECTS[product]
    require(isinstance(row, dict) and type(row.get("id")) is int and row["id"] > 0 and
            row.get("ownername") == OWNER and row.get("projectname") == name and
            row.get("project_dirname") == name and row.get("chroots") == [CHROOT] and
            isinstance(row.get("state"), str), "provider-build-identity")
    return row


def list_builds(product, request=request_json):
    rows = []
    for page in range(10):
        query = project_query(product) | {"limit": 100, "offset": page*100, "order": "id", "order_type": "DESC"}
        reply = request("/build/list?" + urllib.parse.urlencode(query))
        require(isinstance(reply, dict) and isinstance(reply.get("items"), list) and
                isinstance(reply.get("meta"), dict), "provider-list")
        meta = reply["meta"]
        require(meta.get("limit") == 100 and meta.get("offset") == page*100 and
                meta.get("order") == "id" and meta.get("order_type") == "DESC" and len(reply["items"]) <= 100,
                "provider-pagination")
        for row in reply["items"]:
            build_identity(row, product)
            require(not rows or row["id"] < rows[-1]["id"], "provider-list-changed")
            rows.append(row)
        if len(reply["items"]) < 100:
            return rows
    raise ValueError("provider-inventory-limit")


def release_status(product, version, rows):
    version_parts(version)
    package = PROFILES[product][0]
    exact, unresolved = [], []
    for row in rows:
        build_identity(row, product)
        source = row.get("source_package")
        if not isinstance(source, dict) or not source.get("name") or not source.get("version"):
            # Do not assume an unbound provider request is unrelated or safe to repeat.
            unresolved.append(row)
            continue
        require(source["name"] == package and isinstance(source["version"], str), "provider-package")
        if source["version"] == version+"-1.copr":
            exact.append(row)
        else:
            # Refuse silently merging a conflicting revision of this upstream version.
            if source["version"].startswith(version+"-"):
                unresolved.append(row)
    if unresolved or len(exact) > 1:
        return {"state": "unknown", "version": version}
    if not exact:
        return {"state": "missing", "version": version}
    build = exact[0]
    state = build["state"]
    outcome = "built_unverified" if state == "succeeded" else "pending" if state in PENDING else "failed" if state in FAILED else "unknown"
    return {"state": outcome, "version": version, "build_id": build["id"]}


def check_prepared(product, repository, run_id, directory, expected_sha, template, *, admit_release=admit):
    require(directory.is_dir() and not directory.is_symlink() and re.fullmatch(r"[a-f0-9]{64}", expected_sha), "prepared-input")
    raw, manifest, item = admit_release(product, repository, run_id)
    receipt = json.loads(read_bounded(directory / "copr-prepared.json", 8192), object_pairs_hook=unique_pairs)
    package = PROFILES[product][0]
    name = f"{package}-{manifest['version']}-1.copr.src.rpm"
    require(set(p.name for p in directory.iterdir()) == {name, name+".sha256", "copr-prepared.json"}, "prepared-inventory")
    require(isinstance(receipt, dict) and receipt.get("schema") == 1 and
            receipt.get("state") == "prepared_not_submitted" and receipt.get("source_authority") == "manifest_input" and
            receipt.get("channel") == "copr" and receipt.get("product") == product and receipt.get("package") == package and
            receipt.get("version") == manifest["version"] and receipt.get("commit") == manifest["commit"] and
            receipt.get("source") == item and receipt.get("release_run_id") == int(run_id) and
            receipt.get("template_sha256") == hashlib.sha256(read_bounded(template, MAX_SPEC)).hexdigest() and
            receipt.get("requested_release") == "1.copr%{?dist}" and
            isinstance(receipt.get("spec_sha256"), str) and re.fullmatch(r"[a-f0-9]{64}", receipt["spec_sha256"]),
            "prepared-provenance")
    srpm = directory / name
    data = read_bounded(srpm, MAX_SOURCE_PACKAGE)
    sha = hashlib.sha256(data).hexdigest()
    require(sha == expected_sha and receipt.get("srpm") == {"name": name, "sha256": sha, "size": len(data)} and
            read_bounded(directory / (name+".sha256"), 256) == f"{sha}  {name}\n".encode("ascii"), "prepared-srpm")
    return manifest["version"], name, data


def no_prior_writer(repository, run_id, *, api=read_api):
    require(re.fullmatch(r"[1-9][0-9]{0,15}", run_id), "writer-run")
    endpoint = f"repos/{repository}/actions/workflows/copr-release.yml/runs?event=workflow_dispatch&per_page=100"
    seen = set()
    for page in range(1, 11):
        reply = api(f"{endpoint}&page={page}")
        rows = reply.get("workflow_runs")
        require(isinstance(rows, list) and len(rows) <= 100 and type(reply.get("total_count")) is int
                and 0 <= reply["total_count"] <= 1000, "writer-inventory")
        for row in rows:
            rid = row.get("id")
            require(type(rid) is int and rid > 0 and rid not in seen, "writer-inventory")
            seen.add(rid)
            if rid == int(run_id):
                continue
            jobs = api(f"repos/{repository}/actions/runs/{rid}/jobs?filter=all&per_page=100")
            items = jobs.get("jobs")
            require(isinstance(items, list) and jobs.get("total_count") == len(items) <= 100, "writer-jobs")
            # Refuse prior possible dispatch, including still-running and rerun attempts.
            require(not any(j.get("name") == "Submit first verified SRPM (not publication)"
                            and j.get("conclusion") != "skipped" for j in items), "writer-already-started")
        if len(rows) < 100:
            require(int(run_id) in seen and len(seen) == reply["total_count"], "writer-inventory")
            return
    raise ValueError("writer-inventory")


def multipart(product, filename, data):
    boundary = "copr-"+uuid.uuid4().hex
    payload = project_query(product) | {"project_dirname": PROJECTS[product],
                "chroot_names": [CHROOT], "enable_net": False}
    prefix = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"json\"; filename=\"json\"\r\n"
              f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n"
              f"--{boundary}\r\nContent-Disposition: form-data; name=\"pkgs\"; filename=\"{filename}\"\r\n"
              "Content-Type: application/x-rpm\r\n\r\n").encode("ascii")
    return f"multipart/form-data; boundary={boundary}", prefix+data+f"\r\n--{boundary}--\r\n".encode("ascii")


def first_submit(product, version, filename, data, login, token, *, request=request_json):
    version_parts(version)
    require(product in PROJECTS and filename == f"{PROFILES[product][0]}-{version}-1.copr.src.rpm" and
            isinstance(data, bytes) and 0 < len(data) <= MAX_SOURCE_PACKAGE and data.startswith(b"\xed\xab\xee\xdb"),
            "source-package")
    require(isinstance(login, str) and isinstance(token, str) and 0 < len(login) <= 256 and
            0 < len(token) <= 512 and all(c.isascii() and 33 <= ord(c) <= 126 for c in login+token) and ':' not in login,
            "provider-credentials")
    project_read(product, request)
    require(not list_builds(product, request), "first-build-project-not-empty")
    mime, body = multipart(product, filename, data)
    authorization = "Basic "+base64.b64encode((login+":"+token).encode("ascii")).decode("ascii")
    try:
        created = build_identity(request("/build/create/upload", data=body,
                                        headers={"Authorization": authorization, "Content-Type": mime}), product)
    except (OSError, ValueError, TypeError, KeyError) as error:
        # Never retry a mutation after the request may have been accepted.
        try:
            list_builds(product, request)
        except (OSError, ValueError, TypeError, KeyError):
            pass
        raise ValueError("provider-submission-uncertain; reconcile manually") from None
    readback = build_identity(request(f"/build/{created['id']}"), product)
    require(readback["id"] == created["id"], "provider-build-readback")
    source = readback.get("source_package") or {}
    # During import COPR can expose the source name and version separately.
    # Every available field must agree; absence is never publication proof.
    require(isinstance(source, dict), "provider-source-readback")
    for field, expected in (("name", PROFILES[product][0]), ("version", version+"-1.copr")):
        require(source.get(field) in (None, "", expected), "provider-source-readback")
    provider_state = readback["state"]
    if provider_state not in PENDING | FAILED | {"succeeded"}:
        provider_state = "unknown"
    return {"state": "submitted_not_verified", "version": version, "build_id": created["id"], "provider_state": provider_state}


def verify_source_upload(product, version, build_id, expected_sha, *, request=request_json,
                         open_source=None):
    version_parts(version)
    require(type(build_id) is int and build_id > 0 and
            re.fullmatch(r"[a-f0-9]{64}", expected_sha), "provider-verify-input")
    project_read(product, request)
    result = release_status(product, version, list_builds(product, request))
    require(result == {"state": "built_unverified", "version": version, "build_id": build_id},
            "provider-build-not-succeeded")
    row = build_identity(request(f"/build/{build_id}"), product)
    package = PROFILES[product][0]
    source = row.get("source_package")
    expected_url = ("https://download.copr.fedorainfracloud.org/results/"
                    f"{OWNER}/{PROJECTS[product]}/srpm-builds/{build_id}/"
                    f"{package}-{version}-1.copr.src.rpm")
    require(row["id"] == build_id and row["state"] == "succeeded" and
            isinstance(source, dict) and source.get("name") == package and
            source.get("version") == version+"-1.copr" and source.get("url") == expected_url,
            "provider-source-identity")
    if open_source is None:
        def open_source(url):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            return opener.open(urllib.request.Request(url, headers={
                "User-Agent": "COPR-ReleaseVerifier/1.0", "Accept-Encoding": "identity"}), timeout=60)
    digest = hashlib.sha256()
    count = 0
    with open_source(expected_url) as response:
        require(response.status == 200 and response.geturl() == expected_url and
                response.headers.get("Content-Encoding", "identity").lower() == "identity",
                "provider-source-response")
        while data := response.read(1024 * 1024):
            count += len(data)
            require(count <= MAX_SOURCE_PACKAGE, "provider-source-size")
            digest.update(data)
    require(count > 0 and digest.hexdigest() == expected_sha, "provider-source-sha")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--product", choices=PROJECTS, required=True)
    status.add_argument("--version", required=True)
    verify = sub.add_parser("verify-source")
    verify.add_argument("--product", choices=PROJECTS, required=True)
    for name in ("repository", "run-id", "expected-sha"):
        verify.add_argument("--"+name, required=True)
    verify.add_argument("--build-id", type=int, required=True)
    submit = sub.add_parser("first-submit")
    for name in ("product", "repository", "run-id", "expected-sha"):
        submit.add_argument("--"+name, required=True)
    submit.add_argument("--directory", type=Path, required=True)
    submit.add_argument("--template", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "status":
            project_read(args.product)
            result = release_status(args.product, args.version, list_builds(args.product))
        elif args.command == "verify-source":
            raw, manifest, _ = admit(args.product, args.repository, args.run_id)
            result = verify_source_upload(args.product, manifest["version"], args.build_id, args.expected_sha)
            require(read_pointer(args.product) == raw, "release-pointer-changed")
            result |= {"state": "source_verified", "srpm_sha256": args.expected_sha}
        else:
            require(args.product == "CFVigil" and args.repository == "morozhenko-apps/cfvigil" and
                    os.environ.get("GITHUB_REF") == "refs/heads/main" and
                    os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and
                    os.environ.get("GITHUB_WORKFLOW_REF") == args.repository + "/.github/workflows/copr-release.yml@refs/heads/main" and
                    os.environ.get("SUBMIT_FIRST") == "true" and
                    os.environ.get("SUBMISSION_ENABLED") == "true", "writer-context")
            no_prior_writer(args.repository, os.environ.get("GITHUB_RUN_ID", ""))
            version, name, data = check_prepared(args.product, args.repository, args.run_id, args.directory, args.expected_sha, args.template)
            result = first_submit(args.product, version, name, data, os.environ.get("COPR_LOGIN", ""), os.environ.get("COPR_TOKEN", ""))
            # The exact data already checked against the protected prepare output
            # is the immutable checksum authority for the separate read-only gate.
            result |= {"srpm_sha256": hashlib.sha256(data).hexdigest(),
                       "release_run_id": int(args.run_id)}
        print(json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        parser.exit(1, "COPR provider state or submission unverified; reconcile before retry\n")


if __name__ == "__main__":
    main()
