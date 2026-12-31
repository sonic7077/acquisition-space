#!/usr/bin/env python3
"""Upload built Local Agent GUI installers and manifest.json to Tencent COS.

Uses Tencent COS V5 Multipart Upload (default 2 MiB parts) with per-part fast timeout
and independent retries so cross-border GitHub Actions -> ap-beijing COS packet loss
only retries a single 2 MiB chunk instead of restarting a 16-18 MiB single PUT.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import quote, urlparse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

DEFAULT_BUCKET = "huokekongjian-lite-1303033034"
DEFAULT_REGION = "ap-beijing"
DEFAULT_PREFIX = "workshop-agent-installers"
DEFAULT_PART_SIZE_BYTES = 2 * 1024 * 1024  # 2 MiB (COS minimum non-final part is 1 MiB)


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
    extra_qs = "&".join(f"{quote(k, safe='')}={quote(str(v), safe='')}" for k, v in (query_params or {}).items())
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


def _build_complete_xml(parts: list[tuple[int, str]]) -> bytes:
    items = []
    for part_num, etag in sorted(parts, key=lambda x: x[0]):
        clean_etag = etag.strip()
        if clean_etag and not (clean_etag.startswith('"') and clean_etag.endswith('"')):
            clean_etag = f'"{clean_etag}"'
        items.append(f"<Part><PartNumber>{part_num}</PartNumber><ETag>{xml_escape(clean_etag)}</ETag></Part>")
    return f"<CompleteMultipartUpload>{''.join(items)}</CompleteMultipartUpload>".encode("utf-8")


class CosMultipartUploader:
    """Zero-dependency Tencent COS V5 uploader with Multipart Upload and per-part retries."""

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        secret_id: str,
        secret_key: str,
        endpoint: str = "",
        part_size: int = DEFAULT_PART_SIZE_BYTES,
        max_attempts: int = 8,
        connect_timeout: int = 15,
        part_max_time: int = 25,
        simple_max_time: int = 35,
        speed_limit: int = 32768,
        speed_time: int = 10,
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
        self.speed_limit = max(1, int(speed_limit))
        self.speed_time = max(1, int(speed_time))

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
        max_time: int = 30,
        use_speed_guard: bool = False,
        head_only: bool = False,
        tmp_dir: Path,
    ) -> tuple[int, str, float, str, str, str]:
        resp_file = tmp_dir / "resp.bin"
        hdr_file = tmp_dir / "headers.txt"
        for f in (resp_file, hdr_file):
            if f.exists():
                f.unlink()

        cmd = [
            "curl",
            "-sS",
            "--http1.1",
            "--connect-timeout",
            str(self.connect_timeout),
            "--max-time",
            str(max_time),
        ]
        if use_speed_guard:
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

    def head_size(self, key: str, *, tmp_dir: Path | None = None) -> int:
        last_err = ""
        for attempt in range(1, 5):
            with tempfile.TemporaryDirectory(prefix="cos-head-") as td:
                work_dir = tmp_dir or Path(td)
                url = self.presign("HEAD", key, expires_in=120)
                rc, http_code, _, hdr_text, _, stderr = self._run_curl(
                    method="HEAD",
                    url=url,
                    max_time=20,
                    head_only=True,
                    tmp_dir=work_dir,
                )
            if rc == 0 and http_code == "200":
                cl = _parse_header_value(hdr_text, "Content-Length")
                return int(cl) if cl.isdigit() else -1
            last_err = f"rc={rc} http={http_code} stderr={stderr[:200]}"
            if attempt < 4:
                time.sleep(attempt)
        raise RuntimeError(f"HEAD failed for {key}: {last_err}")

    def _upload_simple(self, local_path: Path, key: str, content_type: str, tmp_dir: Path) -> None:
        local_size = local_path.stat().st_size
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
            started = time.monotonic()
            put_url = self.presign(
                "PUT",
                key,
                expires_in=600,
                sign_headers={"content-length": str(local_size), "content-type": content_type},
            )
            rc, http_code, speed_bps, _, body_text, stderr = self._run_curl(
                method="PUT",
                url=put_url,
                headers={"Content-Type": content_type, "Content-Length": str(local_size)},
                data_file=local_path,
                max_time=self.simple_max_time,
                use_speed_guard=(local_size >= 64 * 1024),
                tmp_dir=tmp_dir,
            )
            elapsed = time.monotonic() - started
            if rc == 0 and http_code in ("200", "201", "204"):
                remote_size = self.head_size(key, tmp_dir=tmp_dir)
                if remote_size == local_size:
                    print(
                        f"Uploaded {key} ({local_size} bytes in {elapsed:.1f}s, speed={speed_bps / 1024:.1f} KB/s)",
                        flush=True,
                    )
                    return
                last_err = f"size mismatch for {key}: local={local_size} remote={remote_size}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            print(f"Upload attempt {attempt}/{self.max_attempts} failed for {key} ({elapsed:.1f}s): {last_err}", flush=True)
            if attempt < self.max_attempts:
                time.sleep(min(8.0, attempt * 1.5))
        raise SystemExit(f"Failed to upload {key} to COS: {last_err}")

    def _initiate_multipart(self, key: str, content_type: str, tmp_dir: Path) -> str:
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
            url = self.presign(
                "POST",
                key,
                expires_in=600,
                sign_headers={"content-type": content_type},
                query_params={"uploads": ""},
            )
            rc, http_code, _, _, body_text, stderr = self._run_curl(
                method="POST",
                url=url,
                headers={"Content-Type": content_type, "Content-Length": "0"},
                max_time=25,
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
            print(f"Multipart initiate attempt {attempt}/{self.max_attempts} failed for {key}: {last_err}", flush=True)
            if attempt < self.max_attempts:
                time.sleep(min(8.0, attempt * 1.5))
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
    ) -> str:
        part_len = part_file.stat().st_size
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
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
                print(
                    f"  Part {part_number}/{total_parts} uploaded for {key} "
                    f"({part_len} bytes in {elapsed:.1f}s, speed={speed_bps / 1024:.1f} KB/s)",
                    flush=True,
                )
                return etag
            if rc == 0 and http_code in ("200", "201", "204") and not etag:
                last_err = f"missing ETag header for part {part_number}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            print(
                f"  Part {part_number}/{total_parts} attempt {attempt}/{self.max_attempts} failed for {key} "
                f"({elapsed:.1f}s): {last_err}",
                flush=True,
            )
            if attempt < self.max_attempts:
                time.sleep(min(8.0, attempt * 1.5))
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
        xml_file = tmp_dir / "complete.xml"
        xml_file.write_bytes(xml_payload)
        last_err = ""
        for attempt in range(1, self.max_attempts + 1):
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
                max_time=30,
                tmp_dir=tmp_dir,
            )
            if rc == 0 and http_code == "200":
                xml_err = _xml_has_error(body_text)
                if not xml_err:
                    return
                last_err = f"COS XML error on complete: {xml_err}"
            else:
                last_err = f"rc={rc} http={http_code} stderr={stderr[:200]} body={body_text[:240]}"
            print(f"Multipart complete attempt {attempt}/{self.max_attempts} failed for {key}: {last_err}", flush=True)
            if attempt < self.max_attempts:
                time.sleep(min(8.0, attempt * 1.5))
        raise RuntimeError(f"Failed to complete multipart upload for {key}: {last_err}")

    def _abort_multipart(self, *, key: str, upload_id: str, tmp_dir: Path) -> None:
        try:
            url = self.presign("DELETE", key, expires_in=120, query_params={"uploadId": upload_id})
            self._run_curl(method="DELETE", url=url, max_time=20, tmp_dir=tmp_dir)
        except Exception:
            pass

    def _upload_multipart(self, local_path: Path, key: str, content_type: str, tmp_dir: Path) -> None:
        local_size = local_path.stat().st_size
        total_parts = (local_size + self.part_size - 1) // self.part_size
        started_all = time.monotonic()
        print(
            f"Starting COS multipart upload for {key} ({local_size} bytes, {total_parts} parts x {self.part_size} bytes)...",
            flush=True,
        )
        upload_id = self._initiate_multipart(key, content_type, tmp_dir)
        uploaded_parts: list[tuple[int, str]] = []
        part_file = tmp_dir / "part.bin"
        try:
            with local_path.open("rb") as src:
                for part_number in range(1, total_parts + 1):
                    chunk = src.read(self.part_size)
                    if not chunk:
                        break
                    part_file.write_bytes(chunk)
                    etag = self._upload_part(
                        key=key,
                        upload_id=upload_id,
                        part_number=part_number,
                        total_parts=total_parts,
                        part_file=part_file,
                        tmp_dir=tmp_dir,
                    )
                    uploaded_parts.append((part_number, etag))
            self._complete_multipart(key=key, upload_id=upload_id, parts=uploaded_parts, tmp_dir=tmp_dir)
        except Exception as exc:
            self._abort_multipart(key=key, upload_id=upload_id, tmp_dir=tmp_dir)
            raise SystemExit(f"Failed to upload {key} to COS via multipart: {exc}") from exc
        finally:
            if part_file.exists():
                part_file.unlink()

        remote_size = self.head_size(key, tmp_dir=tmp_dir)
        if remote_size != local_size:
            raise SystemExit(f"Failed to upload {key} to COS: size mismatch local={local_size} remote={remote_size}")
        elapsed_all = time.monotonic() - started_all
        avg_kbps = (local_size / max(elapsed_all, 0.001)) / 1024.0
        print(
            f"Uploaded {key} via multipart ({local_size} bytes, {total_parts} parts in {elapsed_all:.1f}s, avg={avg_kbps:.1f} KB/s)",
            flush=True,
        )

    def upload_file(self, local_path: Path, key: str, content_type: str) -> None:
        local_size = local_path.stat().st_size
        with tempfile.TemporaryDirectory(prefix="cos-upload-") as td:
            tmp_dir = Path(td)
            if local_size > self.part_size:
                self._upload_multipart(local_path, key, content_type, tmp_dir)
            else:
                self._upload_simple(local_path, key, content_type, tmp_dir)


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
    max_attempts: int = 8,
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
    )

    uploaded_keys: list[str] = []
    # Upload binary installers first so manifest.json only points to already-present COS objects.
    for _os_key, item in sorted((manifest.get("installers") or {}).items()):
        filename = str(item["filename"])
        local_file = bundle_dir / filename
        if not local_file.is_file():
            raise SystemExit(f"Missing installer artifact in bundle: {local_file}")
        obj_key = str(item.get("cos_object_key") or f"{prefix}/{filename}")
        ct = "application/vnd.microsoft.portable-executable" if filename.endswith(".exe") else "application/octet-stream"
        uploader.upload_file(local_file, obj_key, ct)
        uploaded_keys.append(obj_key)

    manifest_key = f"{prefix}/manifest.json"
    uploader.upload_file(manifest_path, manifest_key, "application/json; charset=utf-8")
    uploaded_keys.append(manifest_key)
    print(
        f"COS sync complete: bucket={resolved_bucket} region={resolved_region} "
        f"host={uploader.host} prefix={prefix} source_hash={manifest.get('source_hash')}",
        flush=True,
    )
    return {
        "bucket": resolved_bucket,
        "region": resolved_region,
        "host": uploader.host,
        "prefix": prefix,
        "source_hash": manifest.get("source_hash"),
        "uploaded_keys": uploaded_keys,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload agent installer bundle to Tencent COS via multipart upload.")
    parser.add_argument("--bundle-dir", default="bundle")
    parser.add_argument("--manifest", default="bundle/manifest.json")
    parser.add_argument("--part-size-mb", type=float, default=2.0)
    parser.add_argument("--max-attempts", type=int, default=8)
    args = parser.parse_args(argv)

    secret_id = (os.environ.get("COS_SECRET_ID") or "").strip()
    secret_key = (os.environ.get("COS_SECRET_KEY") or "").strip()
    if not secret_id or not secret_key:
        print("::warning::COS_SECRET_ID / COS_SECRET_KEY not configured; skipping Tencent COS upload.", flush=True)
        return 0

    sync_bundle_to_cos(
        bundle_dir=Path(args.bundle_dir),
        manifest_path=Path(args.manifest),
        secret_id=secret_id,
        secret_key=secret_key,
        bucket=(os.environ.get("COS_BUCKET") or "").strip(),
        region=(os.environ.get("COS_REGION") or "").strip(),
        endpoint=(os.environ.get("COS_ENDPOINT") or "").strip(),
        part_size=max(1024 * 1024, int(args.part_size_mb * 1024 * 1024)),
        max_attempts=args.max_attempts,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
