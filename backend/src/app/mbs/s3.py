"""S3 CAS for MBS (Merkle Build Service): stdlib SigV4 (header auth + presigned URLs), no boto.

The platform provisions a SeaweedFS bucket (manifest ``services: [postgres, minio]``) and injects
``S3_ENDPOINT_URL`` / ``S3_ACCESS_KEY_ID`` / ``S3_SECRET_ACCESS_KEY`` / ``S3_BUCKET``. The CT talks to the
internal endpoint; presigned URLs handed to clients and Dagger engines use ``MBS_S3_PUBLIC_ENDPOINT``
(path-style, SigV4, ``us-east-1``). Layout: ``cas/<sha256>`` (gzip-1 of the raw bytes) and
``src/<owner>/<name>/<tree>.tar.gz`` (GitHub tarballs).
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

UNSIGNED = "UNSIGNED-PAYLOAD"
SINGLE_PUT_MAX = 64 << 20
PART_SIZE = 32 << 20


class S3Error(RuntimeError):
    pass


def cas_key(sha256: str) -> str:
    return f"cas/{sha256}"


def src_key(repo: str, tree: str) -> str:
    return f"src/{repo}/{tree}.tar.gz"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret: str, date: str, region: str) -> bytes:
    k = _hmac(("AWS4" + secret).encode(), date)
    k = _hmac(k, region)
    k = _hmac(k, "s3")
    return _hmac(k, "aws4_request")


def _enc(s: str, safe: str = "-_.~") -> str:
    return quote(s, safe=safe)


def _canon_query(q: dict[str, str]) -> str:
    return "&".join(f"{_enc(k)}={_enc(v)}" for k, v in sorted(q.items()))


class BlobStore(Protocol):
    configured: bool

    def presign(self, method: str, key: str, expires: int = 7200, query: dict[str, str] | None = None) -> str: ...
    def head(self, key: str) -> int | None: ...
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...
    def get(self, key: str) -> bytes | None: ...
    def create_multipart(self, key: str) -> str: ...
    def complete_multipart(self, key: str, upload_id: str, etags: list[str]) -> None: ...


class S3:
    """Minimal S3 client: SigV4 header auth for server-side calls, query auth for presigned URLs."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        *,
        public_endpoint: str = "",
        region: str = "us-east-1",
        timeout: float = 60.0,
        http: httpx.Client | None = None,
        clock=time.time,
    ):
        self.endpoint = endpoint.rstrip("/")
        self.public = (public_endpoint or endpoint).rstrip("/")
        self.ak, self._sk, self.bucket, self.region = access_key, secret_key, bucket, region
        self.clock = clock
        self._http = http or httpx.Client(timeout=timeout)
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.endpoint and self.ak and self._sk and self.bucket)

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------ signing
    def _path(self, key: str) -> str:
        return "/" + _enc(self.bucket) + "/" + _enc(key, safe="-_.~/")

    def _base_path(self, base: str) -> str:
        return urlsplit(base).path.rstrip("/")

    def presign(self, method: str, key: str, expires: int = 7200, query: dict[str, str] | None = None) -> str:
        now = datetime.fromtimestamp(self.clock(), UTC)
        amz, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        u = urlsplit(self.public)
        host = u.netloc
        path = self._base_path(self.public) + self._path(key)
        scope = f"{date}/{self.region}/s3/aws4_request"
        q = dict(query or {})
        q.update(
            {
                "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
                "X-Amz-Credential": f"{self.ak}/{scope}",
                "X-Amz-Date": amz,
                "X-Amz-Expires": str(int(expires)),
                "X-Amz-SignedHeaders": "host",
            }
        )
        cq = _canon_query(q)
        creq = "\n".join([method.upper(), path, cq, f"host:{host}\n", "host", UNSIGNED])
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(creq.encode()).hexdigest()])
        sig = hmac.new(_signing_key(self._sk, date, self.region), sts.encode(), hashlib.sha256).hexdigest()
        return f"{u.scheme}://{host}{path}?{cq}&X-Amz-Signature={sig}"

    def _request(
        self, method: str, key: str, *, query: dict[str, str] | None = None, body: bytes = b"", headers=None
    ) -> httpx.Response:
        if not self.configured:
            raise S3Error("S3 is not configured (S3_ENDPOINT_URL/S3_ACCESS_KEY_ID/S3_SECRET_ACCESS_KEY/S3_BUCKET)")
        now = datetime.fromtimestamp(self.clock(), UTC)
        amz, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        u = urlsplit(self.endpoint)
        host = u.netloc
        path = self._base_path(self.endpoint) + self._path(key)
        payload = hashlib.sha256(body).hexdigest()
        q = dict(query or {})
        cq = _canon_query(q)
        hdrs = {"host": host, "x-amz-content-sha256": payload, "x-amz-date": amz}
        for k, v in (headers or {}).items():
            hdrs[k.lower()] = v
        signed = sorted(hdrs)
        canon_h = "".join(f"{k}:{str(hdrs[k]).strip()}\n" for k in signed)
        creq = "\n".join([method, path, cq, canon_h, ";".join(signed), payload])
        scope = f"{date}/{self.region}/s3/aws4_request"
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(creq.encode()).hexdigest()])
        sig = hmac.new(_signing_key(self._sk, date, self.region), sts.encode(), hashlib.sha256).hexdigest()
        out = {k: v for k, v in hdrs.items() if k != "host"}
        out["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.ak}/{scope}, SignedHeaders={';'.join(signed)}, Signature={sig}"
        )
        url = f"{u.scheme}://{host}{path}" + (f"?{cq}" if cq else "")
        try:
            return self._http.request(method, url, content=body or None, headers=out)
        except httpx.HTTPError as e:
            raise S3Error(f"{method} {key}: {type(e).__name__}") from None

    # ------------------------------------------------------------ operations
    def head(self, key: str) -> int | None:
        r = self._request("HEAD", key)
        if r.status_code == 404:
            return None
        if r.status_code >= 300:
            raise S3Error(f"HEAD {key}: HTTP {r.status_code}")
        return int(r.headers.get("content-length") or 0)

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        r = self._request("PUT", key, body=data, headers={"content-type": content_type})
        if r.status_code >= 300:
            raise S3Error(f"PUT {key}: HTTP {r.status_code}")

    def delete(self, key: str) -> None:
        r = self._request("DELETE", key)
        if r.status_code >= 300 and r.status_code != 404:
            raise S3Error(f"DELETE {key}: HTTP {r.status_code}")

    def get(self, key: str) -> bytes | None:
        r = self._request("GET", key)
        if r.status_code == 404:
            return None
        if r.status_code >= 300:
            raise S3Error(f"GET {key}: HTTP {r.status_code}")
        return r.content

    def create_multipart(self, key: str) -> str:
        r = self._request("POST", key, query={"uploads": ""})
        if r.status_code >= 300:
            raise S3Error(f"CreateMultipartUpload {key}: HTTP {r.status_code}")
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError:
            raise S3Error("CreateMultipartUpload: unparseable answer") from None
        for el in root.iter():
            if el.tag.endswith("UploadId") and el.text:
                return el.text
        raise S3Error("CreateMultipartUpload: no UploadId")

    def complete_multipart(self, key: str, upload_id: str, etags: list[str]) -> None:
        parts = "".join(
            f"<Part><PartNumber>{i}</PartNumber><ETag>{_xml_escape(_quote_etag(e))}</ETag></Part>"
            for i, e in enumerate(etags, 1)
        )
        body = f"<CompleteMultipartUpload>{parts}</CompleteMultipartUpload>".encode()
        r = self._request("POST", key, query={"uploadId": upload_id}, body=body, headers={"content-type": "text/xml"})
        if r.status_code >= 300 or b"<Error>" in r.content[:512]:
            raise S3Error(f"CompleteMultipartUpload {key}: HTTP {r.status_code}")


