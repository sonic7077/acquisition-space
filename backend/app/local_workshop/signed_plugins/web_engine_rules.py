"""Signed COS plugin rules packaged inside `pack-web-render` (`rules/web_engine_rules.py`).

Externalizes rapidly-evolving visual & layout rules (Markmap whiteboard/badge config,
Digital Human / Presenter classic & enhanced overlay HTML generation, social-card presets)
out of `executor/skill_runtime.py` so rule updates ship via COS noarch packs with 0 Agent releases.
"""
from __future__ import annotations

from html import escape
import json
import re
from typing import Any


DEFAULT_PRESENTER_THEMES: dict[str, dict[str, str]] = {
    "forest": {"accent": "#226448", "bg": "#F6F8F7", "text": "#16241D", "card_bg": "rgba(255,255,255,0.94)"},
    "navy": {"accent": "#1E3A8A", "bg": "#F4F7FB", "text": "#0F172A", "card_bg": "rgba(255,255,255,0.94)"},
    "amber": {"accent": "#B45309", "bg": "#FDF9F3", "text": "#1F160C", "card_bg": "rgba(255,255,255,0.94)"},
    "crimson": {"accent": "#991B1B", "bg": "#FDF6F6", "text": "#231212", "card_bg": "rgba(255,255,255,0.94)"},
}


