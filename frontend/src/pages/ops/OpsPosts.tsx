import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useMemo, useState } from "react";
import { RefreshCw, BarChart2, EyeOff, ExternalLink, FileText, Download, Loader2 } from "lucide-react";
import { api, post, type Row } from "../../api";
import { Card, Empty, Modal, Notice, safeHttpUrl } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import AccountNameWithLogin from "../../components/AccountNameWithLogin";
import { type Ctx } from "../../context";
import OpsPostDetail from "./OpsPostDetail";

const cell = (v: any) => (v === null || v === undefined ? "—" : String(v));

function readPostIdFromHash(): string {
  const qs = location.hash.split("?")[1] || "";
  return new URLSearchParams(qs).get("post_id") || "";
}

function normalizePlatformKey(raw?: string | null): string {
  const s = String(raw || "").trim().toLowerCase();
  if (!s) return "";
  if (s === "douyin" || s === "抖音" || s === "dy") return "douyin";
  if (s === "xiaohongshu" || s === "小红书" || s === "xhs") return "xiaohongshu";
  if (s === "channels" || s === "视频号" || s === "微信视频号") return "channels";
  if (s === "gongzhonghao" || s === "公众号" || s === "微信公众号" || s === "wechat") return "gongzhonghao";
  if (s === "kuaishou" || s === "快手") return "kuaishou";
  if (s === "bilibili" || s === "哔哩哔哩" || s === "b站") return "bilibili";
  if (s === "toutiao" || s === "头条号" || s === "今日头条") return "toutiao";
  if (s === "weibo" || s === "微博") return "weibo";
  if (s === "zhihu" || s === "知乎") return "zhihu";
  return s;
}

function opsPlatformPillClass(platform?: string, platformName?: string): string {
  const code = String(platform || "").toLowerCase();
  const name = String(platformName || "");
  if (code === "gongzhonghao" || name.includes("公众号")) return "is-wechat";
  if (code === "xiaohongshu" || name.includes("小红书")) return "is-xhs";
  if (code === "channels" || name.includes("视频号")) return "is-channels";
  if (code === "douyin" || name.includes("抖音")) return "is-douyin";
  if (code === "bili" || name.includes("哔哩") || name.includes("B站")) return "is-bili";
  return "is-default";
}

function isLoginInvalid(acc: Row): boolean {
  const st = String(acc.login_status || "").trim().toLowerCase();
  return st.includes("失效") || st.includes("过期") || st.includes("未登录") || st.includes("expired") || st.includes("invalid");
}

function accountPriorityScore(acc: Row): number {
  let score = 0;
  if (acc.can_operate_node !== false) score += 100;
  if (acc.availability_status === "ready") score += 40;
  if (!isLoginInvalid(acc)) score += 20;
  if (acc.stats && (acc.stats.fans_total != null || acc.stats.likes != null)) score += 5;
  return score;
}