def _quote_etag(e: str) -> str:
    e = e.strip()
    return e if e.startswith('"') else f'"{e}"'


def _xml_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class MemS3:
    """In-memory bucket (demo mode and tests). Presigned URLs are ``mem://`` placeholders."""

    configured = True

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.multipart: dict[str, dict] = {}
        self._n = 0

    def presign(self, method: str, key: str, expires: int = 7200, query: dict[str, str] | None = None) -> str:
        q = "&".join(f"{k}={v}" for k, v in sorted((query or {}).items()))
        return f"mem://{method.upper()}/{key}" + (f"?{q}" if q else "")

    def head(self, key: str) -> int | None:
        b = self.objects.get(key)
        return None if b is None else len(b)

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self.objects[key] = bytes(data)

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def get(self, key: str) -> bytes | None:
        return self.objects.get(key)

    def create_multipart(self, key: str) -> str:
        self._n += 1
        uid = f"mem-upload-{self._n}"
        self.multipart[uid] = {"key": key, "parts": {}}
        return uid

    def upload_part(self, upload_id: str, n: int, data: bytes) -> str:
        self.multipart[upload_id]["parts"][n] = data
        return hashlib.md5(data).hexdigest()  # noqa: S324 - S3 ETag semantics

    def complete_multipart(self, key: str, upload_id: str, etags: list[str]) -> None:
        mp = self.multipart.pop(upload_id, None)
        if mp is None or mp["key"] != key:
            raise S3Error("unknown upload")
        parts = mp["parts"]
        if sorted(parts) != list(range(1, len(etags) + 1)):
            raise S3Error("missing parts")
        self.objects[key] = b"".join(parts[i] for i in sorted(parts))


def build_s3(settings) -> S3 | MemS3 | None:
    if settings.cicd_demo_mode and not settings.s3_endpoint_url:
        return MemS3()
    s = S3(
        settings.s3_endpoint_url,
        settings.s3_access_key_id,
        settings.s3_secret_access_key.get_secret_value(),
        settings.s3_bucket,
        public_endpoint=settings.mbs_s3_public_endpoint,
        region=settings.mbs_s3_region,
    )
    return s if s.configured else None
