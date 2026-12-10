import { useEffect, useState, type FormEvent } from "react";
import { Globe, Search, Check } from "lucide-react";
import { api, post, type Row } from "../api";
import { Field, getError, safeHttpUrl } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import type { Ctx } from "../context";

export default function WebImageMatchPanel({
  draft,
  run,
  onAttached,
}: {
  draft: Row;
  run: Ctx["run"];
  onAttached: () => void;
}) {
  const [queries, setQueries] = useState<Row[]>([]);
  const [candidates, setCandidates] = useState<Row[]>([]);
  const [selectedUrls, setSelectedUrls] = useState<string[]>([]);
  const [customQuery, setCustomQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [searchPct, setSearchPct] = useState(0);
  const [attaching, setAttaching] = useState(false);
  const [attachPct, setAttachPct] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const isMoments = draft.skill === "moments-writer";
  const kindLabel = isMoments ? "朋友圈" : "图文贴";

  useEffect(() => {
    let active = true;
    api<Row>(`/assets/web-images/${draft.id}/suggestions`)
      .then((res) => {
        if (!active) return;
        setQueries(res.queries || []);
        setCandidates(res.candidates || []);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [draft.id]);

  async function runSearch(queryText = "") {
    if (searching || attaching) return;
    setSearching(true);
    setSearchPct(18);
    setError("");
    setNotice("");
    const timer = window.setInterval(() => {
      setSearchPct((p) => (p < 85 ? p + 12 : p));
    }, 350);
    try {
      const res = await post(`/assets/web-images/${draft.id}/match`, {
        query: queryText.trim(),
        auto: !queryText.trim(),
        max_slots: 4,
      });
      setSearchPct(100);
      setQueries(res.queries || []);
      setCandidates(res.candidates || []);
      setSelectedUrls([]);
      if (!(res.candidates || []).length) {
        setNotice("暂未检索到合适配图，可尝试修改关键词重新搜索。");
      }
    } catch (err) {
      setError(getError(err));
    } finally {
      window.clearInterval(timer);
      setSearching(false);
    }
  }

  function togglePick(url: string) {
    setSelectedUrls((prev) =>
      prev.includes(url) ? prev.filter((u) => u !== url) : prev.length < 9 ? [...prev, url] : prev,
    );
  }

  async function attachSelected() {
    if (!selectedUrls.length || attaching) return;
    const chosen = candidates.filter((c) => selectedUrls.includes(c.image_url));
    if (!chosen.length) return;
    setAttaching(true);
    setAttachPct(25);
    setError("");
    const timer = window.setInterval(() => {
      setAttachPct((p) => (p < 88 ? p + 15 : p));
    }, 350);
    try {
      await run(async () => {
        try {
          return await post(`/assets/web-images/${draft.id}/attach`, {
            version: draft.version,
            items: chosen.map((c) => ({
              image_url: c.image_url,
              title: c.title || c.matched_query || "联网配图",
              source_name: c.source_name || "联网搜图",
              source_url: c.source_url || "",
              license: c.license || "",
              creator: c.creator || "",
              section: c.section || "",
            })),
          });
        } catch (err) {
          setError(getError(err));
          throw err;
        }
      }, `已下载并关联 ${chosen.length} 张联网配图`);
      setAttachPct(100);
      setSelectedUrls([]);
      setNotice(`已关联 ${chosen.length} 张配图到当前${kindLabel}，可在下方调整顺序。`);
      onAttached();
    } finally {
      window.clearInterval(timer);
      setAttaching(false);
    }
  }

  function handleCustomSubmit(e: FormEvent) {
    e.preventDefault();
    if (!customQuery.trim()) return;
    void runSearch(customQuery);
  }

  return (
    <section className="ai-media-box" aria-label="根据文案联网搜索配图">
      <div className="ai-media-head">
        <strong><Globe size={15} /> 根据文案联网智能搜图搭配</strong>
        <span className="badge good">多图源自动匹配</span>
      </div>
      <p className="muted" style={{ margin: "4px 0 8px", fontSize: 12, lineHeight: 1.6 }}>
        根据{kindLabel}标题与段落自动提取配图词，联网检索高相关性配图并过滤水印站点；支持多选{isMoments ? "（朋友圈推荐 1–9 张）" : ""}后一键下载关联到稿件。
      </p>
      {!!queries.length && (
        <div className="web-query-chips">
          <small className="muted">文案提炼搜图词：</small>
          {queries.map((q, idx) => (
            <button
              key={`${q.query}-${idx}`}
              type="button"
              className="web-chip-btn"
              disabled={searching || attaching}
              onClick={() => {
                setCustomQuery(q.query);
                void runSearch(q.query);
              }}
            >
              {q.section ? `${q.section}：` : ""}{q.query}
            </button>
          ))}
        </div>
      )}
      <form className="web-search-bar" onSubmit={handleCustomSubmit}>
        <Field label="自定义搜图词（可选）">
          <input
            value={customQuery}
            maxLength={120}
            disabled={searching || attaching}
            placeholder="留空点右侧自动按文案搜图，或输入如：家庭保障 办公室沟通"
            onChange={(e) => setCustomQuery(e.target.value)}
          />
        </Field>
        <div className="button-row" style={{ flexWrap: "wrap" }}>
          <button
            type="button"
            className="primary"
            disabled={searching || attaching}
            onClick={() => void runSearch("")}
          >
            <Globe size={14} />
            {searching ? `搜图中（${searchPct}%）…` : "按文案自动搜图"}
          </button>
          <button type="submit" disabled={searching || attaching || !customQuery.trim()}>
            <Search size={14} />
            搜自定义词
          </button>
        </div>
      </form>
      {searching && (
        <div className="job-progress-box" role="status">
          <div className="job-progress-head">
            <span>正在结合文案主题联网检索候选配图…</span>
            <strong>{searchPct}%</strong>
          </div>
          <progress max={100} value={searchPct} aria-label="联网搜图进度" />
          <CartoonLoading compact text="正在排查并过滤清晰可用配图，请稍等…" />
        </div>
      )}
      {attaching && (
        <div className="job-progress-box" role="status">
          <div className="job-progress-head">
            <span>正在校验分辨率并下载关联所选配图…</span>
            <strong>{attachPct}%</strong>
          </div>
          <progress max={100} value={attachPct} aria-label="配图下载关联进度" />
        </div>
      )}
      {error && <p className="error-text" role="alert">{error}</p>}
      {notice && <p className="muted" role="status">{notice}</p>}
      {!!candidates.length && !searching && (
        <div className="web-candidates-wrap">
          <div className="button-row" style={{ justifyContent: "space-between", marginBottom: 8, flexWrap: "wrap" }}>
            <small className="muted">找到 {candidates.length} 张候选图（已选 {selectedUrls.length}/9 张）</small>
            <button
              type="button"
              className="primary"
              disabled={!selectedUrls.length || attaching}
              onClick={attachSelected}
            >
              <Check size={14} />
              关联所选配图（{selectedUrls.length}）
            </button>
          </div>
          <div className="ai-thumb-grid">
            {candidates.map((item) => {
              const picked = selectedUrls.includes(item.image_url);
              return (
                <button
                  key={item.id || item.image_url}
                  type="button"
                  className={"ai-thumb-card web-pick-card" + (picked ? " is-picked" : "")}
                  aria-pressed={picked}
                  disabled={attaching}
                  onClick={() => togglePick(item.image_url)}
                >
                  <div className="web-pick-img-wrap">
                    <img
                      src={item.preview_url || item.image_url}
                      alt={item.title || "候选配图"}
                      loading="lazy"
                      referrerPolicy="no-referrer"
                    />
                    {picked && <span className="web-pick-badge">已选</span>}
                  </div>
                  <div className="web-pick-meta">
                    <strong>{item.section || item.matched_query || "匹配配图"}</strong>
                    <small title={item.title}>{item.title}</small>
                    <small className="muted">
                      {item.source_name}{item.width && item.height ? ` · ${item.width}×${item.height}` : ""}
                      {safeHttpUrl(item.source_url) ? " · 含来源" : ""}
                    </small>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