def extract_keypoint_callouts(
    body: str,
    duration_sec: float,
    *,
    max_items: int = 5,
    explicit_callouts: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Extract synchronized keypoint callout cards from narration text (for enhanced lanshu-presenter mode)."""
    dur = max(2.0, float(duration_sec or 15.0))
    if isinstance(explicit_callouts, list) and explicit_callouts:
        cleaned: list[dict[str, Any]] = []
        for idx, item in enumerate(explicit_callouts[:max_items]):
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or item.get("text") or "").strip()[:28]
            if not label:
                continue
            t0 = max(0.3, float(item.get("start_sec") if item.get("start_sec") is not None else item.get("t", idx * 3.0)))
            t1 = min(dur - 0.2, float(item.get("end_sec") if item.get("end_sec") is not None else (t0 + 2.8)))
            if t1 <= t0:
                t1 = min(dur, t0 + 2.4)
            cleaned.append(
                {
                    "id": f"kp_{idx + 1}",
                    "tag": str(item.get("tag") or "核心要点").strip()[:10],
                    "label": label,
                    "start_sec": round(t0, 2),
                    "end_sec": round(t1, 2),
                }
            )
        if cleaned:
            return cleaned

    raw_sentences = [
        s.strip()
        for s in re.split(r"[。！？!?\n;；]+", str(body or ""))
        if s.strip() and len(s.strip()) >= 4
    ]
    if not raw_sentences:
        return []

    total_chars = sum(len(s) for s in raw_sentences) or 1
    scored: list[tuple[int, int, float, float, str, str]] = []
    cursor = 0.0
    for idx, sent in enumerate(raw_sentences):
        seg_dur = dur * (len(sent) / total_chars)
        s_start = cursor
        s_end = min(dur, cursor + seg_dur)
        cursor = s_end
        score = 0
        tag = "关键结论"
        if re.search(r"\d+(?:\.\d+)?\s*(?:%|％|万|元|年|倍|个|项|步|天|小时)", sent):
            score += 4
            tag = "核心数据"
        elif any(k in sent for k in ("第一", "第二", "第三", "核心", "关键", "避坑", "注意", "总结", "建议", "结论")):
            score += 3
            tag = "重点提示"
        elif idx == 0:
            score += 2
            tag = "开篇核心"
        elif idx == len(raw_sentences) - 1:
            score += 2
            tag = "总结要点"
        else:
            score += 1
        # Keep concise phrase (<= 18 chars)
        compact = re.sub(r"^[，,、：:\s]+", "", sent)
        parts = [p.strip() for p in re.split(r"[，,、：:]", compact) if len(p.strip()) >= 3]
        phrase = parts[0] if parts else compact
        if len(phrase) > 18:
            phrase = phrase[:17] + "…"
        scored.append((score, idx, s_start, s_end, tag, phrase))

    # Pick top-scoring sentences spaced nicely across timeline
    picked = sorted(scored, key=lambda x: (-x[0], x[1]))[: max(1, min(max_items, len(scored)))]
    picked.sort(key=lambda x: x[1])
    out: list[dict[str, Any]] = []
    last_end = 0.0
    for k_idx, (_, _, s_start, s_end, tag, phrase) in enumerate(picked):
        t0 = max(round(s_start + 0.15, 2), round(last_end + 0.35, 2))
        if t0 >= dur - 0.8:
            continue
        t1 = round(min(dur - 0.2, max(t0 + 2.2, min(s_end, t0 + 3.4))), 2)
        last_end = t1
        out.append(
            {
                "id": f"kp_{k_idx + 1}",
                "tag": tag,
                "label": phrase,
                "start_sec": t0,
                "end_sec": t1,
            }
        )
    return out


def build_presenter_overlay_html(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Generate transparent HTML overlay payload for Digital Human / Presenter packaging (classic or enhanced)."""
    mode = str(args.get("packaging_mode") or "classic").strip().lower()
    if mode not in ("classic", "enhanced"):
        mode = "classic"
    title = str(args.get("title") or "").strip()[:36]
    accent = str(args.get("accent_color") or "#226448").strip()
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent):
        accent = "#226448"
    aspect = str(args.get("aspect_ratio") or "9:16").strip()
    width, height = (1280, 720) if aspect == "16:9" else (720, 1280)
    callouts = args.get("callouts") if isinstance(args.get("callouts"), list) else []
    safe_title = escape(title)
    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<style>
  html,body{{margin:0;padding:0;width:{width}px;height:{height}px;background:transparent;font-family:'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;overflow:hidden;}}
  .hdr{{position:absolute;top:44px;left:36px;right:36px;display:flex;align-items:center;gap:14px;background:rgba(255,255,255,0.92);border-radius:14px;padding:14px 20px;box-shadow:0 8px 24px rgba(15,23,42,0.16);}}
  .bar{{width:8px;height:40px;border-radius:4px;background:{accent};flex:0 0 auto;}}
  .ttl{{font-size:30px;font-weight:800;color:#0f172a;line-height:1.25;}}
  .callout{{position:absolute;top:152px;right:36px;max-width:440px;background:rgba(15,23,42,0.88);color:#fff;border-left:6px solid {accent};border-radius:12px;padding:12px 18px;box-shadow:0 10px 28px rgba(0,0,0,0.28);display:none;}}
  .callout .tag{{font-size:16px;font-weight:700;color:#a7f3d0;letter-spacing:0.5px;margin-bottom:4px;}}
  .callout .txt{{font-size:24px;font-weight:800;line-height:1.3;}}
</style></head>
<body>
  <div class="hdr"><div class="bar"></div><div class="ttl">{safe_title}</div></div>
  <div class="callout" id="kp"><div class="tag" id="kp-tag"></div><div class="txt" id="kp-txt"></div></div>
  <script>
    const CALLOUTS = {json.dumps(callouts, ensure_ascii=False)};
    window.__setOverlayTime = function(t) {{
      const el = document.getElementById('kp');
      if ({json.dumps(mode != 'enhanced')}) {{ el.style.display = 'none'; return; }}
      const hit = CALLOUTS.find(c => t >= c.start_sec && t <= c.end_sec);
      if (!hit) {{ el.style.display = 'none'; return; }}
      document.getElementById('kp-tag').textContent = hit.tag || '核心要点';
      document.getElementById('kp-txt').textContent = hit.label || '';
      el.style.display = 'block';
    }};
  </script>
</body></html>"""
    return {
        "mode": mode,
        "width": width,
        "height": height,
        "accent_color": accent,
        "callouts": callouts,
        "html": html,
    }


def solve_markmap(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Signed COS rule entrypoint exposing Markmap whiteboard & badge defaults for hot-update parity."""
    style = str(args.get("markmap_style") or "clean").strip().lower()
    if style not in ("clean", "chalkboard"):
        style = "clean"
    return {
        "markmap_style": style,
        "badge_lines": 3,
        "whiteboard_default": style == "clean",
        "supports_browser_markdown_render": True,
        "pack_version": str(ctx.get("pack_version") or ""),
    }
