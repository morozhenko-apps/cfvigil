"""Deterministic COPR public download redirect and integrity boundaries."""
import hashlib
import io
from email.message import Message
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import copr_public_download as public


VERSION = "1.1.0"
PAYLOAD = b"synthetic signed RPM bytes"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
SUFFIX = "morozhenko/cfvigil/fedora-45-x86_64/Packages/c/cf-vigil-1.1.0-1.copr.fc45.x86_64.rpm"
CANONICAL = public.COPR + SUFFIX
MIRROR = public.PULP + SUFFIX
KEY = public.COPR + public.PROJECT + "/pubkey.gpg"
QUERY = "AWSAccessKeyId=fixture&Expires=1800000000&Signature=fixture%2Bfixture%3D&response-cache-control=no-store&response-content-disposition=attachment%3Bfilename%3Dfixture.rpm"
STORAGE = "https://" + public.STORAGE + "/artifact/12345678-1234-1234-1234-123456789abc/" + SHA[:2] + "/" + SHA[2:] + "?" + QUERY


class Response(io.BytesIO):
    def __init__(self, url, status=200, body=b"", locations=(), encoding=None):
        super().__init__(body)
        self.url = url
        self.status = status
        self.headers = Message()
        for target in locations:
            self.headers.add_header("Location", target)
        if encoding:
            self.headers["Content-Encoding"] = encoding

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status


class PublicDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "download"

    def run_download(self, responses, *, kind="rpm", expected=SHA, version=VERSION):
        calls = []
        def opener(url):
            index = len(calls)
            calls.append(url)
            self.assertLess(index, len(responses), "no unapproved request")
            return responses[index]
        public.download(kind, version, self.output, expected, opener=opener)
        self.assertEqual(len(calls), len(responses))
        return calls

    def test_given_direct_public_bytes_when_downloaded_then_exact_checksum(self):
        self.assertEqual(self.run_download([Response(CANONICAL, body=PAYLOAD)]), [CANONICAL])
        self.assertEqual(self.output.read_bytes(), PAYLOAD)

    def test_given_exact_key_when_direct_then_no_redirect(self):
        self.assertEqual(self.run_download([Response(KEY, body=b"key")], kind="key", expected=None), [KEY])
        self.assertEqual(self.output.read_bytes(), b"key")

    def test_given_pulp_final_200_when_canonical_redirects_then_exact_same_path(self):
        for status in sorted(public.REDIRECTS):
            with self.subTest(status=status):
                self.assertEqual(self.run_download([Response(CANONICAL,status,locations=[MIRROR]),
                                                   Response(MIRROR,body=PAYLOAD)]), [CANONICAL,MIRROR])
                self.output.unlink()

    def test_given_exact_two_hop_storage_chain_when_downloaded_then_only_approved_requests(self):
        for first in sorted(public.REDIRECTS):
            for second in sorted(public.REDIRECTS):
                with self.subTest(first=first,second=second):
                    self.assertEqual(self.run_download([Response(CANONICAL,first,locations=[MIRROR]),
                                                       Response(MIRROR,second,locations=[STORAGE]),
                                                       Response(STORAGE,body=PAYLOAD)]),
                                     [CANONICAL,MIRROR,STORAGE])
                    self.assertEqual(self.output.read_bytes(),PAYLOAD)
                    self.output.unlink()

    def refuse(self, responses, *, kind="rpm", expected=SHA, version=VERSION, calls_expected=None):
        calls = []
        def opener(url):
            index = len(calls)
            calls.append(url)
            self.assertLess(index,len(responses),"unexpected extra request")
            return responses[index]
        with self.assertRaises(ValueError):
            public.download(kind,version,self.output,expected,opener=opener)
        self.assertFalse(self.output.exists(), "rejected download must not leave a partial artifact")
        if calls_expected is not None:
            self.assertEqual(len(calls),calls_expected)

    def test_given_unapproved_first_redirect_when_downloaded_then_never_contact_target(self):
        for target in (MIRROR.replace("packages.redhat.com","example.invalid"),
                       MIRROR.replace("https:","http:"),
                       MIRROR.replace("/cfvigil/","/repoticker/"),
                       MIRROR.replace("/fedora-45-","/fedora-44-"),
                       MIRROR.replace("1.1.0","1.1.1"),
                       MIRROR+"?extra=1", MIRROR+"#fragment", STORAGE):
            with self.subTest(target=target):
                self.refuse([Response(CANONICAL,301,locations=[target])],calls_expected=1)
        for locations in ([],[MIRROR,MIRROR],[MIRROR,"https://example.invalid/"]):
            self.refuse([Response(CANONICAL,301,locations=locations)],calls_expected=1)

    def test_given_unapproved_storage_shape_when_redirected_then_never_contact_target(self):
        invalid = (
            STORAGE.replace(public.STORAGE,"example.invalid"),
            STORAGE.replace("https:","http:"),
            STORAGE.replace(public.STORAGE,public.STORAGE+":443"),
            STORAGE.replace(public.STORAGE,"user@"+public.STORAGE),
            STORAGE.replace("/artifact/","/other/"),
            STORAGE.replace("12345678-1234-1234-1234-123456789abc","wrong"),
            STORAGE.replace("/"+SHA[:2]+"/","/ff/"),
            STORAGE.replace(SHA[2:],"f"*62),
            STORAGE.split("?")[0],
            STORAGE.replace("Expires=1800000000","Expires=not-a-number"),
            STORAGE.replace("Expires=1800000000","Expires=0"),
            STORAGE.replace("Signature=fixture%2Bfixture%3D","Signature="),
            STORAGE.replace("Signature=fixture%2Bfixture%3D&",""),
            STORAGE+"&Expires=1800000001", STORAGE+"&extra=1",
            STORAGE.replace("Signature=fixture%2Bfixture%3D","Signature=%xx"),
            STORAGE.replace("Signature=fixture%2Bfixture%3D","Signature=%0a"),
            STORAGE+"#fragment",
        )
        for target in invalid:
            with self.subTest(target=target.split("?")[0]):
                self.refuse([Response(CANONICAL,301,locations=[MIRROR]),
                             Response(MIRROR,302,locations=[target])],calls_expected=2)
        for locations in ([],[STORAGE,STORAGE]):
            self.refuse([Response(CANONICAL,301,locations=[MIRROR]),
                         Response(MIRROR,302,locations=locations)],calls_expected=2)

    def test_given_key_redirect_or_third_redirect_when_downloaded_then_refuse(self):
        self.refuse([Response(KEY,301,locations=[MIRROR])],kind="key",expected=None,calls_expected=1)
        self.refuse([Response(CANONICAL,301,locations=[MIRROR]),
                     Response(MIRROR,302,locations=[STORAGE]),
                     Response(STORAGE,302,locations=[STORAGE])],calls_expected=3)

    def test_given_bad_final_response_when_downloaded_then_refuse(self):
        for response in (Response(CANONICAL,303,locations=[MIRROR]),
                         Response(CANONICAL,403),Response(MIRROR,body=PAYLOAD),
                         Response(CANONICAL,body=PAYLOAD,encoding="gzip"),
                         Response(CANONICAL,body=b""),Response(CANONICAL,body=PAYLOAD+b"x")):
            self.refuse([response],calls_expected=1)
        with patch.object(public,"MAX_PACKAGE",1):
            self.refuse([Response(CANONICAL,body=PAYLOAD)],calls_expected=1)

    def test_given_bad_digest_or_version_when_downloaded_then_no_request(self):
        for version in ("", "01.1.0","1.1.0/other","2147483648.1.0"):
            self.refuse([],version=version,calls_expected=0)
        for digest in (None,"a","A"*64):
            self.refuse([],expected=digest,calls_expected=0)

    def test_given_cli_failure_with_signed_url_when_reported_then_redacted(self):
        stderr=io.StringIO()
        with patch.object(public,"download",side_effect=ValueError(STORAGE)), \
             patch.object(sys,"argv",["copr_public_download.py","rpm","--version",VERSION,"--sha256",SHA,
                                      "--output",str(self.output)]),patch.object(sys,"stderr",stderr):
            with self.assertRaises(SystemExit) as error:
                public.main()
        self.assertEqual(error.exception.code,1)
        self.assertEqual(stderr.getvalue(),"COPR public download refused\n")

    def test_given_manual_http_opener_when_requested_then_no_authorization_or_auto_redirect(self):
        class Fixture:
            def open(self, request, timeout):
                self.request=request
                return Response(CANONICAL,body=PAYLOAD)
        fixture=Fixture()
        with patch.object(public.urllib.request,"build_opener",return_value=fixture) as build:
            public.open_response(CANONICAL).close()
            self.assertIsInstance(build.call_args.args[1],public.NoRedirect)
        self.assertEqual(fixture.request.get_method(),"GET")
        self.assertFalse(fixture.request.has_header("Authorization"))
        self.assertFalse(fixture.request.has_header("Referer"))
        self.assertIsNone(public.NoRedirect().redirect_request(None,None,301,None,None,MIRROR))


if __name__ == "__main__":
    unittest.main()