export default function OpsPosts(c: Ctx) {
  const [posts, setPosts] = useState<Row[]>([]),
    [stats, setStats] = useState<Row[]>([]),
    [trend, setTrend] = useState<Row | null>(null),
    [selectedPostId, setSelectedPostId] = useState<string>(() => readPostIdFromHash()),
    [initialDetailSection, setInitialDetailSection] = useState<"daily" | "comments" | null>(null),
    [visibleTarget, setVisibleTarget] = useState<Row | null>(null),
    [selectedPlatform, setSelectedPlatform] = useState(""),
    [selectedAcc, setSelectedAcc] = useState(""),
    [loading, setLoading] = useState(true),
    [busyKey, setBusyKey] = useState(""),
    [updatingVisible, setUpdatingVisible] = useState(false),
    [syncNotice, setSyncNotice] = useState("");

  const load = async (accId = selectedAcc, silent = false) => {
    if (!silent) setLoading(true);
    try {
      await Promise.allSettled([
        api<Row[]>(`/ops/posts`).then(setPosts).catch(() => {}),
        api<Row[]>(`/ops/stats/accounts`).then(setStats).catch(() => {}),
        api<Row>(`/ops/posts/trend${accId ? `?account_id=${encodeURIComponent(accId)}` : ""}`)
          .then(setTrend)
          .catch(() => {}),
      ]);
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useEffect(() => {
    void load(selectedAcc);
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

  // Idempotent frontend dedup by (normalized_platform, vendor_uid) so multi-node admin views never show duplicate accounts
  const dedupedStats = useMemo(() => {
    const bestByKey = new Map<string, Row>();
    for (const a of stats) {
      const pKey = normalizePlatformKey(a.platform || a.platform_name);
      const uidKey = String(a.vendor_uid || a.id || "").trim();
      const key = `${pKey}:${uidKey}`;
      const prev = bestByKey.get(key);
      if (!prev || accountPriorityScore(a) > accountPriorityScore(prev)) {
        bestByKey.set(key, a);
      }
    }
    return Array.from(bestByKey.values());
  }, [stats]);

  const platformOptions = useMemo(() => {
    const map = new Map<string, { key: string; label: string; count: number; operableCount: number }>();
    for (const a of dedupedStats) {
      const key = normalizePlatformKey(a.platform || a.platform_name);
      if (!key) continue;
      const label = String(a.platform_name || a.platform || key);
      const cur = map.get(key) || { key, label, count: 0, operableCount: 0 };
      cur.count += 1;
      if (a.can_operate_node !== false) cur.operableCount += 1;
      map.set(key, cur);
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  }, [dedupedStats]);

  const accountsInPlatform = useMemo(() => {
    if (!selectedPlatform) return dedupedStats;
    return dedupedStats.filter((a) => normalizePlatformKey(a.platform || a.platform_name) === selectedPlatform);
  }, [dedupedStats, selectedPlatform]);

  const filteredStats = useMemo(() => {
    let rows = accountsInPlatform;
    if (selectedAcc) {
      rows = rows.filter((a) => String(a.id) === selectedAcc);
    }
    return rows;
  }, [accountsInPlatform, selectedAcc]);

  const selectedAccount = useMemo(
    () => dedupedStats.find((a) => String(a.id) === selectedAcc) || null,
    [dedupedStats, selectedAcc],
  );
  const selectedPlatformInfo = useMemo(
    () => platformOptions.find((p) => p.key === selectedPlatform) || null,
    [platformOptions, selectedPlatform],
  );

  const filteredPosts = useMemo(() => {
    return posts.filter((p) => {
      if (selectedPlatform && normalizePlatformKey(p.platform || p.platform_name) !== selectedPlatform) {
        return false;
      }
      if (selectedAcc) {
        if (String(p.account_id || "") === selectedAcc) return true;
        if (
          selectedAccount &&
          selectedAccount.vendor_uid &&
          String(p.account_nickname || "") === String(selectedAccount.nickname || "") &&
          normalizePlatformKey(p.platform || p.platform_name) ===
            normalizePlatformKey(selectedAccount.platform || selectedAccount.platform_name)
        ) {
          return true;
        }
        return false;
      }
      return true;
    });
  }, [posts, selectedPlatform, selectedAcc, selectedAccount]);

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

  const handlePlatformChange = (nextPlatform: string) => {
    setSelectedPlatform(nextPlatform);
    if (selectedAcc && nextPlatform) {
      const curAcc = dedupedStats.find((a) => String(a.id) === selectedAcc);
      if (!curAcc || normalizePlatformKey(curAcc.platform || curAcc.platform_name) !== nextPlatform) {
        setSelectedAcc("");
      }
    }
  };

  const runSingleRefreshStats = async (acc: Row) => {
    if (busyKey) return;
    const key = `stats:${acc.id}`;
    setBusyKey(key);
    setSyncNotice("");
    try {
      await c.run(async () => {
        await post(`/ops/accounts/${acc.id}/stats/refresh`, {});
        await load(selectedAcc, true);
      }, `已刷新「${acc.platform_name || acc.platform} · ${acc.nickname}」账号统计`);
    } finally {
      setBusyKey("");
    }
  };

  const runSingleSyncPosts = async (acc: Row) => {
    if (busyKey) return;
    const key = `posts:${acc.id}`;
    setBusyKey(key);
    setSyncNotice("");
    try {
      await c.run(async () => {
        const res = (await post(`/ops/accounts/${acc.id}/posts/sync`, {})) as Row;
        const cnt = Number(res?.synced ?? 0);
        setSyncNotice(`已同步「${acc.platform_name || acc.platform} · ${acc.nickname}」平台作品（本次更新 ${cnt} 条，已自动按作品 ID 幂等去重）。`);
        await load(selectedAcc, true);
      }, `已同步「${acc.nickname}」平台作品列表`);
    } finally {
      setBusyKey("");
    }
  };

  const runPlatformBatch = async (kind: "stats" | "posts") => {
    if (!selectedPlatformInfo || busyKey) return;
    const key = `batch:${kind}:${selectedPlatformInfo.key}`;
    setBusyKey(key);
    setSyncNotice("");
    try {
      await c.run(async () => {
        const endpoint =
          kind === "stats" ? "/ops/stats/accounts/refresh-by-platform" : "/ops/posts/sync-by-platform";
        const res = (await post(endpoint, { platform: selectedPlatformInfo.key })) as Row;
        const msg = String(
          res?.message ||
            `${selectedPlatformInfo.label}${kind === "stats" ? "账号统计刷新" : "作品同步"}完成`,
        );
        setSyncNotice(msg);
        c.notify(msg);
        await load(selectedAcc, true);
      });
    } finally {
      setBusyKey("");
    }
  };

  const statPage = usePagination(filteredStats, `${selectedPlatform}:${selectedAcc}`);
  const postPage = usePagination(filteredPosts, `${selectedPlatform}:${selectedAcc}`);

  const isRefreshingStats = busyKey.startsWith("stats:") || busyKey.startsWith("batch:stats:");
  const isSyncingPosts = busyKey.startsWith("posts:") || busyKey.startsWith("batch:posts:");
  const isTopStatsBusy =
    busyKey.startsWith("batch:stats:") || Boolean(selectedAccount && busyKey === `stats:${selectedAccount.id}`);
  const isTopPostsBusy =
    busyKey.startsWith("batch:posts:") || Boolean(selectedAccount && busyKey === `posts:${selectedAccount.id}`);

  const busyTargetLabel = useMemo(() => {
    if (!busyKey) return "所选账号";
    if (busyKey.startsWith("stats:") || busyKey.startsWith("posts:")) {
      const targetId = busyKey.slice(busyKey.indexOf(":") + 1);
      const targetAcc = dedupedStats.find((a) => String(a.id) === targetId);
      if (targetAcc) {
        return `${targetAcc.platform_name || targetAcc.platform || ""} · ${targetAcc.nickname || "该账号"}`.replace(/^ · /, "");
      }
    } else if (busyKey.startsWith("batch:stats:") || busyKey.startsWith("batch:posts:")) {
      const pKey = busyKey.split(":")[2] || "";
      const opt = platformOptions.find((p) => p.key === pKey);
      if (opt) return `${opt.label}全部账号`;
    }
    return selectedAccount
      ? `${selectedAccount.platform_name || ""} · ${selectedAccount.nickname || "该账号"}`.replace(/^ · /, "")
      : selectedPlatformInfo
        ? `${selectedPlatformInfo.label}全部账号`
        : "所选账号";
  }, [busyKey, dedupedStats, platformOptions, selectedAccount, selectedPlatformInfo]);

  const canTopSync = selectedAccount
    ? selectedAccount.can_operate_node !== false
    : Boolean(selectedPlatformInfo && selectedPlatformInfo.operableCount > 0);
  const topBlockedTitle = selectedAccount
    ? selectedAccount.can_operate_node === false
      ? "仅账号所属本机执行端可触发实时同步"
      : busyKey
        ? "正在同步中，请稍候完成"
        : undefined
    : selectedPlatformInfo
      ? selectedPlatformInfo.operableCount <= 0
        ? `${selectedPlatformInfo.label}下暂无可操作的本机执行端账号`
        : busyKey
          ? "正在同步中，请稍候完成"
          : undefined
      : "请先选择平台或具体账号，或直接点击下方表格行内的快捷按钮";

  const topStatsLabel = isTopStatsBusy
    ? "刷新中…"
    : selectedAccount
      ? "刷新账号统计"
      : selectedPlatformInfo
        ? `刷新${selectedPlatformInfo.label}统计`
        : "刷新账号统计";

  const topPostsLabel = isTopPostsBusy
    ? "同步中…"
    : selectedAccount
      ? "同步账号作品"
      : selectedPlatformInfo
        ? `同步${selectedPlatformInfo.label}作品`
        : "同步账号作品";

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
          void load(selectedAcc, true);
        }}
      />
    );
  }

  return (
    <>
      <Notice>
        {syncNotice ||
          "作品与数据指标对小红书等平台的缺失哨兵值（-1）已自动清洗为空值（显示为 “—”），绝不补零混淆真实数据；线上删除作品入口本期保持「暂不开放」。"}
      </Notice>

      <Card
        title={`账号运营快照 · ${filteredStats.length}${filteredStats.length !== dedupedStats.length ? ` / ${dedupedStats.length}` : ""}`}
        subtitle={
          trend?.daily?.length
            ? `近周期趋势序列：${trend.daily.length} 条分日记录 · 支持按平台一键同步或点击表格行内快捷操作`
            : "支持先选平台批量同步（可不选具体账号），或直接点击下方任意账号行内的快捷按钮"
        }
      >
        <div className="ops-posts-toolbar">
          <div className="ops-posts-toolbar-filters">
            <select
              aria-label="选择平台"
              value={selectedPlatform}
              disabled={Boolean(busyKey)}
              onChange={(e) => handlePlatformChange(e.target.value)}
            >
              <option value="">全部平台（{dedupedStats.length}）</option>
              {platformOptions.map((opt) => (
                <option key={opt.key} value={opt.key}>
                  {opt.label}（{opt.count}）
                </option>
              ))}
            </select>
            <select
              aria-label="选择账号"
              value={selectedAcc}
              disabled={Boolean(busyKey)}
              onChange={(e) => setSelectedAcc(e.target.value)}
            >
              <option value="">
                {selectedPlatformInfo
                  ? `全部${selectedPlatformInfo.label}账号（${accountsInPlatform.length}，不选则按平台同步）`
                  : "全部账号（可先选平台或选单个账号）"}
              </option>
              {accountsInPlatform.map((a) => (
                <option key={a.id} value={a.id}>
                  {selectedPlatformInfo ? a.nickname : `${a.platform_name} · ${a.nickname}`}
                  {a.can_operate_node === false ? "（只读）" : isLoginInvalid(a) ? "（登录失效）" : ""}
                </option>
              ))}
            </select>
            {selectedAccount && (
              <AccountNameWithLogin
                accountId={selectedAccount.id}
                nickname={selectedAccount.nickname}
                platform={selectedAccount.platform}
                platformName={selectedAccount.platform_name}
                variant="pill"
                onReloginSuccess={() => {
                  void load();
                }}
              />
            )}
          </div>
          <div className="button-row ops-posts-toolbar-actions">
            <button
              type="button"
              disabled={!canTopSync || Boolean(busyKey)}
              title={topBlockedTitle}
              onClick={() => {
                if (selectedAccount) void runSingleRefreshStats(selectedAccount);
                else if (selectedPlatformInfo) void runPlatformBatch("stats");
              }}
            >
              <RefreshCw size={15} className={isTopStatsBusy ? "inline-spin" : undefined} />
              {topStatsLabel}
            </button>
            <button
              type="button"
              className="primary"
              disabled={!canTopSync || Boolean(busyKey)}
              title={topBlockedTitle}
              onClick={() => {
                if (selectedAccount) void runSingleSyncPosts(selectedAccount);
                else if (selectedPlatformInfo) void runPlatformBatch("posts");
              }}
            >
              {isTopPostsBusy ? <Loader2 size={15} className="inline-spin" /> : <Download size={15} />}
              {topPostsLabel}
            </button>
          </div>
        </div>
        {isRefreshingStats && (
          <CartoonLoading
            compact
            text={`正在刷新「${busyTargetLabel}」的账号统计，请稍等…`}
          />
        )}
        {isSyncingPosts && (
          <CartoonLoading
            compact
            text={`正在同步「${busyTargetLabel}」的平台作品与数据，请稍等…`}
          />
        )}
        {loading && !stats.length ? (
          <CartoonLoading compact text="正在加载账号运营快照，请稍等…" />
        ) : filteredStats.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>账号</th>
                  <th>平台</th>
                  <th>粉丝总数</th>
                  <th>累计赞</th>
                  <th>更新日期</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {statPage.items.map((a) => {
                  const canOp = a.can_operate_node !== false;
                  const rowStatsBusy = busyKey === `stats:${a.id}`;
                  const rowPostsBusy = busyKey === `posts:${a.id}`;
                  const rowBlockedTip = !canOp ? "仅账号所属本机执行端可触发实时同步" : undefined;
                  return (
                    <tr key={a.id}>
                      <td>
                        <AccountNameWithLogin
                          accountId={a.id}
                          nickname={a.nickname}
                          platform={a.platform}
                          platformName={a.platform_name}
                          variant="table"
                          strong
                          onReloginSuccess={() => {
                            void load();
                          }}
                        />
                      </td>
                      <td>
                        <span className={`ops-platform-pill ${opsPlatformPillClass(a.platform, a.platform_name)}`}>
                          {a.platform_name}
                        </span>
                      </td>
                      <td>{cell(a.stats?.fans_total)}</td>
                      <td>{cell(a.stats?.likes)}</td>
                      <td>{cell(a.stats?.observed_date)}</td>
                      <td>
                        {canOp ? (
                          <div className="button-row">
                            <button
                              type="button"
                              className="text-button"
                              disabled={Boolean(busyKey)}
                              onClick={() => void runSingleRefreshStats(a)}
                            >
                              <RefreshCw size={14} className={rowStatsBusy ? "inline-spin" : undefined} />
                              {rowStatsBusy ? "刷新中…" : "刷新统计"}
                            </button>
                            <button
                              type="button"
                              className="text-button"
                              disabled={Boolean(busyKey)}
                              onClick={() => void runSingleSyncPosts(a)}
                            >
                              {rowPostsBusy ? <Loader2 size={14} className="inline-spin" /> : <Download size={14} />}
                              {rowPostsBusy ? "同步中…" : "同步作品"}
                            </button>
                          </div>
                        ) : (
                          <small className="muted" title={rowBlockedTip}>
                            只读
                          </small>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="暂无账号统计" body="请先在「账号与授权」同步账号，或切换上方平台筛选条件。" />
        )}
        <Pagination label="账号运营快照" state={statPage} />
      </Card>

      <Card
        title={`已同步作品 · ${filteredPosts.length}${filteredPosts.length !== posts.length ? ` / ${posts.length}` : ""}`}
        subtitle={
          selectedAccount
            ? `当前筛选：${selectedAccount.platform_name} · ${selectedAccount.nickname}`
            : selectedPlatformInfo
              ? `当前筛选：${selectedPlatformInfo.label}全部账号`
              : undefined
        }
      >
        {isSyncingPosts && (
          <CartoonLoading
            compact
            text={`正在同步「${busyTargetLabel}」的作品列表，完成后将自动刷新，请稍等…`}
          />
        )}
        {loading && !posts.length ? (
          <CartoonLoading text="正在加载已同步作品，请稍等…" />
        ) : filteredPosts.length ? (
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
                        <AccountNameWithLogin
                          accountId={p.account_id}
                          nickname={p.account_nickname}
                          platform={p.platform}
                          platformName={p.platform_name}
                          showPlatform
                          variant="table"
                          emptyText={p.account_id ? "账号未命名" : "账号未记录"}
                          onReloginSuccess={() => {
                            void load();
                          }}
                        />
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
          <Empty
            title="暂无已同步作品"
            body={
              selectedPlatformInfo
                ? `当前「${selectedPlatformInfo.label}」暂无已同步作品，可点击上方「同步${selectedPlatformInfo.label}作品」或表格行内的「同步作品」拉取。`
                : "可点击上方「同步账号作品」或直接点击表格某账号行内的「同步作品」拉取平台作品与指标。"
            }
          />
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
                    await load(selectedAcc, true);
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
