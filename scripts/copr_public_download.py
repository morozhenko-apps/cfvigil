"""Read the exact public CFVigil COPR package through its bounded storage chain."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

COPR = "https://download.copr.fedorainfracloud.org/results/"
PULP = "https://packages.redhat.com/api/pulp-content/public-copr/"
PROJECT = "morozhenko/cfvigil"
STORAGE = "copr-pulp-prod.s3.amazonaws.com"
REDIRECTS = {301, 302, 307, 308}
MAX_KEY = 1024**2
MAX_PACKAGE = 350 * 1024**2
SOURCE_PATH = re.compile(r"/artifact/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/[0-9a-f]{2}/[0-9a-f]{62}\Z")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,9})\.(?:0|[1-9][0-9]{0,9})\.(?:0|[1-9][0-9]{0,9})\Z")


def require(condition, category):
    if not condition:
        raise ValueError(category)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def open_response(url):
    # No proxy, authentication, cookies, redirect forwarding or referer.
    # Return a redirect response for explicit validation, not another request.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(url, method="GET", headers={
        "Accept-Encoding": "identity", "User-Agent": "COPR-ReleaseVerifier/1.0"})
    try:
        return opener.open(request, timeout=120)
    except urllib.error.HTTPError as error:
        if error.code in REDIRECTS:
            return error
        error.close()
        raise ValueError("public-http-status") from None


def location(response):
    values = response.headers.get_all("Location", [])
    require(len(values) == 1 and isinstance(values[0], str) and values[0], "redirect-location")
    return values[0]


def valid_storage(url, expected_sha):
    # Never include this temporary presigned URL in an exception or log.
    if not isinstance(url, str) or not 1 <= len(url) <= 8192 or any(
            not char.isascii() or not 33 <= ord(char) <= 126 for char in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme != "https" or parts.netloc != STORAGE or parts.fragment or
                not SOURCE_PATH.fullmatch(parts.path) or not parts.query or
                "".join(parts.path.rsplit("/", 2)[-2:]) != expected_sha or
                re.search(r"%(?![0-9A-Fa-f]{2})", parts.query)):
            return False
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True,
                                       strict_parsing=True, errors="strict", max_num_fields=24)
        if not pairs or len({key for key, _ in pairs}) != len(pairs) or not all(
                key and value and not any(ord(char) < 32 or ord(char) == 127 for char in key+value)
                for key, value in pairs):
            return False
        query = dict(pairs)
        return (set(query) == {"AWSAccessKeyId", "Expires", "Signature", "response-cache-control",
                               "response-content-disposition"} and
                re.fullmatch(r"[1-9][0-9]{0,15}", query["Expires"]) is not None)
    except (ValueError, UnicodeError):
        return False


def write_body(response, destination, maximum, expected_sha):
    size = 0
    digest = hashlib.sha256()
    created = False
    try:
        with destination.open("xb") as file:
            created = True
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                require(size <= maximum, "public-body-size")
                digest.update(chunk)
                file.write(chunk)
        require(size > 0, "public-body-size")
        require(expected_sha is None or digest.hexdigest() == expected_sha, "public-body-digest")
    except BaseException:
        if created:
            destination.unlink()
        raise


def download(kind, version, destination, expected_sha=None, *, opener=open_response):
    require(VERSION.fullmatch(version) and all(int(part) <= 2147483647 for part in version.split(".")),
            "package-version")
    require(kind in ("key", "rpm"), "package-kind")
    require((kind == "key" and expected_sha is None) or
            (kind == "rpm" and isinstance(expected_sha, str) and re.fullmatch(r"[0-9a-f]{64}", expected_sha)),
            "package-digest")
    if kind == "key":
        canonical = COPR + PROJECT + "/pubkey.gpg"
        mirror = None
        maximum = MAX_KEY
    else:
        suffix = PROJECT + f"/fedora-45-x86_64/Packages/c/cf-vigil-{version}-1.copr.fc45.x86_64.rpm"
        canonical, mirror = COPR + suffix, PULP + suffix
        maximum = MAX_PACKAGE
    url = canonical
    for hop in range(3):
        with opener(url) as response:
            require(response.geturl() == url and
                    response.headers.get("Content-Encoding", "identity").lower() == "identity",
                    "public-response-identity")
            status = response.getcode()
            if status == 200:
                write_body(response, destination, maximum, expected_sha)
                return
            require(status in REDIRECTS and kind == "rpm", "public-http-status")
            target = location(response)
            if hop == 0:
                require(target == mirror, "foreign-pulp-redirect")
            elif hop == 1:
                require(valid_storage(target, expected_sha), "foreign-storage-redirect")
            else:
                raise ValueError("redirect-limit")
            url = target
    raise ValueError("redirect-limit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("key", "rpm"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        download(args.kind, args.version, args.output, args.sha256)
    except Exception:
        # Do not log exceptions or URLs, particularly signed storage queries.
        parser.exit(1, "COPR public download refused\n")


if __name__ == "__main__":
    main()
