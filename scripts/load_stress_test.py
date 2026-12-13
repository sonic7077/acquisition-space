#!/usr/bin/env python3
"""3-round adaptive load & stress test runner for 获客空间.

Features:
- Zero paid third-party API spend (read-only authenticated business routes only)
- Zero dirty data left in production SQLite
- Real-time server telemetry polling (`GET /api/system/metrics`) every 3s
- Adaptive per-round duration & next-round virtual user scaling based on live
  CPU / RAM / Load / P95 / error telemetry, with a strict safety circuit breaker
- Generates structured JSON + executive-ready Chinese Markdown report
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import random
import statistics
import sys
import time
from typing import Any
from zoneinfo import ZoneInfo

import httpx

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


@dataclass
class EndpointSpec:
    name: str
    label: str
    path: str
    weight: int


BUSINESS_WORKLOAD: list[EndpointSpec] = [
    EndpointSpec("notifications", "消息通知与未读红点", "/api/notifications?limit=40", 20),
    EndpointSpec("materials", "选题库爆款素材列表", "/api/records/materials", 18),
    EndpointSpec("dashboard", "工作台数据总览", "/api/dashboard", 14),
    EndpointSpec("authors", "对标博主列表", "/api/records/authors", 10),
    EndpointSpec("drafts", "审稿文稿列表", "/api/drafts", 10),
    EndpointSpec("collection_status", "采集服务状态与配额", "/api/collection/status", 7),
    EndpointSpec("assets", "待发布任务列表", "/api/assets", 6),
    EndpointSpec("ops_accounts", "运营账号列表", "/api/ops/accounts", 5),
    EndpointSpec("ops_posts", "作品与数据列表", "/api/ops/posts", 4),
    EndpointSpec("schedules", "发布排期列表", "/api/schedules", 3),
    EndpointSpec("knowledge", "知识库文档列表", "/api/knowledge", 2),
    EndpointSpec("auth_me", "登录态与权限校验", "/api/auth/me", 1),
]


def _now_shanghai_str() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S CST")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 2)
    val = sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)
    return round(val, 2)


def _fmt(val: Any, suffix: str = "", digits: int = 1) -> str:
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val:.{digits}f}{suffix}"
    return f"{val}{suffix}"


def _build_client(base_url: str, cookies: httpx.Cookies | None = None, max_conn: int = 160) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        verify=False,
        trust_env=False,
        cookies=cookies,
        timeout=httpx.Timeout(20.0, connect=8.0),
        limits=httpx.Limits(max_connections=max_conn, max_keepalive_connections=min(120, max_conn)),
        headers={"Accept": "application/json"},
    )


@dataclass
class RoundTelemetry:
    samples: list[dict[str, Any]] = field(default_factory=list)
    poll_errors: list[str] = field(default_factory=list)
    pid_changed: bool = False
    observed_pids: set[int] = field(default_factory=set)

    def summarize(self) -> dict[str, Any]:
        if not self.samples:
            return {
                "sample_count": 0,
                "poll_errors": len(self.poll_errors),
                "pid_changed": self.pid_changed,
                "observed_pids": sorted(self.observed_pids),
                "host_cpu_avg": None,
                "host_cpu_peak": None,
                "host_iowait_peak": None,
                "proc_cpu_single_avg": None,
                "proc_cpu_single_peak": None,
                "proc_cpu_total_avg": None,
                "proc_cpu_total_peak": None,
                "mem_used_pct_avg": None,
                "mem_used_pct_peak": None,
                "mem_used_mb_peak": None,
                "mem_avail_mb_min": None,
                "rss_mb_avg": None,
                "rss_mb_peak": None,
                "load_1m_avg": None,
                "load_1m_peak": None,
                "open_fds_peak": None,
                "os_threads_peak": None,
                "python_threads_peak": None,
                "peak_in_flight": None,
                "wal_size_mb_peak": None,
                "server_window_5xx": 0,
                "server_window_unhandled": 0,
                "server_recent_errors": [],
            }

        def _vals(extractor):
            out = []
            for s in self.samples:
                v = extractor(s)
                if v is not None:
                    out.append(float(v))
            return out

        h_cpu = _vals(lambda s: s.get("cpu", {}).get("host_used_pct"))
        h_io = _vals(lambda s: s.get("cpu", {}).get("host_iowait_pct"))
        p_cpu = _vals(lambda s: s.get("process", {}).get("cpu_pct_single_core"))
        p_cpu_tot = _vals(lambda s: s.get("process", {}).get("cpu_pct_total_capacity"))
        m_pct = _vals(lambda s: s.get("memory", {}).get("used_pct"))
        m_used = _vals(lambda s: s.get("memory", {}).get("used_mb"))
        m_avail = _vals(lambda s: s.get("memory", {}).get("available_mb"))
        rss = _vals(lambda s: s.get("process", {}).get("rss_mb"))
        load1 = _vals(lambda s: s.get("cpu", {}).get("load_1m"))
        fds = _vals(lambda s: s.get("process", {}).get("open_fds"))
        os_th = _vals(lambda s: s.get("process", {}).get("os_threads"))
        py_th = _vals(lambda s: s.get("process", {}).get("python_threads"))
        inflight = _vals(lambda s: s.get("http", {}).get("window_peak_in_flight"))
        wal = _vals(lambda s: s.get("database", {}).get("wal_size_mb"))

        last = self.samples[-1]
        win_status = last.get("http", {}).get("window_status_counts", {})
        return {
            "sample_count": len(self.samples),
            "poll_errors": len(self.poll_errors),
            "pid_changed": self.pid_changed,
            "observed_pids": sorted(self.observed_pids),
            "host_cpu_avg": round(statistics.mean(h_cpu), 2) if h_cpu else None,
            "host_cpu_peak": round(max(h_cpu), 2) if h_cpu else None,
            "host_iowait_peak": round(max(h_io), 2) if h_io else None,
            "proc_cpu_single_avg": round(statistics.mean(p_cpu), 2) if p_cpu else None,
            "proc_cpu_single_peak": round(max(p_cpu), 2) if p_cpu else None,
            "proc_cpu_total_avg": round(statistics.mean(p_cpu_tot), 2) if p_cpu_tot else None,
            "proc_cpu_total_peak": round(max(p_cpu_tot), 2) if p_cpu_tot else None,
            "mem_used_pct_avg": round(statistics.mean(m_pct), 2) if m_pct else None,
            "mem_used_pct_peak": round(max(m_pct), 2) if m_pct else None,
            "mem_used_mb_peak": round(max(m_used), 1) if m_used else None,
            "mem_avail_mb_min": round(min(m_avail), 1) if m_avail else None,
            "rss_mb_avg": round(statistics.mean(rss), 1) if rss else None,
            "rss_mb_peak": round(max(rss), 1) if rss else None,
            "load_1m_avg": round(statistics.mean(load1), 2) if load1 else None,
            "load_1m_peak": round(max(load1), 2) if load1 else None,
            "open_fds_peak": int(max(fds)) if fds else None,
            "os_threads_peak": int(max(os_th)) if os_th else None,
            "python_threads_peak": int(max(py_th)) if py_th else None,
            "peak_in_flight": int(max(inflight)) if inflight else None,
            "wal_size_mb_peak": round(max(wal), 3) if wal else None,
            "server_window_5xx": int(win_status.get("5xx", 0)),
            "server_window_unhandled": int(last.get("http", {}).get("window_unhandled_exceptions", 0)),
            "server_recent_errors": last.get("recent_errors", []),
        }


async def run_single_round(
    *,
    round_index: int,
    round_name: str,
    vus: int,
    think_range: tuple[float, float],
    min_duration: float,
    base_duration: float,
    max_duration: float,
    poll_interval: float,
    base_url: str,
    cookies: httpx.Cookies,
    workload: list[EndpointSpec],
    baseline_pid: int | None,
    has_metrics_api: bool,
) -> dict[str, Any]:
    weights = [ep.weight for ep in workload]
    stop_event = asyncio.Event()
    records: list[tuple[str, int, float, str | None]] = []
    # (endpoint_name, status_code, latency_ms, error_kind)
    telemetry = RoundTelemetry()

    started_at = _now_shanghai_str()
    t0 = time.monotonic()

    monitor_client = _build_client(base_url, cookies=cookies, max_conn=8)
    load_client = _build_client(base_url, cookies=cookies, max_conn=max(64, vus * 2 + 16))

    # Reset server metrics window cleanly right before launching VUs
    if has_metrics_api:
        try:
            r = await monitor_client.get("/api/system/metrics?reset_window=true")
            if r.status_code == 200:
                snap = r.json()
                pid = snap.get("process", {}).get("pid")
                if pid:
                    telemetry.observed_pids.add(int(pid))
        except Exception as exc:
            telemetry.poll_errors.append(f"reset_window failed: {type(exc).__name__}: {exc}")

    async def vu_worker(vu_id: int) -> None:
        # Stagger ramp-up gently across first 2 seconds (or 0.4s in dry-run)
        ramp_window = min(2.5, max(0.3, min_duration * 0.1))
        await asyncio.sleep(random.uniform(0.0, ramp_window))
        while not stop_event.is_set():
            ep = random.choices(workload, weights=weights, k=1)[0]
            req_t0 = time.monotonic()
            status_code = 0
            err_kind = None
            try:
                resp = await load_client.get(ep.path)
                status_code = resp.status_code
                # Consume body so full serialization + transfer latency is measured accurately
                _ = resp.content
                if status_code >= 500:
                    err_kind = f"HTTP_{status_code}"
                elif status_code >= 400:
                    err_kind = f"HTTP_{status_code}"
            except httpx.TimeoutException:
                err_kind = "TIMEOUT"
            except httpx.ConnectError:
                err_kind = "CONNECT_ERROR"
            except Exception as exc:
                err_kind = type(exc).__name__
            latency_ms = (time.monotonic() - req_t0) * 1000.0
            records.append((ep.name, status_code, latency_ms, err_kind))

            if stop_event.is_set():
                break
            think = random.uniform(think_range[0], think_range[1])
            if think > 0:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=think)
                except asyncio.TimeoutError:
                    pass

    circuit_broken = False
    stop_reason = f"完成标准压测窗口（{base_duration:.0f}s）"
    target_duration = base_duration
    extended = False
    high_cpu_streak = 0
    high_p95_streak = 0

    async def adaptive_monitor() -> None:
        nonlocal circuit_broken, stop_reason, target_duration, extended, high_cpu_streak, high_p95_streak
        while not stop_event.is_set():
            await asyncio.sleep(poll_interval)
            elapsed = time.monotonic() - t0

            snap = None
            if has_metrics_api:
                try:
                    resp = await monitor_client.get("/api/system/metrics")
                    if resp.status_code == 200:
                        snap = resp.json()
                        telemetry.samples.append(snap)
                        pid = snap.get("process", {}).get("pid")
                        if pid:
                            telemetry.observed_pids.add(int(pid))
                            if baseline_pid is not None and int(pid) != baseline_pid:
                                telemetry.pid_changed = True
                                circuit_broken = True
                                stop_reason = f"熔断终止：检测到服务端进程 PID 变更（{baseline_pid} -> {pid}），疑似崩溃重启"
                                stop_event.set()
                                return
                    else:
                        telemetry.poll_errors.append(f"metrics HTTP {resp.status_code}")
                except Exception as exc:
                    telemetry.poll_errors.append(f"metrics {type(exc).__name__}: {exc}")

            # Evaluate recent client-side errors and P95
            total_now = len(records)
            recent_slice = records[-min(total_now, max(40, vus * 2)):] if total_now else []
            severe_errs = sum(1 for _, st, _, ek in records if ek is not None and (st == 0 or st >= 500))
            severe_rate = (severe_errs / total_now) if total_now >= 20 else 0.0
            recent_lat = sorted(lat for _, _, lat, _ in recent_slice)
            recent_p95 = _percentile(recent_lat, 95) if len(recent_lat) >= 10 else 0.0

            host_cpu = snap.get("cpu", {}).get("host_used_pct") if snap else None
            proc_cpu_total = snap.get("process", {}).get("cpu_pct_total_capacity") if snap else None
            proc_cpu_single = snap.get("process", {}).get("cpu_pct_single_core") if snap else None
            # Effective whole-machine CPU pressure (0~100%): prefer Linux host CPU, fallback to normalized process CPU
            eff_cpu = host_cpu if host_cpu is not None else proc_cpu_total
            mem_pct = snap.get("memory", {}).get("used_pct") if snap else None
            mem_avail = snap.get("memory", {}).get("available_mb") if snap else None

            # Safety circuit breakers
            if severe_rate > 0.05 and total_now >= 20:
                circuit_broken = True
                stop_reason = f"熔断终止：服务端5xx/断连异常率达 {severe_rate * 100:.1f}%（>{5}% 阈值）"
                stop_event.set()
                return

            if eff_cpu is not None and eff_cpu >= 88.0:
                high_cpu_streak += 1
            else:
                high_cpu_streak = 0

            if high_cpu_streak >= 2:
                circuit_broken = True
                stop_reason = (
                    f"熔断终止：整机 CPU 连续 {high_cpu_streak} 次采样触顶"
                    f"（宿主机 {_fmt(host_cpu, '%')}, Web折合整机 {_fmt(proc_cpu_total, '%')}, 进程累计 {_fmt(proc_cpu_single, '%')}）"
                )
                stop_event.set()
                return

            if (mem_pct is not None and mem_pct >= 88.0) or (mem_avail is not None and mem_avail < 200.0):
                circuit_broken = True
                stop_reason = (
                    f"熔断终止：服务器内存紧张（占用 {_fmt(mem_pct, '%')}, 可用 {_fmt(mem_avail, ' MB')}）"
                )
                stop_event.set()
                return

            if recent_p95 > 5000.0:
                high_p95_streak += 1
            else:
                high_p95_streak = 0
            if high_p95_streak >= 2 and elapsed >= min_duration:
                circuit_broken = True
                stop_reason = f"熔断终止：近期 P95 响应持续超过 5000ms（当前 {recent_p95:.0f}ms）"
                stop_event.set()
                return

            # Adaptive duration adjustment based on live server headroom
            if not extended and elapsed >= base_duration:
                comfortable_cpu = (eff_cpu is None or eff_cpu < 55.0)
                comfortable_mem = (mem_pct is None or mem_pct < 75.0)
                if comfortable_cpu and comfortable_mem and severe_errs == 0 and max_duration > base_duration:
                    target_duration = min(max_duration, base_duration + 15.0)
                    extended = True
                    stop_reason = (
                        f"资源宽裕（整机CPU {_fmt(eff_cpu, '%')}, 进程累计 {_fmt(proc_cpu_single, '%')}），"
                        f"自动延长至 {target_duration:.0f}s 验证稳态"
                    )
                else:
                    stop_reason = (
                        f"中高负载稳态达标（整机CPU {_fmt(eff_cpu, '%')}, 进程累计 {_fmt(proc_cpu_single, '%')}），"
                        f"按标准窗口 {elapsed:.0f}s 结束"
                    )
                    stop_event.set()
                    return
            elif elapsed >= target_duration:
                stop_event.set()
                return

            # High-load early wind-down once min_duration has been gathered
            if elapsed >= min_duration and (eff_cpu is not None and eff_cpu >= 78.0):
                stop_reason = (
                    f"高负载预警（整机CPU {_fmt(eff_cpu, '%')}, 进程累计 {_fmt(proc_cpu_single, '%')}），"
                    f"在 {elapsed:.0f}s 提前收束以保护线上服务"
                )
                stop_event.set()
                return

    print(
        f"[Round {round_index}] 启动 {round_name}: {vus} 并发用户 | "
        f"自适应窗口 {min_duration:.0f}~{max_duration:.0f}s ...",
        flush=True,
    )
    vu_tasks = [asyncio.create_task(vu_worker(i)) for i in range(vus)]
    mon_task = asyncio.create_task(adaptive_monitor())

    await mon_task
    stop_event.set()
    await asyncio.gather(*vu_tasks, return_exceptions=True)

    # Final post-round metrics sample
    if has_metrics_api:
        try:
            r = await monitor_client.get("/api/system/metrics")
            if r.status_code == 200:
                snap = r.json()
                telemetry.samples.append(snap)
                pid = snap.get("process", {}).get("pid")
                if pid:
                    telemetry.observed_pids.add(int(pid))
                    if baseline_pid is not None and int(pid) != baseline_pid:
                        telemetry.pid_changed = True
        except Exception as exc:
            telemetry.poll_errors.append(f"final metrics failed: {type(exc).__name__}: {exc}")

    await load_client.aclose()
    await monitor_client.aclose()

    actual_duration = round(max(0.1, time.monotonic() - t0), 2)
    ended_at = _now_shanghai_str()

    # Aggregate client metrics
    all_lat = sorted(lat for _, _, lat, _ in records)
    total_reqs = len(records)
    ok_2xx = sum(1 for _, st, _, _ in records if 200 <= st < 300)
    err_4xx = sum(1 for _, st, _, _ in records if 400 <= st < 500)
    err_5xx = sum(1 for _, st, _, _ in records if st >= 500)
    err_net = sum(1 for _, st, _, ek in records if st == 0 and ek is not None)
    error_breakdown: dict[str, int] = defaultdict(int)
    by_ep: dict[str, list[tuple[int, float, str | None]]] = defaultdict(list)
    for name, st, lat, ek in records:
        by_ep[name].append((st, lat, ek))
        if ek:
            error_breakdown[ek] += 1

    ep_stats = {}
    for ep in workload:
        items = by_ep.get(ep.name, [])
        lats = sorted(x[1] for x in items)
        errs = sum(1 for st, _, ek in items if ek is not None)
        ep_stats[ep.name] = {
            "label": ep.label,
            "path": ep.path,
            "count": len(items),
            "errors": errs,
            "avg_ms": round(statistics.mean(lats), 2) if lats else 0.0,
            "p50_ms": _percentile(lats, 50),
            "p95_ms": _percentile(lats, 95),
            "p99_ms": _percentile(lats, 99),
            "max_ms": round(max(lats), 2) if lats else 0.0,
        }

    tel_summary = telemetry.summarize()
    result = {
        "round_index": round_index,
        "round_name": round_name,
        "vus": vus,
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_sec": actual_duration,
        "circuit_broken": circuit_broken,
        "stop_reason": stop_reason,
        "total_requests": total_reqs,
        "qps": round(total_reqs / actual_duration, 2),
        "ok_2xx": ok_2xx,
        "err_4xx": err_4xx,
        "err_5xx": err_5xx,
        "err_network": err_net,
        "success_rate_pct": round((ok_2xx / total_reqs) * 100.0, 2) if total_reqs else 0.0,
        "error_breakdown": dict(error_breakdown),
        "latency": {
            "avg_ms": round(statistics.mean(all_lat), 2) if all_lat else 0.0,
            "p50_ms": _percentile(all_lat, 50),
            "p95_ms": _percentile(all_lat, 95),
            "p99_ms": _percentile(all_lat, 99),
            "max_ms": round(max(all_lat), 2) if all_lat else 0.0,
        },
        "endpoints": ep_stats,
        "server": tel_summary,
    }
    print(
        f"[Round {round_index}] 完成: 时长={actual_duration}s | 请求={total_reqs} | "
        f"QPS={result['qps']} | Avg={result['latency']['avg_ms']}ms | "
        f"P95={result['latency']['p95_ms']}ms | 成功率={result['success_rate_pct']}% | "
        f"HostCPU峰={_fmt(tel_summary['host_cpu_peak'], '%')} | "
        f"WebCPU峰={_fmt(tel_summary['proc_cpu_single_peak'], '%')} | {stop_reason}",
        flush=True,
    )
    return result


def _choose_next_vus(prev_round: dict[str, Any], round_num: int, dry_run: bool) -> int:
    prev_vus = prev_round["vus"]
    if dry_run:
        return prev_vus + 2
    srv = prev_round["server"]
    h_cpu = srv.get("host_cpu_peak")
    p_cpu = srv.get("proc_cpu_total_peak")
    eff_cpu = h_cpu if h_cpu is not None else p_cpu
    p95 = prev_round["latency"]["p95_ms"]
    broken = prev_round["circuit_broken"]

    if round_num == 2:
        if broken:
            return max(10, prev_vus)
        if (eff_cpu is None or eff_cpu < 40.0) and p95 < 450.0:
            return max(prev_vus * 3, 30)
        if eff_cpu is None or eff_cpu < 65.0:
            return max(int(prev_vus * 2.5), 25)
        return max(int(prev_vus * 1.6), 16)

    # Round 3
    if broken:
        return max(15, int(prev_vus * 0.9))
    if (eff_cpu is None or eff_cpu < 50.0) and p95 < 700.0:
        return min(80, max(prev_vus * 2, 60))
    if eff_cpu is None or eff_cpu < 72.0:
        return min(60, max(int(prev_vus * 1.5), 45))
    return min(50, max(prev_vus + 5, int(prev_vus * 1.25)))


def render_markdown_report(report: dict[str, Any]) -> str:
    meta = report["meta"]
    base_srv = report.get("baseline_server") or {}
    rec_srv = report.get("recovery_server") or {}
    rounds = report["rounds"]
    baseline_eps = report.get("baseline_endpoints") or {}

    total_reqs = sum(r["total_requests"] for r in rounds)
    total_ok = sum(r["ok_2xx"] for r in rounds)
    total_5xx = sum(r["err_5xx"] for r in rounds)
    total_net = sum(r["err_network"] for r in rounds)
    total_4xx = sum(r["err_4xx"] for r in rounds)
    overall_ok_pct = round((total_ok / total_reqs) * 100.0, 2) if total_reqs else 0.0

    any_pid_change = any(r["server"].get("pid_changed") for r in rounds)
    if base_srv and rec_srv:
        if base_srv.get("process", {}).get("pid") != rec_srv.get("process", {}).get("pid"):
            any_pid_change = True

    all_server_errors: list[dict[str, Any]] = []
    seen_err_keys = set()
    for r in rounds:
        for e in r["server"].get("server_recent_errors", []):
            key = (e.get("timestamp"), e.get("path"), e.get("status_code"), e.get("error_type"))
            if key not in seen_err_keys:
                seen_err_keys.add(key)
                all_server_errors.append(e)

    total_unhandled = sum(r["server"].get("server_window_unhandled", 0) for r in rounds)
    max_vus = max((r["vus"] for r in rounds), default=0)
    max_qps = max((r["qps"] for r in rounds), default=0.0)
    weighted_avg_ms = round(
        sum(r["latency"]["avg_ms"] * r["total_requests"] for r in rounds) / total_reqs, 2
    ) if total_reqs else 0.0

    # Overall verdict
    if any_pid_change or total_unhandled > 0 or total_5xx > 0 or total_net > 0:
        verdict = "⚠️ 发现异常/崩溃风险（详见第 5 节异常审计）"
    elif any(r["circuit_broken"] for r in rounds):
        verdict = "🟡 稳定无崩溃，高并发轮次触发资源保护熔断（已定位容量上限）"
    else:
        verdict = "🟢 全部 3 轮压测平稳通过（0 崩溃、0 重启、0 服务端异常）"

    lines: list[str] = []
    lines.append(f"# 获客空间性能压力测试报告（{meta['label']}）")
    lines.append("")
    lines.append(f"> **综合结论**：{verdict}")
    lines.append("")
    lines.append("## 1. 测试概览与服务器基线配置")
    lines.append("")
    lines.append("| 项目 | 数值 |")
    lines.append("|---|---|")
    lines.append(f"| 执行时间 | {meta['started_at']} ~ {meta['ended_at']} |")
    lines.append(f"| 目标地址 | `{meta['base_url']}` |")
    lines.append(f"| 测试账号角色 | `{meta['account_role']}`（{meta['account_name']}，零第三方付费调用、零脏数据写入） |")
    lines.append(f"| 测试轮次与并发阶梯 | 共 {len(rounds)} 轮：{' → '.join(str(r['vus']) + ' 并发用户' for r in rounds)}（最高 {max_vus} 并发） |")
    lines.append(f"| 总业务请求数 / 总体成功率 | **{total_reqs:,} 次** / **{overall_ok_pct:.2f}%**（2xx: {total_ok:,}, 4xx: {total_4xx}, 5xx: {total_5xx}, 断连超时: {total_net}） |")
    lines.append(f"| 全程加权平均响应 / 最高吞吐 | **{weighted_avg_ms:.1f} ms** / **{max_qps:.1f} QPS** |")
    lines.append(f"| 崩溃 / 进程重启 / 未捕获异常 | {'**检测到 PID 变更（疑似重启）**' if any_pid_change else '**无崩溃、无重启**'} / 未捕获异常 **{total_unhandled}** 次 |")

    if base_srv:
        cpu_cores = base_srv.get("cpu", {}).get("cores")
        mem = base_srv.get("memory", {})
        disk = base_srv.get("disk", {})
        db = base_srv.get("database", {})
        proc = base_srv.get("process", {})
        lines.append(
            f"| 服务器规格与进程基线 | CPU `{cpu_cores} 核` · 内存 `{_fmt(mem.get('total_mb'), ' MB', 0)}`（压测前可用 `{_fmt(mem.get('available_mb'), ' MB', 0)}`）"
            f" · 磁盘已用 `{_fmt(disk.get('used_pct'), '%')}` · SQLite `{_fmt(db.get('db_size_mb'), ' MB', 2)}`（`{db.get('pool', '-')}`） · 初始 PID `{proc.get('pid')}` |"
        )
    lines.append("")

    # Section 2: 3-round comparison
    lines.append("## 2. 三轮压力测试核心结果对比")
    lines.append("")
    lines.append("| 轮次 | 并发用户 (VUs) | 压测时长 | 总请求数 | 吞吐 (QPS) | 平均响应 | P50 | P95 | P99 | 最大响应 | 成功率 | 宿主机CPU(均/峰) | Web进程CPU(均/峰) | 内存峰值 | Load 1m峰 | 峰值并发在途 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in rounds:
        lat = r["latency"]
        srv = r["server"]
        h_cpu_str = f"{_fmt(srv.get('host_cpu_avg'), '%')} / {_fmt(srv.get('host_cpu_peak'), '%')}"
        p_cpu_str = f"{_fmt(srv.get('proc_cpu_single_avg'), '%')} / {_fmt(srv.get('proc_cpu_single_peak'), '%')}"
        mem_str = (
            f"{_fmt(srv.get('mem_used_mb_peak'), 'MB', 0)} ({_fmt(srv.get('mem_used_pct_peak'), '%')})"
            if srv.get("mem_used_pct_peak") is not None
            else f"RSS {_fmt(srv.get('rss_mb_peak'), 'MB', 0)}"
        )
        lines.append(
            f"| 第{r['round_index']}轮 · {r['round_name']} | **{r['vus']}** | {r['duration_sec']}s | {r['total_requests']:,} "
            f"| {r['qps']:.1f} | **{lat['avg_ms']:.1f}ms** | {lat['p50_ms']:.1f}ms | {lat['p95_ms']:.1f}ms "
            f"| {lat['p99_ms']:.1f}ms | {lat['max_ms']:.1f}ms | {r['success_rate_pct']:.2f}% "
            f"| {h_cpu_str} | {p_cpu_str} | {mem_str} | {_fmt(srv.get('load_1m_peak'), '', 2)} | {_fmt(srv.get('peak_in_flight'), '', 0)} |"
        )
    lines.append("")
    lines.append("### 各轮自适应压力时间调控说明")
    for r in rounds:
        flag = "🛑 触发熔断" if r["circuit_broken"] else "✅ 正常调控"
        lines.append(f"- **第 {r['round_index']} 轮（{r['vus']} 并发，实测 {r['duration_sec']}s）**：{flag} — {r['stop_reason']}")
    lines.append("")

    # Section 3: Per-endpoint business response time
    lines.append("## 3. 核心业务接口平均响应时间明细")
    lines.append("")
    header = "| 业务模块 | 接口路径 | 单用户基线 | " + " | ".join(
        f"第{r['round_index']}轮({r['vus']}人) 均值/P95" for r in rounds
    ) + " | 累计请求 / 错误 |"
    sep = "|---|---|---:|" + "|".join("---:" for _ in rounds) + "|---:|"
    lines.append(header)
    lines.append(sep)

    # Sort endpoints by final-round average latency descending so bottlenecks stand out
    ep_keys = list(report["active_endpoints"])
    last_round = rounds[-1] if rounds else None
    if last_round:
        ep_keys.sort(key=lambda k: last_round["endpoints"].get(k, {}).get("avg_ms", 0.0), reverse=True)

    for ep_name in ep_keys:
        ep_meta = next((e for e in BUSINESS_WORKLOAD if e.name == ep_name), None)
        label = ep_meta.label if ep_meta else ep_name
        path = ep_meta.path if ep_meta else "-"
        base_ms = baseline_eps.get(ep_name, {}).get("latency_ms")
        round_cells = []
        tot_c = 0
        tot_e = 0
        for r in rounds:
            st = r["endpoints"].get(ep_name, {})
            tot_c += st.get("count", 0)
            tot_e += st.get("errors", 0)
            if st.get("count", 0) > 0:
                round_cells.append(f"{st['avg_ms']:.1f}ms / {st['p95_ms']:.1f}ms")
            else:
                round_cells.append("-")
        lines.append(
            f"| {label} | `{path}` | {_fmt(base_ms, 'ms')} | "
            + " | ".join(round_cells)
            + f" | {tot_c:,} / {tot_e} |"
        )
    lines.append("")

    # Section 4: Server Resource Usage & Post-Test Recovery
    lines.append("## 4. 服务器资源占用走势与压测后恢复校验")
    lines.append("")
    lines.append("| 阶段 | 宿主机CPU | Web进程CPU(单核) | 系统负载(1m) | 内存使用率(可用) | Web进程RSS | OS线程/Python线程 | 打开FD数 | SQLite WAL |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")

    def _snap_row(stage: str, snap: dict[str, Any]) -> str:
        c = snap.get("cpu", {})
        p = snap.get("process", {})
        m = snap.get("memory", {})
        d = snap.get("database", {})
        mem_cell = (
            f"{_fmt(m.get('used_pct'), '%')} ({_fmt(m.get('available_mb'), 'MB', 0)})"
            if m.get("used_pct") is not None else "-"
        )
        return (
            f"| {stage} | {_fmt(c.get('host_used_pct'), '%')} | {_fmt(p.get('cpu_pct_single_core'), '%')} "
            f"| {_fmt(c.get('load_1m'), '', 2)} | {mem_cell} | {_fmt(p.get('rss_mb'), 'MB')} "
            f"| {_fmt(p.get('os_threads'), '', 0)} / {_fmt(p.get('python_threads'), '', 0)} "
            f"| {_fmt(p.get('open_fds'), '', 0)} | {_fmt(d.get('wal_size_mb'), 'MB', 3)} |"
        )

    if base_srv:
        lines.append(_snap_row("压测前基线", base_srv))
    for r in rounds:
        s = r["server"]
        mem_cell = (
            f"峰 {_fmt(s.get('mem_used_pct_peak'), '%')} (最低余 {_fmt(s.get('mem_avail_mb_min'), 'MB', 0)})"
            if s.get("mem_used_pct_peak") is not None else "-"
        )
        lines.append(
            f"| 第{r['round_index']}轮峰值 ({r['vus']}并发) | 峰 {_fmt(s.get('host_cpu_peak'), '%')} "
            f"| 峰 {_fmt(s.get('proc_cpu_single_peak'), '%')} | 峰 {_fmt(s.get('load_1m_peak'), '', 2)} "
            f"| {mem_cell} | 峰 {_fmt(s.get('rss_mb_peak'), 'MB')} "
            f"| {_fmt(s.get('os_threads_peak'), '', 0)} / {_fmt(s.get('python_threads_peak'), '', 0)} "
            f"| {_fmt(s.get('open_fds_peak'), '', 0)} | {_fmt(s.get('wal_size_mb_peak'), 'MB', 3)} |"
        )
    if rec_srv:
        lines.append(_snap_row("压测后静置恢复", rec_srv))
    lines.append("")

    # Memory/FD leak check
    if base_srv and rec_srv:
        rss_before = base_srv.get("process", {}).get("rss_mb")
        rss_after = rec_srv.get("process", {}).get("rss_mb")
        fd_before = base_srv.get("process", {}).get("open_fds")
        fd_after = rec_srv.get("process", {}).get("open_fds")
        rss_delta = round(rss_after - rss_before, 2) if (rss_before is not None and rss_after is not None) else None
        fd_delta = (fd_after - fd_before) if (fd_before is not None and fd_after is not None) else None
        lines.append(
            f"- **恢复校验**：压测结束后静置观测，Web 进程 RSS 变化 `{_fmt(rss_delta, ' MB', 2)}`、"
            f"打开文件句柄（FD）变化 `{_fmt(fd_delta, '', 0)}`、"
            f"当前在途请求数 `{rec_srv.get('http', {}).get('in_flight', 0)}`。"
        )
        lines.append("")

    # Section 5: Crash & Exception Audit
    lines.append("## 5. 崩溃、进程重启与异常错误审计")
    lines.append("")
    pids = sorted({
        pid
        for r in rounds
        for pid in r["server"].get("observed_pids", [])
    })
    if base_srv.get("process", {}).get("pid"):
        pids = sorted(set(pids) | {int(base_srv["process"]["pid"])})
    if rec_srv.get("process", {}).get("pid"):
        pids = sorted(set(pids) | {int(rec_srv["process"]["pid"])})

    lines.append(f"- **进程连续性校验**：全程观测到的 uvicorn PID = `{pids or ['未获取']}` -> **{'异常：发生进程变更/重启！' if any_pid_change else '正常：单进程全程稳定运行，零崩溃重启'}**")
    lines.append(f"- **客户端异常汇总**：5xx 响应 `{total_5xx}` 次 · 4xx 响应 `{total_4xx}` 次 · 超时/网络断连 `{total_net}` 次")
    lines.append(f"- **服务端异常汇总**：窗口期内未捕获异常 `{total_unhandled}` 次 · 服务端 5xx 计数 `{sum(r['server'].get('server_window_5xx', 0) for r in rounds)}` 次")
    if all_server_errors:
        lines.append("")
        lines.append("### 服务端捕获到的异常/5xx明细")
        lines.append("")
        lines.append("| 时间 (UTC) | 方法与路径 | 状态码 | 耗时 | 异常类型 | 脱敏错误信息 |")
        lines.append("|---|---|---:|---:|---|---|")
        for err in all_server_errors[-20:]:
            lines.append(
                f"| `{err.get('timestamp', '')}` | `{err.get('method', '')} {err.get('path', '')}` "
                f"| {err.get('status_code', '')} | {err.get('latency_ms', 0)}ms "
                f"| `{err.get('error_type', '')}` | {err.get('error_message', '')} |"
            )
    else:
        lines.append("- **服务端异常记录**：`无任何 5xx 或未捕获异常记录`")
    lines.append("")

    # Section 6: Capacity & Optimization Recommendations
    lines.append("## 6. 承载能力评估与优化建议")
    lines.append("")
    healthy_rounds = [
        r for r in rounds
        if not r["circuit_broken"] and r["err_5xx"] == 0 and r["err_network"] == 0 and r["latency"]["p95_ms"] < 1500
    ]
    safe_vus = max((r["vus"] for r in healthy_rounds), default=0)
    safe_qps = max((r["qps"] for r in healthy_rounds), default=0.0)
    if safe_vus > 0:
        est_low = max(safe_vus, int(round(safe_qps * 5)))
        est_high = max(safe_vus * 2, int(round(safe_qps * 10)))
        lines.append(
            f"1. **当前实测安全承载水位**：在 P95 < 1.5s 且 0 错误标准下，当前线上环境稳定支持 **{safe_vus} 名并发活跃用户**持续高频操作"
            f"（实测稳态吞吐 **{safe_qps:.1f} QPS**；按日常办公操作间隔 5~10 秒折算，约对应 **{est_low}~{est_high} 人**同时在线团队使用）。"
        )
    else:
        lines.append("1. **当前实测安全承载水位**：第 1 轮起已接近 P95 或资源阈值，建议优先排查慢接口与 CPU 占用。")

    # Identify top 3 slowest endpoints from last round
    if last_round and ep_keys:
        slow_items = [
            (k, last_round["endpoints"][k])
            for k in ep_keys
            if last_round["endpoints"].get(k, {}).get("count", 0) > 0
        ][:3]
        if slow_items:
            slow_desc = "、".join(
                f"`{item[1]['path']}`（均值 {item[1]['avg_ms']:.0f}ms / P95 {item[1]['p95_ms']:.0f}ms）"
                for item in slow_items
            )
            lines.append(f"2. **高并发重点慢接口**：{slow_desc}。建议优先对大列表接口增加分页/精简返回字段（避免一次返回全量长文本逐字稿）或对高频统计接口增加 3~5 秒短缓存。")

    peak_proc_tot = [r["server"].get("proc_cpu_total_peak") for r in rounds if r["server"].get("proc_cpu_total_peak") is not None]
    peak_proc_single = [r["server"].get("proc_cpu_single_peak") for r in rounds if r["server"].get("proc_cpu_single_peak") is not None]
    peak_host_vals = [r["server"].get("host_cpu_peak") for r in rounds if r["server"].get("host_cpu_peak") is not None]
    max_proc_tot = max(peak_proc_tot) if peak_proc_tot else None
    max_proc_single = max(peak_proc_single) if peak_proc_single else None
    max_host = max(peak_host_vals) if peak_host_vals else None

    if max_proc_single is not None and max_proc_single >= 85.0 and (max_host is None or max_host < 65.0):
        lines.append(
            f"3. **单进程并行提示**：Web 进程多核累计 CPU 峰值达 **{max_proc_single:.1f}%**（折合整机 **{_fmt(max_proc_tot, '%')}**，宿主机整机峰值 **{_fmt(max_host, '%')}**），"
            "说明请求集中在单 `uvicorn` 进程内处理。后续若并发规模持续增长，可考虑给列表接口加分页/字段裁剪，或评估增加 uvicorn worker 配合 SQLite WAL 读扩展。"
        )
    else:
        lines.append(
            f"3. **资源余量情况**：全程宿主机整机 CPU 峰值 **{_fmt(max_host, '%')}**、Web 进程折合整机 CPU 峰值 **{_fmt(max_proc_tot, '%')}**（累计 **{_fmt(max_proc_single, '%')}**），"
            "系统整体资源健康，建议保持每晚定时回归压测持续追踪数据量增长后的响应趋势。"
        )
    lines.append("")
    return "\n".join(lines)


async def run_stress_suite(args: argparse.Namespace) -> dict[str, Any]:
    base_url = args.base_url.rstrip("/")
    username = args.username or os.environ.get("STRESS_USERNAME", "").strip()
    password = args.password or os.environ.get("STRESS_PASSWORD", "")
    if args.password_file:
        password = Path(args.password_file).read_text(encoding="utf-8").strip()

    if not username or not password:
        raise SystemExit("缺少压测账号凭据：请通过 --username / --password-file 或环境变量 STRESS_USERNAME / STRESS_PASSWORD 提供。")

    suite_started = _now_shanghai_str()
    client = _build_client(base_url, max_conn=16)

    # 1. Health check
    h_resp = await client.get("/api/health")
    if h_resp.status_code != 200:
        await client.aclose()
        raise SystemExit(f"健康检查失败: GET /api/health -> HTTP {h_resp.status_code}")

    # 2. Authenticate
    login_resp = await client.post("/api/auth/login", json={"username": username, "password": password})
    if login_resp.status_code != 200:
        await client.aclose()
        raise SystemExit(f"登录失败: HTTP {login_resp.status_code} ({login_resp.text[:160]})")
    user_info = login_resp.json()
    cookies = client.cookies

    # 3. Baseline server metrics (admin-only)
    has_metrics_api = False
    baseline_server = None
    baseline_pid = None
    m_resp = await client.get("/api/system/metrics?reset_window=true")
    if m_resp.status_code == 200:
        has_metrics_api = True
        # Take a second sample after 0.6s so host CPU interval delta is fresh
        await asyncio.sleep(0.6)
        m2 = await client.get("/api/system/metrics")
        baseline_server = m2.json() if m2.status_code == 200 else m_resp.json()
        baseline_pid = baseline_server.get("process", {}).get("pid")
    else:
        print(f"[WARN] GET /api/system/metrics 返回 HTTP {m_resp.status_code}（非管理员账号或未部署），将仅采集客户端响应指标", flush=True)

    # 4. Single-user endpoint baseline check
    active_workload: list[EndpointSpec] = []
    baseline_endpoints: dict[str, dict[str, Any]] = {}
    skipped_endpoints: list[dict[str, Any]] = []
    for ep in BUSINESS_WORKLOAD:
        t0 = time.monotonic()
        try:
            r = await client.get(ep.path)
            _ = r.content
            ms = round((time.monotonic() - t0) * 1000.0, 2)
            if r.status_code == 200:
                active_workload.append(ep)
                baseline_endpoints[ep.name] = {"status": 200, "latency_ms": ms, "bytes": len(r.content)}
            else:
                skipped_endpoints.append({"name": ep.name, "path": ep.path, "status": r.status_code})
        except Exception as exc:
            skipped_endpoints.append({"name": ep.name, "path": ep.path, "error": str(exc)})

    if not active_workload:
        await client.aclose()
        raise SystemExit("预检阶段无可用业务接口（全部返回非200），已终止压测。")

    print(
        f"[Pre-flight] 登录成功 ({user_info.get('role')}/{user_info.get('name')}) | "
        f"可用接口 {len(active_workload)}/{len(BUSINESS_WORKLOAD)} | "
        f"服务端监控={'已启用' if has_metrics_api else '未启用'} | PID={baseline_pid}",
        flush=True,
    )

    # 5. Execute 3 adaptive rounds
    dry = args.mode == "dry-run"
    round_configs = [
        ("日常并发基线", args.initial_vus if not dry else 3, (0.18, 0.42) if not dry else (0.05, 0.12),
         30.0 if not dry else 3.0, 45.0 if not dry else 4.0, 60.0 if not dry else 5.0),
        ("业务高峰并发", None, (0.10, 0.28) if not dry else (0.04, 0.10),
         35.0 if not dry else 3.0, 60.0 if not dry else 4.0, 75.0 if not dry else 5.0),
        ("峰值极限探测", None, (0.04, 0.16) if not dry else (0.03, 0.08),
         35.0 if not dry else 3.0, 60.0 if not dry else 4.0, 90.0 if not dry else 5.0),
    ][: args.rounds]

    rounds_out: list[dict[str, Any]] = []
    for idx, (rname, fixed_vus, think_rng, min_d, base_d, max_d) in enumerate(round_configs, start=1):
        vus = fixed_vus if fixed_vus is not None else _choose_next_vus(rounds_out[-1], idx, dry)
        res = await run_single_round(
            round_index=idx,
            round_name=rname,
            vus=vus,
            think_range=think_rng,
            min_duration=min_d,
            base_duration=base_d,
            max_duration=max_d,
            poll_interval=args.poll_interval if not dry else 1.0,
            base_url=base_url,
            cookies=cookies,
            workload=active_workload,
            baseline_pid=baseline_pid,
            has_metrics_api=has_metrics_api,
        )
        rounds_out.append(res)

        if idx < len(round_configs):
            cooldown = 15.0 if (idx == 1 and not dry) else (20.0 if not dry else 1.0)
            print(f"[Cooldown] 轮次间冷却等待 {cooldown:.0f}s ...", flush=True)
            await asyncio.sleep(cooldown)

    # 6. Post-test recovery observation
    recovery_wait = 15.0 if not dry else 1.0
    print(f"[Recovery] 压测结束，静置 {recovery_wait:.0f}s 观察服务器资源恢复情况 ...", flush=True)
    await asyncio.sleep(recovery_wait)
    recovery_server = None
    if has_metrics_api:
        try:
            r_rec = await client.get("/api/system/metrics")
            if r_rec.status_code == 200:
                recovery_server = r_rec.json()
        except Exception:
            pass

    # Clean logout so no lingering session row
    try:
        await client.post("/api/auth/logout")
    except Exception:
        pass
    await client.aclose()

    suite_ended = _now_shanghai_str()
    report = {
        "meta": {
            "label": args.label,
            "base_url": base_url,
            "mode": args.mode,
            "account_role": user_info.get("role", "unknown"),
            "account_name": user_info.get("name", "unknown"),
            "started_at": suite_started,
            "ended_at": suite_ended,
        },
        "baseline_server": baseline_server,
        "recovery_server": recovery_server,
        "baseline_endpoints": baseline_endpoints,
        "skipped_endpoints": skipped_endpoints,
        "active_endpoints": [ep.name for ep in active_workload],
        "rounds": rounds_out,
    }

    if args.out_json:
        p_json = Path(args.out_json)
        p_json.parent.mkdir(parents=True, exist_ok=True)
        p_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Output] JSON saved -> {p_json}", flush=True)

    md_text = render_markdown_report(report)
    if args.out_md:
        p_md = Path(args.out_md)
        p_md.parent.mkdir(parents=True, exist_ok=True)
        p_md.write_text(md_text, encoding="utf-8")
        print(f"[Output] Markdown report saved -> {p_md}", flush=True)

    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="获客空间 3 轮自适应性能压力测试执行器")
    parser.add_argument("--base-url", default=os.environ.get("STRESS_BASE_URL", "https://82.157.63.101:18444"))
    parser.add_argument("--username", default="")
    parser.add_argument("--password", default="")
    parser.add_argument("--password-file", default="")
    parser.add_argument("--rounds", type=int, default=3, choices=[1, 2, 3])
    parser.add_argument("--initial-vus", type=int, default=10)
    parser.add_argument("--poll-interval", type=float, default=3.0)
    parser.add_argument("--mode", choices=["full", "dry-run"], default="full")
    parser.add_argument("--label", default="生产环境夜间压测")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--out-md", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    asyncio.run(run_stress_suite(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
