import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useState } from "react";
import { RefreshCw, BarChart2, EyeOff, ExternalLink, FileText, Loader2 } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Card, Empty, Modal, Notice, safeHttpUrl } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import { type Ctx } from "../../context";
import OpsPostDetail from "./OpsPostDetail";

const cell = (v: any) => (v === null || v === undefined ? "—" : String(v));

function readPostIdFromHash(): string {
  const qs = location.hash.split("?")[1] || "";
  return new URLSearchParams(qs).get("post_id") || "";
}

export default function OpsPosts(c: Ctx) {
  const [posts, setPosts] = useState<Row[]>([]),
    [stats, setStats] = useState<Row[]>([]),
    [trend, setTrend] = useState<Row | null>(null),
    [selectedPostId, setSelectedPostId] = useState<string>(() => readPostIdFromHash()),
    [initialDetailSection, setInitialDetailSection] = useState<"daily" | "comments" | null>(null),
    [visibleTarget, setVisibleTarget] = useState<Row | null>(null),
    [selectedAcc, setSelectedAcc] = useState(""),
    [loading, setLoading] = useState(true),
    [refreshingStats, setRefreshingStats] = useState(false),
    [syncingPosts, setSyncingPosts] = useState(false),
    [updatingVisible, setUpdatingVisible] = useState(false);

  const load = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      await Promise.allSettled([
        api<Row[]>(`/ops/posts`).then(setPosts).catch(() => {}),
        api<Row[]>(`/ops/stats/accounts`).then(setStats).catch(() => {}),
        api<Row>(`/ops/posts/trend${selectedAcc ? `?account_id=${encodeURIComponent(selectedAcc)}` : ""}`)
          .then(setTrend)
          .catch(() => {}),
      ]);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [c.version]);

  useEffect(() => {
    api<Row>(`/ops/posts/trend${selectedAcc ? `?account_id=${encodeURIComponent(selectedAcc)}` : ""}`)
      .then(setTrend)
      .catch(() => {});
  }, [selectedAcc]);

  useEffect(() => {
    const syncFromHash = () => {
      setSelectedPostId(readPostIdFromHash());
    };
    window.addEventListener("hashchange", syncFromHash);
    return () => window.removeEventListener("hashchange", syncFromHash);
  }, []);

  const openPostDetail = (p: Row, section: "daily" | "comments" | null = null) => {
    const pid = String(p.id || "");
    if (!pid) return;
    setInitialDetailSection(section);
    setSelectedPostId(pid);
    const nextHash = `#ops-posts?post_id=${encodeURIComponent(pid)}`;
    if (location.hash !== nextHash) {
      location.hash = nextHash;
    }
  };

  const closePostDetail = () => {
    setInitialDetailSection(null);
    setSelectedPostId("");
    if (location.hash !== "#ops-posts") {
      location.hash = "#ops-posts";
    }
  };

  const statPage = usePagination(stats);
  const postPage = usePagination(posts);
  const selectedAccount = stats.find((a) => a.id === selectedAcc);
  const selectedAccountLabel = selectedAccount
    ? `${selectedAccount.platform_name || ""} · ${selectedAccount.nickname || "该账号"}`.replace(/^ · /, "")
    : "所选账号";
  const canSyncSelected = Boolean(selectedAccount && selectedAccount.can_operate_node !== false);
  const actionBusy = refreshingStats || syncingPosts;
  const syncBlockedTitle =
    selectedAccount && !canSyncSelected
      ? "仅账号所属本机执行端可触发实时同步"
      : actionBusy
        ? "正在同步中，请稍候完成"
        : undefined;

  const handleRefreshStats = async () => {
    if (!canSyncSelected || actionBusy) return;
    setRefreshingStats(true);
    try {
      await c.run(async () => {
        await post(`/ops/accounts/${selectedAcc}/stats/refresh`, {});
        await load(true);
      }, "已刷新账号统计");
    } finally {
      setRefreshingStats(false);
    }
  };

  const handleSyncPosts = async () => {
    if (!canSyncSelected || actionBusy) return;
    setSyncingPosts(true);
    try {
      await c.run(async () => {
        await post(`/ops/accounts/${selectedAcc}/posts/sync`, {});
        await load(true);
      }, "已同步平台作品列表");
    } finally {
      setSyncingPosts(false);
    }
  };

  if (selectedPostId) {
    const initialPost = posts.find((p) => String(p.id) === selectedPostId) || null;
    return (
      <OpsPostDetail
        {...c}
        postId={selectedPostId}
        initialPost={initialPost}
        initialSection={initialDetailSection}
        onBack={closePostDetail}
        onChanged={() => {
          void load(true);
        }}
      />
    );
  }
  return (
    <>
      <Notice>
        作品与数据指标对小红书等平台的缺失哨兵值（-1）已自动清洗为空值（显示为 “—”），绝不补零混淆真实数据；线上删除作品入口本期保持「暂不开放」。
      </Notice>

      <Card
        title={`账号运营快照 · ${stats.length}`}
        subtitle={
          trend?.daily?.length
            ? `近周期趋势序列：${trend.daily.length} 条分日记录`
            : "可选择上方账号查看近周期作品趋势"
        }
        action={
          <div className="button-row">
            <select
              aria-label="选择账号"
              value={selectedAcc}
              disabled={actionBusy}
              onChange={(e) => setSelectedAcc(e.target.value)}
            >
              <option value="">请选择账号操作同步</option>
              {stats.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.platform_name} · {a.nickname}
                  {a.can_operate_node === false ? "（只读）" : ""}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={!canSyncSelected || actionBusy}
              title={syncBlockedTitle}
              onClick={() => void handleRefreshStats()}
            >
              <RefreshCw size={15} className={refreshingStats ? "inline-spin" : undefined} />
              {refreshingStats ? "刷新中…" : "刷新账号统计"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={!canSyncSelected || actionBusy}
              title={syncBlockedTitle}
              onClick={() => void handleSyncPosts()}
            >
              {syncingPosts && <Loader2 size={15} className="inline-spin" />}
              {syncingPosts ? "同步中…" : "同步账号作品"}
            </button>
          </div>
        }
      >
        {refreshingStats && (
          <CartoonLoading
            compact
            text={`正在刷新「${selectedAccountLabel}」的账号统计，请稍等…`}
          />
        )}
        {syncingPosts && (
          <CartoonLoading
            compact
            text={`正在同步「${selectedAccountLabel}」的平台作品与数据，请稍等…`}
          />
        )}
        {loading && !stats.length ? (
          <CartoonLoading compact text="正在加载账号运营快照，请稍等…" />
        ) : stats.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>账号</th>
                  <th>平台</th>
                  <th>粉丝总数</th>
                  <th>累计赞</th>
                  <th>更新日期</th>
                </tr>
              </thead>
              <tbody>
                {statPage.items.map((a) => (
                  <tr key={a.id}>
                    <td>{a.nickname}</td>
                    <td>{a.platform_name}</td>
                    <td>{cell(a.stats?.fans_total)}</td>
                    <td>{cell(a.stats?.likes)}</td>
                    <td>{cell(a.stats?.observed_date)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无账号统计" body="请先在「账号与授权」同步账号后刷新指标。" />
        )}
        <Pagination label="账号运营快照" state={statPage} />
      </Card>

      <Card title={`已同步作品 · ${posts.length}`}>
        {syncingPosts && (
          <CartoonLoading
            compact
            text={`正在同步「${selectedAccountLabel}」的作品列表，完成后将自动刷新，请稍等…`}
          />
        )}
        {loading && !posts.length ? (
          <CartoonLoading text="正在加载已同步作品，请稍等…" />
        ) : posts.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>作品标题</th>
                  <th>平台 / 账号</th>
                  <th>播放</th>
                  <th>点赞</th>
                  <th>评论</th>
                  <th>完播率(%)</th>
                  <th>发布时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {postPage.items.map((p) => {
                  const origUrl = safeHttpUrl(p.url);
                  return (
                    <tr key={p.id}>
                      <td>
                        <button
                          type="button"
                          className="ops-post-title-btn"
                          onClick={() => openPostDetail(p)}
                          title="查看该作品的发布任务情况、分日数据明细与具体评论内容"
                        >
                          {p.title || "未命名作品"}
                        </button>
                      </td>
                      <td>
                        {p.platform_name} · {p.account_id ? p.account_nickname || "账号未命名" : "账号未记录"}
                      </td>
                      <td>{cell(p.views)}</td>
                      <td>{cell(p.likes)}</td>
                      <td>{cell(p.comments)}</td>
                      <td>{p.full_view_rate != null ? Number(p.full_view_rate).toFixed(1) : "—"}</td>
                      <td>{p.post_time || "—"}</td>
                      <td>
                        <div className="button-row">
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openPostDetail(p)}
                          >
                            <FileText size={14} />
                            作品详情
                          </button>
                          {origUrl ? (
                            <a
                              href={origUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-button ops-inline-ext-btn"
                              title={`在新标签页打开平台原地址：${origUrl}`}
                            >
                              <ExternalLink size={14} />
                              查看原地址
                            </a>
                          ) : (
                            <button type="button" className="text-button" disabled title="该作品暂无平台原地址">
                              <ExternalLink size={14} />
                              查看原地址
                            </button>
                          )}
                          <button
                            type="button"
                            className="text-button"
                            onClick={() => openPostDetail(p, "daily")}
                          >
                            <BarChart2 size={14} />
                            分日明细
                          </button>
                          {p.can_operate_node !== false ? (
                            <button type="button" className="text-button" onClick={() => setVisibleTarget(p)}>
                              <EyeOff size={14} />
                              改仅自己可见
                            </button>
                          ) : (
                            <small className="muted" style={{ marginLeft: 8 }}>只读</small>
                          )}
                          <button
                            type="button"
                            className="text-button"
                            disabled
                            title="暂不开放，当前版本不支持线上删稿"
                          >
                            删除作品（暂不开放）
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无已同步作品" body="选择上方账号并点击「同步账号作品」即可拉取平台作品与指标。" />
        )}
        <Pagination label="平台作品" state={postPage} />
      </Card>

      {visibleTarget && (
        <Modal title={`修改作品可见性 · ${visibleTarget.title || "未命名作品"}`} onClose={() => setVisibleTarget(null)}>
          <Notice>将向渠道推广器下发单条可见性调整任务，把该作品设为「仅自己可见」。</Notice>
          <div className="modal-actions">
            <button
              type="button"
              className="primary"
              disabled={updatingVisible}
              onClick={async () => {
                if (updatingVisible) return;
                setUpdatingVisible(true);
                try {
                  await c.run(async () => {
                    await post(`/ops/posts/${visibleTarget.id}/visibility`, { visible: 1, confirm: true });
                    setVisibleTarget(null);
                    await load(true);
                  }, "已提交修改作品可见性任务");
                } finally {
                  setUpdatingVisible(false);
                }
              }}
            >
              {updatingVisible && <Loader2 size={15} className="inline-spin" />}
              {updatingVisible ? "提交中…" : "确认设为仅自己可见"}
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
