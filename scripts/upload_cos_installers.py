#!/usr/bin/env python3
"""Upload built Local Agent GUI installers and manifest.json to Tencent COS.

Uses Tencent COS V5 Multipart Upload (default 2 MiB parts) with:
- Multi-threaded concurrent part uploads (`ThreadPoolExecutor`) and optional multi-file concurrency,
  with isolated per-request / per-part temporary files to prevent cross-thread races.
- Fast-fail blackhole connection guards (`connect-timeout=8s`, `speed-time=6s`, `part-max-time=15s`,
  `max-attempts=12`, jittered 0.5-2.35s backoff) so cross-border GitHub Actions -> ap-beijing COS
  stalled TCP connections fail fast and retry independently.
- Optional single-file upload mode (`--single-file`) so macOS/Windows build runners upload their own
  installer in parallel across distinct runner IPs, plus `--verify-existing-binaries` so `merge-manifest`
  HEAD-verifies all binaries (falling back to uploading any missing/mismatched binary) before atomically
  uploading `manifest.json`.
- Active multipart tracking with `SIGTERM`/`SIGINT` abort handler and stale incomplete upload cleanup.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import random
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, urlparse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

DEFAULT_BUCKET = "huokekongjian-lite-1303033034"
DEFAULT_REGION = "ap-beijing"
DEFAULT_PREFIX = "workshop-agent-installers"
DEFAULT_PART_SIZE_BYTES = 2 * 1024 * 1024  # 2 MiB (COS minimum non-final part is 1 MiB)
DEFAULT_MAX_ATTEMPTS = 12
DEFAULT_CONNECT_TIMEOUT = 12
DEFAULT_PART_MAX_TIME = 35
DEFAULT_SIMPLE_MAX_TIME = 45
DEFAULT_SPEED_LIMIT = 4096
DEFAULT_SPEED_TIME = 20
DEFAULT_PART_WORKERS = 3
DEFAULT_FILE_WORKERS = 2


def _resolve_curl_binary() -> str:
    if os.name == "nt":
        return shutil.which("curl.exe") or shutil.which("curl") or "curl.exe"
    return shutil.which("curl") or "curl"


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _resolve_scheme_and_host(bucket: str, region: str, endpoint: str = "") -> tuple[str, str]:
    ep = (endpoint or "").strip().rstrip("/")
    if not ep:
        return "https", f"{bucket}.cos.{region}.myqcloud.com"
    if "://" not in ep:
        ep = f"https://{ep}"
    parsed = urlparse(ep)
    scheme = parsed.scheme or "https"
    host = parsed.netloc
    if not host:
        raise ValueError(f"Invalid COS endpoint: {endpoint!r}")
    return scheme, host


def cos_v5_presign(
    *,
    scheme: str,
    host: str,
    secret_id: str,
    secret_key: str,
    method: str,
    key: str,
    expires_in: int = 600,
    sign_headers: dict[str, str] | None = None,
    query_params: dict[str, str] | None = None,
    now_ts: int | None = None,
) -> str:
    uri = "/" + quote(key.lstrip("/"), safe="/")
    ts = int(time.time()) if now_ts is None else int(now_ts)
    ttl = max(60, min(86400, int(expires_in)))
    kt = f"{ts - 60};{ts + ttl}"
    sign_key = hmac.new(secret_key.encode("utf-8"), kt.encode("utf-8"), hashlib.sha1).hexdigest()

    hdrs: dict[str, str] = {"host": host}
    if sign_headers:
        for hk, hv in sign_headers.items():
            hdrs[hk.lower().strip()] = str(hv).strip()
    hdr_keys = sorted(hdrs.keys())
    hdr_list = ";".join(hdr_keys)
    http_hdrs = "&".join(f"{quote(k, safe='')}={quote(hdrs[k], safe='')}" for k in hdr_keys)

    qps: dict[str, str] = {}
    if query_params:
        for qk, qv in query_params.items():
            qps[qk.lower().strip()] = str(qv)
    qp_keys = sorted(qps.keys())
    qp_list = ";".join(qp_keys)
    http_params = "&".join(f"{quote(k, safe='')}={quote(qps[k], safe='')}" for k in qp_keys)

    http_str = f"{method.lower()}\n{uri}\n{http_params}\n{http_hdrs}\n"
    sts = f"sha1\n{kt}\n{hashlib.sha1(http_str.encode('utf-8')).hexdigest()}\n"
    sig = hmac.new(sign_key.encode("utf-8"), sts.encode("utf-8"), hashlib.sha1).hexdigest()

    auth_qs = (
        f"q-sign-algorithm=sha1"
        f"&q-ak={quote(secret_id, safe='')}"
        f"&q-sign-time={quote(kt, safe='')}"
        f"&q-key-time={quote(kt, safe='')}"
        f"&q-header-list={quote(hdr_list, safe='')}"
        f"&q-url-param-list={quote(qp_list, safe='')}"
        f"&q-signature={sig}"
    )
    extra_qs = "&".join(
        f"{quote(k, safe='')}={quote(str(v), safe='')}" if str(v) != "" else quote(k, safe="")
        for k, v in (query_params or {}).items()
    )
    full_qs = f"{extra_qs}&{auth_qs}" if extra_qs else auth_qs
    return f"{scheme}://{host}{uri}?{full_qs}"


def _parse_header_value(headers_text: str, name: str) -> str:
    target = name.lower() + ":"
    value = ""
    for line in headers_text.splitlines():
        if line.lower().startswith(target):
            value = line.split(":", 1)[1].strip()
    return value


def _extract_xml_text(xml_text: str, tag_name: str) -> str:
    if not xml_text.strip():
        return ""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    if _strip_ns(root.tag) == tag_name:
        return (root.text or "").strip()
    for elem in root.iter():
        if _strip_ns(elem.tag) == tag_name:
            return (elem.text or "").strip()
    return ""


def _xml_has_error(xml_text: str) -> str | None:
    if not xml_text.strip():
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    if _strip_ns(root.tag) == "Error":
        code = _extract_xml_text(xml_text, "Code") or "UnknownError"
        msg = _extract_xml_text(xml_text, "Message") or xml_text.strip()[:200]
        return f"{code}: {msg}"
    return None


def _parse_multipart_uploads_xml(xml_text: str) -> list[dict[str, str]]:
    if not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict[str, str]] = []
    for elem in root.iter():
        if _strip_ns(elem.tag) != "Upload":
            continue
        item: dict[str, str] = {}
        for child in elem:
            cname = _strip_ns(child.tag)
            if cname in ("Key", "UploadId", "Initiated"):
                item[cname.lower()] = (child.text or "").strip()
        if item.get("key") and item.get("uploadid"):
            out.append(item)
    return out


def _build_complete_xml(parts: list[tuple[int, str]]) -> bytes:
    items = []
    for part_num, etag in sorted(parts, key=lambda x: x[0]):
        clean_etag = etag.strip()
        if clean_etag and not (clean_etag.startswith('"') and clean_etag.endswith('"')):
            clean_etag = f'"{clean_etag}"'
        items.append(f"<Part><PartNumber>{part_num}</PartNumber><ETag>{xml_escape(clean_etag)}</ETag></Part>")
    return f"<CompleteMultipartUpload>{''.join(items)}</CompleteMultipartUpload>".encode("utf-8")


def _parse_iso_utc(raw: str) -> datetime | None:
    val = (raw or "").strip()
    if not val:
        return None
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _content_type_for_filename(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".exe"):
        return "application/vnd.microsoft.portable-executable"
    if lower.endswith(".json"):
        return "application/json; charset=utf-8"
    return "application/octet-stream"


class CosMultipartUploader:
    """Zero-dependency Tencent COS V5 uploader with concurrent Multipart Upload and fast-fail retries."""

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        secret_id: str,
        secret_key: str,
        endpoint: str = "",
        part_size: int = DEFAULT_PART_SIZE_BYTES,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
        part_max_time: int = DEFAULT_PART_MAX_TIME,
        simple_max_time: int = DEFAULT_SIMPLE_MAX_TIME,
        speed_limit: int = DEFAULT_SPEED_LIMIT,
        speed_time: int = DEFAULT_SPEED_TIME,
        part_workers: int = DEFAULT_PART_WORKERS,
        backoff_base: float = 0.5,
        backoff_cap: float = 2.0,
    ) -> None:
        self.bucket = bucket.strip()
        self.region = region.strip() or DEFAULT_REGION
        self.secret_id = secret_id.strip()
        self.secret_key = secret_key.strip()
        self.scheme, self.host = _resolve_scheme_and_host(self.bucket, self.region, endpoint)
        self.part_size = max(1, int(part_size))
        self.max_attempts = max(1, int(max_attempts))
        self.connect_timeout = max(1, int(connect_timeout))
        self.part_max_time = max(5, int(part_max_time))
        self.simple_max_time = max(5, int(simple_max_time))
        self.speed_limit = max(0, int(speed_limit))
        self.speed_time = max(0, int(speed_time))
        self.part_workers = max(1, int(part_workers))
        self.backoff_base = max(0.0, float(backoff_base))
        self.backoff_cap = max(self.backoff_base, float(backoff_cap))
        self._curl_bin = _resolve_curl_binary()
        self._print_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_uploads: set[tuple[str, str]] = set()
        self.cancel_event = threading.Event()

    def _log(self, msg: str) -> None:
        with self._print_lock:
            print(msg, flush=True)

    def _retry_sleep(self, attempt: int) -> None:
        delay = min(self.backoff_cap, self.backoff_base * attempt) + random.uniform(0.0, 0.35)
        if delay > 0:
            time.sleep(delay)

    def _track_upload(self, key: str, upload_id: str) -> None:
        with self._active_lock:
            self._active_uploads.add((key, upload_id))

    def _untrack_upload(self, key: str, upload_id: str) -> None:
        with self._active_lock:
            self._active_uploads.discard((key, upload_id))

    def abort_active_uploads(self) -> list[tuple[str, str]]:
        """Best-effort abort of all currently tracked in-flight multipart uploads (e.g. on SIGTERM)."""
        with self._active_lock:
            pending = list(self._active_uploads)
            self._active_uploads.clear()
        aborted: list[tuple[str, str]] = []
        if not pending:
            return aborted
        with tempfile.TemporaryDirectory(prefix="cos-abort-") as td:
            tmp_dir = Path(td)
            for key, upload_id in pending:
                self._log(f"Aborting in-flight COS multipart upload: key={key} uploadId={upload_id}")
                self._abort_multipart(key=key, upload_id=upload_id, tmp_dir=tmp_dir, max_time=8)
                aborted.append((key, upload_id))
        return aborted

    def presign(
        self,
        method: str,
        key: str,
        *,
        expires_in: int = 600,
        sign_headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
    ) -> str:
        return cos_v5_presign(
            scheme=self.scheme,
            host=self.host,
            secret_id=self.secret_id,
            secret_key=self.secret_key,
            method=method,
            key=key,
            expires_in=expires_in,
            sign_headers=sign_headers,
            query_params=query_params,
        )

    def _run_curl(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        data_file: Path | None = None,
        max_time: int = 20,
        use_speed_guard: bool = False,
        head_only: bool = False,
        tmp_dir: Path,
    ) -> tuple[int, str, float, str, str, str]:
        req_tok = secrets.token_hex(6)
        resp_file = tmp_dir / f"resp-{req_tok}.bin"
        hdr_file = tmp_dir / f"hdr-{req_tok}.txt"

        cmd = [
            self._curl_bin,
            "-sS",
            "--http1.1",
            "--connect-timeout",
            str(self.connect_timeout),
            "--max-time",
            str(max_time),
        ]
        if use_speed_guard and self.speed_limit > 0 and self.speed_time > 0:
            cmd.extend(["--speed-limit", str(self.speed_limit), "--speed-time", str(self.speed_time)])
        if head_only:
            cmd.append("-I")
        else:
            cmd.extend(["-X", method])
        cmd.extend(["-H", "Expect:"])
        for hk, hv in (headers or {}).items():
            cmd.extend(["-H", f"{hk}: {hv}"])
        if data_file is not None:
            cmd.extend(["--data-binary", f"@{data_file}"])
        cmd.extend([
            "-D",
            str(hdr_file),
            "-o",
            str(resp_file),
            "-w",
            "%{http_code} %{speed_upload}",
            url,
        ])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True)
            out_parts = (res.stdout or "").strip().split()
            http_code = out_parts[0] if out_parts else "000"
            try:
                speed_bps = float(out_parts[1]) if len(out_parts) > 1 else 0.0
            except ValueError:
                speed_bps = 0.0
            hdr_text = hdr_file.read_text(encoding="utf-8", errors="replace") if hdr_file.is_file() else ""
            body_text = resp_file.read_text(encoding="utf-8", errors="replace") if resp_file.is_file() else ""
            return res.returncode, http_code, speed_bps, hdr_text, body_text, (res.stderr or "").strip()
        finally:
            for f in (resp_file, hdr_file):
                try:
                    if f.exists():
                        f.unlink()
                except OSError:
                    pass

    def head_meta(self, key: str, *, tmp_dir: Path | None = None, allow_missing: bool = False) -> tuple[int, str]:
        """Return `(content_length, x_cos_meta_sha256)` for `key` (`(-1, '')` when 404 & allow_missing)."""
        last_err = ""
        for attempt in range(1, 5):
            with tempfile.TemporaryDirectory(prefix="cos-head-") as td:
                work_dir = tmp_dir or Path(td)
                url = self.presign("HEAD", key, expires_in=120)
                rc, http_code, _, hdr_text, _, stderr = self._run_curl(
                    method="HEAD",
                    url=url,
                    max_time=15,
                    head_only=True,
                    tmp_dir=work_dir,
                )
            if rc == 0 and http_code == "200":
                cl = _parse_header_value(hdr_text, "Content-Length")
                meta_sha = _parse_header_value(hdr_text, "x-cos-meta-sha256").strip().lower()
                return (int(cl) if cl.isdigit() else -1), meta_sha
            if allow_missing and rc == 0 and http_code == "404":
                return -1, ""
            last_err = f"rc={rc} http={http_code} stderr={stderr[:200]}"
            if attempt < 4:
                self._retry_sleep(attempt)
        raise RuntimeError(f"HEAD failed for {key}: {last_err}")

    def head_size(self, key: str, *, tmp_dir: Path | None = None, allow_missing: bool = False) -> int:
        size, _ = self.head_meta(key, tmp_dir=tmp_dir, allow_missing=allow_missing)
        return size

    def cleanup_stale_uploads(self, prefix: str, *, older_than_seconds: int = 3600) -> list[tuple[str, str]]:
        """List and abort stale incomplete multipart uploads under `prefix/` to avoid orphan storage charges."""
        clean_prefix = prefix.strip("/")
        query_prefix = f"{clean_prefix}/" if clean_prefix else ""
        aborted: list[tuple[str, str]] = []
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory(prefix="cos-list-uploads-") as td:
            tmp_dir = Path(td)
            qp = {"uploads": ""}
            if query_prefix:
                qp["prefix"] = query_prefix
            url = self.presign("GET", "", expires_in=120, query_params=qp)
            rc, http_code, _, _, body_text, stderr = self._run_curl(
                method="GET",
                url=url,
                max_time=15,
                tmp_dir=tmp_dir,
            )
            if rc != 0 or http_code != "200":
                self._log(
                    f"Skipping stale multipart cleanup (prefix={query_prefix}): "
                    f"rc={rc} http={http_code} stderr={stderr[:160]}"
                )
                return aborted
            for item in _parse_multipart_uploads_xml(body_text):
                init_dt = _parse_iso_utc(item.get("initiated", ""))
                age_sec = (now - init_dt).total_seconds() if init_dt is not None else float("inf")
                if age_sec < older_than_seconds:
                    continue
                key = item["key"]
                uid = item["uploadid"]
                self._log(
                    f"Aborting stale COS multipart upload (age={int(age_sec)}s): key={key} uploadId={uid}"
                )
                self._abort_multipart(key=key, upload_id=uid, tmp_dir=tmp_dir, max_time=10)
                aborted.append((key, uid))
        return aborted

    def _upload_simple(self, local_path: Path, key: str, content_type: str, tmp_dir: Path, *, file_sha256: str = "") -> None:
        local_size = local_path.stat().st_size
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.cancel_event.is_set():
                raise RuntimeError("upload cancelled")
            started = time.monotonic()
            sign_hdrs = {"content-length": str(local_size), "content-type": content_type}
            req_hdrs = {"Content-Type": content_type, "Content-Length": str(local_size)}
            if file_sha256:
                sign_hdrs["x-cos-meta-sha256"] = file_sha256
                req_hdrs["x-cos-meta-sha256"] = file_sha256
            put_url = self.presign(
                "PUT",
                key,
                expires_in=600,
                sign_headers=sign_hdrs,
            )
            rc, http_code, speed_bps, _, body_text, stderr = self._run_curl(
                method="PUT",
                url=put_url,
                headers=req_hdrs,
                data_file=local_path,
                max_time=self.simple_max_time,
                use_speed_guard=(local_size >= 64 * 1024),
                tmp_dir=tmp_dir,
            )
            elapsed = time.monotonic() - started
            if rc == 0 and http_code in ("200", "201", "204"):
                remote_size = self.head_size(key, tmp_dir=tmp_dir)
                if remote_size == local_size:
                    self._log(
                        f"Uploaded {key} ({local_size} bytes in {elapsed:.1f}s, speed={speed_bps / 1024:.1f} KB/s)"
                    )
                    return
                last_err = f"size mismatch for {key}: local={local_size} remote={remote_size}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            self._log(
                f"Upload attempt {attempt}/{self.max_attempts} failed for {key} ({elapsed:.1f}s): {last_err}"
            )
            if attempt < self.max_attempts and not self.cancel_event.is_set():
                self._retry_sleep(attempt)
        raise SystemExit(f"Failed to upload {key} to COS: {last_err}")

    def _initiate_multipart(self, key: str, content_type: str, tmp_dir: Path, *, file_sha256: str = "") -> str:
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.cancel_event.is_set():
                raise RuntimeError("upload cancelled")
            sign_hdrs = {"content-type": content_type}
            req_hdrs = {"Content-Type": content_type, "Content-Length": "0"}
            if file_sha256:
                sign_hdrs["x-cos-meta-sha256"] = file_sha256
                req_hdrs["x-cos-meta-sha256"] = file_sha256
            url = self.presign(
                "POST",
                key,
                expires_in=600,
                sign_headers=sign_hdrs,
                query_params={"uploads": ""},
            )
            rc, http_code, _, _, body_text, stderr = self._run_curl(
                method="POST",
                url=url,
                headers=req_hdrs,
                max_time=15,
                tmp_dir=tmp_dir,
            )
            if rc == 0 and http_code == "200":
                xml_err = _xml_has_error(body_text)
                upload_id = _extract_xml_text(body_text, "UploadId")
                if not xml_err and upload_id:
                    return upload_id
                last_err = f"invalid initiate response: err={xml_err} body={body_text[:240]}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            self._log(f"Multipart initiate attempt {attempt}/{self.max_attempts} failed for {key}: {last_err}")
            if attempt < self.max_attempts and not self.cancel_event.is_set():
                self._retry_sleep(attempt)
        raise RuntimeError(f"Failed to initiate multipart upload for {key}: {last_err}")

    def _upload_part(
        self,
        *,
        key: str,
        upload_id: str,
        part_number: int,
        total_parts: int,
        part_file: Path,
        tmp_dir: Path,
        local_cancel: threading.Event,
    ) -> str:
        part_len = part_file.stat().st_size
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.cancel_event.is_set() or local_cancel.is_set():
                raise RuntimeError(f"part {part_number} cancelled")
            started = time.monotonic()
            url = self.presign(
                "PUT",
                key,
                expires_in=600,
                sign_headers={"content-length": str(part_len)},
                query_params={"partNumber": str(part_number), "uploadId": upload_id},
            )
            rc, http_code, speed_bps, hdr_text, body_text, stderr = self._run_curl(
                method="PUT",
                url=url,
                headers={"Content-Length": str(part_len)},
                data_file=part_file,
                max_time=self.part_max_time,
                use_speed_guard=(part_len >= 64 * 1024),
                tmp_dir=tmp_dir,
            )
            elapsed = time.monotonic() - started
            etag = _parse_header_value(hdr_text, "ETag")
            if rc == 0 and http_code in ("200", "201", "204") and etag:
                self._log(
                    f"  Part {part_number}/{total_parts} uploaded for {key} "
                    f"({part_len} bytes in {elapsed:.1f}s, speed={speed_bps / 1024:.1f} KB/s)"
                )
                return etag
            if rc == 0 and http_code in ("200", "201", "204") and not etag:
                last_err = f"missing ETag header for part {part_number}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            self._log(
                f"  Part {part_number}/{total_parts} attempt {attempt}/{self.max_attempts} failed for {key} "
                f"({elapsed:.1f}s): {last_err}"
            )
            if attempt < self.max_attempts and not (self.cancel_event.is_set() or local_cancel.is_set()):
                self._retry_sleep(attempt)
        raise RuntimeError(f"Failed to upload part {part_number}/{total_parts} for {key}: {last_err}")

    def _complete_multipart(
        self,
        *,
        key: str,
        upload_id: str,
        parts: list[tuple[int, str]],
        tmp_dir: Path,
    ) -> None:
        xml_payload = _build_complete_xml(parts)
        xml_file = tmp_dir / f"complete-{secrets.token_hex(6)}.xml"
        xml_file.write_bytes(xml_payload)
        last_err = ""
        try:
            for attempt in range(1, self.max_attempts + 1):
                if self.cancel_event.is_set():
                    raise RuntimeError("upload cancelled")
                url = self.presign(
                    "POST",
                    key,
                    expires_in=600,
                    sign_headers={"content-length": str(len(xml_payload)), "content-type": "application/xml"},
                    query_params={"uploadId": upload_id},
                )
                rc, http_code, _, _, body_text, stderr = self._run_curl(
                    method="POST",
                    url=url,
                    headers={"Content-Type": "application/xml", "Content-Length": str(len(xml_payload))},
                    data_file=xml_file,
                    max_time=25,
                    tmp_dir=tmp_dir,
                )
                if rc == 0 and http_code == "200":
                    xml_err = _xml_has_error(body_text)
                    if not xml_err:
                        return
                    last_err = f"COS XML error on complete: {xml_err}"
                else:
                    last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
                self._log(
                    f"Multipart complete attempt {attempt}/{self.max_attempts} failed for {key}: {last_err}"
                )
                if attempt < self.max_attempts and not self.cancel_event.is_set():
                    self._retry_sleep(attempt)
            raise RuntimeError(f"Failed to complete multipart upload for {key}: {last_err}")
        finally:
            try:
                if xml_file.exists():
                    xml_file.unlink()
            except OSError:
                pass

    def _abort_multipart(self, *, key: str, upload_id: str, tmp_dir: Path, max_time: int = 15) -> None:
        try:
            url = self.presign("DELETE", key, expires_in=120, query_params={"uploadId": upload_id})
            self._run_curl(method="DELETE", url=url, max_time=max_time, tmp_dir=tmp_dir)
        except Exception:
            pass

    def _upload_multipart(self, local_path: Path, key: str, content_type: str, tmp_dir: Path, *, file_sha256: str = "") -> None:
        local_size = local_path.stat().st_size
        total_parts = (local_size + self.part_size - 1) // self.part_size
        worker_count = max(1, min(self.part_workers, total_parts))
        started_all = time.monotonic()
        self._log(
            f"Starting COS multipart upload for {key} "
            f"({local_size} bytes, {total_parts} parts x {self.part_size} bytes, workers={worker_count})..."
        )
        upload_id = self._initiate_multipart(key, content_type, tmp_dir, file_sha256=file_sha256)
        self._track_upload(key, upload_id)
        local_cancel = threading.Event()
        uploaded_parts: list[tuple[int, str]] = []

        def _worker_upload_part(part_number: int, offset: int, length: int) -> tuple[int, str]:
            part_file = tmp_dir / f"part-{part_number:04d}-{secrets.token_hex(4)}.bin"
            try:
                with local_path.open("rb") as src:
                    src.seek(offset)
                    chunk = src.read(length)
                part_file.write_bytes(chunk)
                etag = self._upload_part(
                    key=key,
                    upload_id=upload_id,
                    part_number=part_number,
                    total_parts=total_parts,
                    part_file=part_file,
                    tmp_dir=tmp_dir,
                    local_cancel=local_cancel,
                )
                return part_number, etag
            finally:
                try:
                    if part_file.exists():
                        part_file.unlink()
                except OSError:
                    pass

        try:
            part_specs = [
                (pnum, (pnum - 1) * self.part_size, min(self.part_size, local_size - (pnum - 1) * self.part_size))
                for pnum in range(1, total_parts + 1)
            ]
            if worker_count == 1:
                for pnum, offset, length in part_specs:
                    uploaded_parts.append(_worker_upload_part(pnum, offset, length))
            else:
                with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="cos-part") as pool:
                    fut_map = {
                        pool.submit(_worker_upload_part, pnum, offset, length): pnum
                        for pnum, offset, length in part_specs
                    }
                    first_error: Exception | None = None
                    for fut in as_completed(fut_map):
                        try:
                            uploaded_parts.append(fut.result())
                        except Exception as exc:
                            if first_error is None:
                                first_error = exc
                                local_cancel.set()
                    if first_error is not None:
                        raise first_error

            uploaded_parts.sort(key=lambda x: x[0])
            if [p for p, _ in uploaded_parts] != list(range(1, total_parts + 1)):
                raise RuntimeError(f"incomplete part sequence for {key}: got {len(uploaded_parts)}/{total_parts}")

            self._complete_multipart(key=key, upload_id=upload_id, parts=uploaded_parts, tmp_dir=tmp_dir)
            self._untrack_upload(key, upload_id)
        except Exception as exc:
            self._untrack_upload(key, upload_id)
            self._abort_multipart(key=key, upload_id=upload_id, tmp_dir=tmp_dir)
            raise SystemExit(f"Failed to upload {key} to COS via multipart: {exc}") from exc

        remote_size = self.head_size(key, tmp_dir=tmp_dir)
        if remote_size != local_size:
            raise SystemExit(f"Failed to upload {key} to COS: size mismatch local={local_size} remote={remote_size}")
        elapsed_all = time.monotonic() - started_all
        avg_kbps = (local_size / max(elapsed_all, 0.001)) / 1024.0
        self._log(
            f"Uploaded {key} via multipart ({local_size} bytes, {total_parts} parts, "
            f"workers={worker_count} in {elapsed_all:.1f}s, avg={avg_kbps:.1f} KB/s)"
        )

    def upload_file(self, local_path: Path, key: str, content_type: str, *, file_sha256: str = "") -> None:
        local_size = local_path.stat().st_size
        sha = file_sha256.strip().lower() or _sha256_file(local_path)
        with tempfile.TemporaryDirectory(prefix="cos-upload-") as td:
            tmp_dir = Path(td)
            if local_size > self.part_size:
                self._upload_multipart(local_path, key, content_type, tmp_dir, file_sha256=sha)
            else:
                self._upload_simple(local_path, key, content_type, tmp_dir, file_sha256=sha)


def _install_signal_handlers(uploader: CosMultipartUploader) -> None:
    def _handle_signal(signum: int, _frame: object) -> None:
        sig_name = signal.Signals(signum).name if signum in signal.Signals._value2member_map_ else str(signum)
        uploader._log(f"Received {sig_name}; cancelling COS upload and aborting active multipart uploads...")
        uploader.cancel_event.set()
        uploader.abort_active_uploads()
        raise SystemExit(128 + signum)

    for sig_attr in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_attr, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass


def upload_single_installer_to_cos(
    *,
    local_file: Path,
    object_key: str,
    secret_id: str,
    secret_key: str,
    bucket: str = DEFAULT_BUCKET,
    region: str = DEFAULT_REGION,
    endpoint: str = "",
    part_size: int = DEFAULT_PART_SIZE_BYTES,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    part_max_time: int = DEFAULT_PART_MAX_TIME,
    speed_limit: int = DEFAULT_SPEED_LIMIT,
    speed_time: int = DEFAULT_SPEED_TIME,
    part_workers: int = DEFAULT_PART_WORKERS,
) -> dict[str, object]:
    if not local_file.is_file():
        raise SystemExit(f"Missing installer file: {local_file}")
    resolved_bucket = bucket.strip() or DEFAULT_BUCKET
    resolved_region = region.strip() or DEFAULT_REGION
    uploader = CosMultipartUploader(
        bucket=resolved_bucket,
        region=resolved_region,
        secret_id=secret_id,
        secret_key=secret_key,
        endpoint=endpoint,
        part_size=part_size,
        max_attempts=max_attempts,
        connect_timeout=connect_timeout,
        part_max_time=part_max_time,
        speed_limit=speed_limit,
        speed_time=speed_time,
        part_workers=part_workers,
    )
    _install_signal_handlers(uploader)
    ct = _content_type_for_filename(local_file.name)
    uploader.upload_file(local_file, object_key.lstrip("/"), ct)
    return {
        "bucket": resolved_bucket,
        "region": resolved_region,
        "host": uploader.host,
        "object_key": object_key.lstrip("/"),
        "size_bytes": local_file.stat().st_size,
    }


def sync_bundle_to_cos(
    *,
    bundle_dir: Path,
    manifest_path: Path,
    secret_id: str,
    secret_key: str,
    bucket: str = "",
    region: str = "",
    endpoint: str = "",
    part_size: int = DEFAULT_PART_SIZE_BYTES,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    part_max_time: int = DEFAULT_PART_MAX_TIME,
    speed_limit: int = DEFAULT_SPEED_LIMIT,
    speed_time: int = DEFAULT_SPEED_TIME,
    part_workers: int = DEFAULT_PART_WORKERS,
    file_workers: int = DEFAULT_FILE_WORKERS,
    verify_existing_binaries: bool = False,
    cleanup_stale_uploads_hours: float = 0.0,
) -> dict[str, object]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    resolved_bucket = bucket.strip() or str(manifest.get("cos_bucket") or DEFAULT_BUCKET).strip()
    resolved_region = region.strip() or str(manifest.get("cos_region") or DEFAULT_REGION).strip()
    prefix = str(manifest.get("cos_prefix") or DEFAULT_PREFIX).strip("/")

    uploader = CosMultipartUploader(
        bucket=resolved_bucket,
        region=resolved_region,
        secret_id=secret_id,
        secret_key=secret_key,
        endpoint=endpoint,
        part_size=part_size,
        max_attempts=max_attempts,
        connect_timeout=connect_timeout,
        part_max_time=part_max_time,
        speed_limit=speed_limit,
        speed_time=speed_time,
        part_workers=part_workers,
    )
    _install_signal_handlers(uploader)

    if cleanup_stale_uploads_hours > 0:
        uploader.cleanup_stale_uploads(prefix, older_than_seconds=int(cleanup_stale_uploads_hours * 3600))

    installer_tasks: list[tuple[Path, str, str]] = []
    for _os_key, item in sorted((manifest.get("installers") or {}).items()):
        filename = str(item["filename"])
        local_file = bundle_dir / filename
        if not local_file.is_file():
            raise SystemExit(f"Missing installer artifact in bundle: {local_file}")
        obj_key = str(item.get("cos_object_key") or f"{prefix}/{filename}").lstrip("/")
        ct = _content_type_for_filename(filename)
        installer_tasks.append((local_file, obj_key, ct))

    verified_existing_keys: list[str] = []
    pending_uploads: list[tuple[Path, str, str]] = []
    if verify_existing_binaries:
        for local_file, obj_key, ct in installer_tasks:
            local_size = local_file.stat().st_size
            local_sha = _sha256_file(local_file)
            try:
                remote_size, remote_sha = uploader.head_meta(obj_key, allow_missing=True)
            except Exception as exc:
                uploader._log(f"HEAD check failed for {obj_key} ({exc}); will upload from bundle.")
                remote_size, remote_sha = -1, ""
            if remote_size == local_size and remote_sha == local_sha:
                uploader._log(
                    f"Verified existing COS binary {obj_key} ({local_size} bytes, sha256={local_sha[:12]}); skipping re-upload."
                )
                verified_existing_keys.append(obj_key)
            else:
                uploader._log(
                    f"COS binary {obj_key} missing or mismatch "
                    f"(local={local_size}/{local_sha[:12]} remote={remote_size}/{remote_sha[:12] or 'none'}); "
                    "uploading from bundle..."
                )
                pending_uploads.append((local_file, obj_key, ct))
    else:
        pending_uploads = list(installer_tasks)

    # Upload all required binary installers (concurrently across files if >1) BEFORE manifest.json.
    fw = max(1, min(int(file_workers), max(1, len(pending_uploads))))
    if fw == 1 or len(pending_uploads) <= 1:
        for local_file, obj_key, ct in pending_uploads:
            uploader.upload_file(local_file, obj_key, ct)
    else:
        with ThreadPoolExecutor(max_workers=fw, thread_name_prefix="cos-file") as pool:
            futs = {
                pool.submit(uploader.upload_file, local_file, obj_key, ct): obj_key
                for local_file, obj_key, ct in pending_uploads
            }
            first_error: BaseException | None = None
            for fut in as_completed(futs):
                try:
                    fut.result()
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
                        uploader.cancel_event.set()
            if first_error is not None:
                uploader.abort_active_uploads()
                raise first_error

    # Final atomic manifest upload only after every binary object is verified on COS.
    manifest_key = f"{prefix}/manifest.json"
    uploader.upload_file(manifest_path, manifest_key, "application/json; charset=utf-8")

    uploaded_keys = [obj_key for _, obj_key, _ in installer_tasks] + [manifest_key]
    uploader._log(
        f"COS sync complete: bucket={resolved_bucket} region={resolved_region} "
        f"host={uploader.host} prefix={prefix} source_hash={manifest.get('source_hash')} "
        f"verified_existing={len(verified_existing_keys)} uploaded_binaries={len(pending_uploads)}"
    )
    return {
        "bucket": resolved_bucket,
        "region": resolved_region,
        "host": uploader.host,
        "prefix": prefix,
        "source_hash": manifest.get("source_hash"),
        "uploaded_keys": uploaded_keys,
        "verified_existing_keys": verified_existing_keys,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Upload agent installer bundle or single installer to Tencent COS via concurrent multipart upload."
    )
    parser.add_argument("--bundle-dir", default="bundle")
    parser.add_argument("--manifest", default="bundle/manifest.json")
    parser.add_argument("--single-file", default="", help="Upload a single installer file directly to --object-key.")
    parser.add_argument("--object-key", default="", help="Target COS object key when --single-file is set.")
    parser.add_argument(
        "--verify-existing-binaries",
        action="store_true",
        help="HEAD-verify binaries already uploaded by per-platform build runners; upload only missing/mismatched files before manifest.json.",
    )
    parser.add_argument("--part-size-mb", type=float, default=2.0)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--connect-timeout", type=int, default=DEFAULT_CONNECT_TIMEOUT)
    parser.add_argument("--part-max-time", type=int, default=DEFAULT_PART_MAX_TIME)
    parser.add_argument("--speed-limit", type=int, default=DEFAULT_SPEED_LIMIT)
    parser.add_argument("--speed-time", type=int, default=DEFAULT_SPEED_TIME)
    parser.add_argument("--part-workers", "--concurrency", dest="part_workers", type=int, default=DEFAULT_PART_WORKERS)
    parser.add_argument("--file-workers", type=int, default=DEFAULT_FILE_WORKERS)
    parser.add_argument(
        "--cleanup-stale-uploads-hours",
        type=float,
        default=0.0,
        help="If > 0, abort incomplete COS multipart uploads under the prefix older than this many hours.",
    )
    args = parser.parse_args(argv)

    secret_id = (os.environ.get("AGENT_COS_SECRET_ID") or os.environ.get("COS_SECRET_ID") or "").strip()
    secret_key = (os.environ.get("AGENT_COS_SECRET_KEY") or os.environ.get("COS_SECRET_KEY") or "").strip()
    if not secret_id or not secret_key:
        print("::warning::COS_SECRET_ID / COS_SECRET_KEY not configured; skipping Tencent COS upload.", flush=True)
        return 0

    part_size = max(1024 * 1024, int(args.part_size_mb * 1024 * 1024))
    bucket = (os.environ.get("AGENT_COS_BUCKET") or os.environ.get("COS_BUCKET") or "").strip()
    region = (os.environ.get("AGENT_COS_REGION") or os.environ.get("COS_REGION") or "").strip()
    endpoint = (os.environ.get("AGENT_COS_ENDPOINT") or os.environ.get("COS_ENDPOINT") or "").strip()

    if args.single_file:
        if not args.object_key:
            raise SystemExit("--object-key is required when --single-file is used")
        upload_single_installer_to_cos(
            local_file=Path(args.single_file),
            object_key=args.object_key,
            secret_id=secret_id,
            secret_key=secret_key,
            bucket=bucket or DEFAULT_BUCKET,
            region=region or DEFAULT_REGION,
            endpoint=endpoint,
            part_size=part_size,
            max_attempts=args.max_attempts,
            connect_timeout=args.connect_timeout,
            part_max_time=args.part_max_time,
            speed_limit=args.speed_limit,
            speed_time=args.speed_time,
            part_workers=args.part_workers,
        )
        return 0

    sync_bundle_to_cos(
        bundle_dir=Path(args.bundle_dir),
        manifest_path=Path(args.manifest),
        secret_id=secret_id,
        secret_key=secret_key,
        bucket=bucket,
        region=region,
        endpoint=endpoint,
        part_size=part_size,
        max_attempts=args.max_attempts,
        connect_timeout=args.connect_timeout,
        part_max_time=args.part_max_time,
        speed_limit=args.speed_limit,
        speed_time=args.speed_time,
        part_workers=args.part_workers,
        file_workers=args.file_workers,
        verify_existing_binaries=bool(args.verify_existing_binaries),
        cleanup_stale_uploads_hours=float(args.cleanup_stale_uploads_hours),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
