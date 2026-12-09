import { Pagination, usePagination, PaginatedList } from "../components/Pagination";
import { useEffect, useState, useRef } from "react";
import { ArrowRight, Upload, Download } from "lucide-react";
import { api, saveText, type Row } from "../api";
import { Empty, Card, Modal, Notice, getError } from "../components/ui";
import CartoonLoading from "../components/CartoonLoading";
import { type Ctx } from "../context";
export default function Reports(c: Ctx & { materialId?: string }) {
  const [report, setReport] = useState<Row | null>(null),
    [error, setError] = useState(""),
    [retryNonce, setRetryNonce] = useState(0),
    [platform, setPlatform] = useState("抖音"),
    [result, setResult] = useState<Row | null>(null),
    [previews, setPreviews] = useState<Row[]>([]);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    const query = c.materialId ? "?" + new URLSearchParams({ material_id: c.materialId }) : "";
    const fetchReport = async (attempt: number) => {
      try {
        const res = await api<Row>("/reports" + query, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setReport(res);
        setError("");
      } catch (err) {
        if (controller.signal.aborted) return;
        if (attempt < 2) {
          timer = window.setTimeout(() => void fetchReport(attempt + 1), attempt === 0 ? 600 : 1400);
          return;
        }
        setError(getError(err));
      }
    };
    void fetchReport(0);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [c.version, c.materialId, retryNonce]);
  const material = report?.material;
  const metrics: Row[] = report?.metrics || [];
  const dataPlatform = material?.platform || platform;
  async function upload(files: FileList | null) {
    if (!files) return;
    const pending: Row[] = [];
    for (const file of Array.from(files)) {
      const form = new FormData();
      if (c.materialId) form.append("material_id", c.materialId);
      form.append("platform", dataPlatform);
      form.append("file", file);
      form.append("preview", "true");
      const r = await c.run(
        () => api("/metrics/import", { method: "POST", body: form }),
        undefined,
      );
      if (r) pending.push({ file, platform: dataPlatform, report: r });
    }
    setPreviews(pending);
    if (ref.current) ref.current.value = "";
  }
  async function confirmImport() {
    const results: Row[] = [];
    for (const pending of previews) {
      const form = new FormData();
      if (c.materialId) form.append("material_id", c.materialId);
      form.append("platform", pending.platform);
      form.append("file", pending.file);
      const result = await c.run(
        () => api("/metrics/import", { method: "POST", body: form }),
        "报表已确认导入",
      );
      if (result) results.push(result);
    }
    if (results.length === previews.length) {
      setPreviews([]);
      setResult({
        rows: results.reduce((n, r) => n + r.rows, 0),
        added: results.reduce((n, r) => n + r.added, 0),
        errors: results.flatMap((r) => r.errors),
      });
    }
  }
  const metricPage = usePagination(metrics, c.materialId);
  if (error) return <Card><Empty title="无法读取数据复盘" body={error} />
    <div className="button-row">
      <button type="button" className="primary" onClick={() => { setError(""); setRetryNonce(n => n + 1); }}>重新加载</button>
      {c.can("materials") && <button onClick={() => c.go("materials")}>返回选题库</button>}
    </div>
  </Card>;
  if (!report) return <Card><CartoonLoading text="正在读取复盘数据，请稍等…" /></Card>;
  return (
    <>
      {material && <Card title={material.title} subtitle={material.platform || "素材复盘"}
        action={c.can("materials") && <button onClick={() => c.go("materials")}>返回选题库</button>}>
        <p>赞 {material.likes ?? "—"} · 评论 {material.comments_count ?? "—"} · 收藏 {material.collects ?? "—"} · 分享 {material.shares ?? "—"}</p>
        <details><summary>查看逐字稿</summary><p className="ip-profile-text">{material.transcript}</p></details>
      </Card>}
      {!material?.read_only && <Card
        title="上传平台数据"
        subtitle="按平台导入 CSV / Excel，重复快照会更新"
      >
        <div className="button-row">
          <select
            aria-label="数据平台"
            value={dataPlatform}
            disabled={!!material?.platform}
            onChange={(e) => setPlatform(e.target.value)}
          >
            {(material?.platform ? [dataPlatform] : ["抖音", "视频号", "小红书", "哔哩哔哩", "公众号"]).map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          <button className="primary" onClick={() => ref.current?.click()}>
            <Upload size={16} />
            选择报表
          </button>
          <button
            onClick={() => {
              const rawId = String(material?.platform_id || material?.id || "作品ID").replace(/[\r\n,]/g, " ");
              const safeId = /^[=+\-@\t\r]/.test(rawId) ? `'${rawId}` : rawId;
              saveText(
                "指标导入模板.csv",
                `date,work_id,views,leads,likes\n2026-11-16,"${safeId.replace(/"/g, '""')}",100,2,10\n`,
              );
            }}
          >
            下载列模板
          </button>
        </div>
        <input
          ref={ref}
          hidden
          multiple
          type="file"
          accept=".csv,.xlsx"
          onChange={(e) => upload(e.target.files)}
        />
        <p className="muted">
          必需列：date、work_id；可选：views、leads、likes。支持对应中文列名，指标为空则保留缺失。
        </p>
        {result && (
          <Notice>
            已处理{result.rows}行，新增{result.added}条；异常
            {result.errors.length}条。
            {result.errors
              .map((e: Row) => `第${e.line}行：${e.reason}`)
              .join("；")}
          </Notice>
        )}
      </Card>}
      {previews.length > 0 && (
        <Modal title="确认指标导入" onClose={() => setPreviews([])}>
          <p className="muted">
            检查平台和列解析，确认后写入数据库；异常行会跳过。
          </p>
          {previews.map((pending, i) => (
            <div key={i}>
              <h3>
                {pending.file.name} /{" "}
                {pending.platform}
              </h3>
              <Notice>
                有效{pending.report.valid_rows}行；异常
                {pending.report.errors.length}行。
                {pending.report.errors
                  .map((r: Row) => `第${r.line}行：${r.reason}`)
                  .join("；")}
              </Notice>
              <PaginatedList<Row> items={pending.report.items} label={`${pending.file.name} 指标预览`} compact>
                {(items, offset) => <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>日期</th>
                      <th>导入顺序</th>
                      <th>播放</th>
                      <th>线索</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((r: Row, n: number) => (
                        <tr key={offset + n}>
                          <td>{r.date}</td>
                          <td>{offset + n + 1}</td>
                          <td>{r.views ?? "缺失"}</td>
                          <td>{r.leads ?? "缺失"}</td>
                        </tr>
                      ))}
                  </tbody>
                </table>
                </div>}
              </PaginatedList>
            </div>
          ))}
          <div className="modal-actions">
            <button onClick={() => setPreviews([])}>取消</button>
            <button className="primary" onClick={confirmImport}>
              确认写入指标
            </button>
          </div>
        </Modal>
      )}
      {metrics.length ? (
        <>
          <div className="stats-grid">
            <div className="card stat">
              <div>
                <span>当前范围 · 平台作品</span>
                <strong>{report.works}</strong>
              </div>
            </div>
            <div className="card stat">
              <div>
                <span>末次累计播放（可用数据）</span>
                <strong>{report.views}</strong>
              </div>
            </div>
            <div className="card stat">
              <div>
                <span>平台记录线索（未核身份）</span>
                <strong>{report.leads}</strong>
              </div>
            </div>
            <div className="card stat">
              <div>
                <span>缺失播放指标的作品</span>
                <strong>{report.missing_views}</strong>
              </div>
            </div>
          </div>
          <Card
            title="经营复盘"
            subtitle={material ? "仅统计当前素材的关联快照与线索。" : "汇总当前账号有权查看的数据。"}
            action={
              <button
                onClick={() =>
                  saveText(
                    "经营复盘.md",
                    report.sections
                      .map((s: Row) => `## ${s.title}\n\n${s.body}`)
                      .join("\n\n"),
                  )
                }
              >
                <Download size={16} />
                导出复盘
              </button>
            }
          >
            {report.sections.map((s: Row) => (
              <div className="report-section" key={s.title}>
                <h3>{s.title}</h3>
                <p>{s.body}</p>
              </div>
            ))}
          </Card>
          <Card title="导入快照">
            <table>
              <thead>
                <tr>
                  <th>日期</th>
                  <th>平台</th>
                  <th>累计播放</th>
                  <th>线索数</th>
                </tr>
              </thead>
              <tbody>
                {metricPage.items.map((r) => (
                  <tr key={r.id}>
                    <td>{r.date}</td>
                    <td>
                      {r.platform || "平台未记录"}
                    </td>
                    <td>{r.views ?? "缺失"}</td>
                    <td>{r.leads ?? "缺失"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Pagination label="指标记录" state={metricPage} />
          </Card>
        </>
      ) : (
        <Card>
          <Empty
            title="还没有平台数据"
            body="导入平台报表后即可查看经营复盘。"
          />
        </Card>
      )}
      <Card title="写手复盘" subtitle="独立于播放指标，基于稿件版本与人工改动">
        <p className="muted">
          在写手管理中登记规律和证据，经人工采纳后进入写作上下文。当前尚未自动生成改稿率与学习周报。
        </p>
        {c.can("writers") && <button onClick={() => c.go("writers")}>
          查看学习规则 <ArrowRight size={15} />
        </button>}
      </Card>
    </>
  );
}
