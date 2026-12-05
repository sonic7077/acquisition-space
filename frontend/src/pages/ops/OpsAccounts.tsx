import { Pagination, usePagination } from "../../components/Pagination";
import { useEffect, useState, type FormEvent } from "react";
import {
  RefreshCw,
  ShieldCheck,
  QrCode,
  Trash2,
  Unlink,
  MessageSquarePlus,
  Plus,
  Download,
} from "lucide-react";
import { api, post, type Row } from "../../api";
import { Badge, Card, Empty, Field, Modal, Notice } from "../../components/ui";
import ExecutorNodesPanel from "../../components/ExecutorNodesPanel";
import AgentDeployModal from "../../components/AgentDeployModal";
import { type Ctx } from "../../context";

const PLATFORMS = [
  ["抖音", "Douyin"],
  ["小红书", "XiaoHongShu"],
  ["视频号", "Channels"],
  ["哔哩哔哩", "Bili"],
];

const isLoginExpired = (status?: string) =>
  /失效|过期|未登录|离线|移除|invalid|expired/i.test(String(status || ""));

export default function OpsAccounts(c: Ctx) {
  const [accounts, setAccounts] = useState<Row[]>([]),
    [nodesInfo, setNodesInfo] = useState<Row | null>(null),
    [includeRemoved, setIncludeRemoved] = useState(false),
    [filterAvailability, setFilterAvailability] = useState(""),
    [unboundOnly, setUnboundOnly] = useState(false),
    [deployOpen, setDeployOpen] = useState(false),
    [loginModal, setLoginModal] = useState(false),
    [reloginAccount, setReloginAccount] = useState<Row | null>(null),
    [selectedPlatform, setSelectedPlatform] = useState("抖音"),
    [channelsSubType, setChannelsSubType] = useState("1"),
    [challenge, setChallenge] = useState<Row | null>(null),
    [bindTarget, setBindTarget] = useState<Row | null>(null),
    [removeTarget, setRemoveTarget] = useState<Row | null>(null),
    [remarkTarget, setRemarkTarget] = useState<Row | null>(null),
    [dupData, setDupData] = useState<Row | null>(null),
    [offlineAccountTarget, setOfflineAccountTarget] = useState<Row | null>(null),
    [softDeleteTarget, setSoftDeleteTarget] = useState<Row | null>(null),
    [hardDeleteTarget, setHardDeleteTarget] = useState<Row | null>(null),
    [busy, setBusy] = useState(false);

  const load = (
    showRemoved = includeRemoved,
    avail = filterAvailability,
    onlyUnbound = unboundOnly,
  ) => {
    const params = new URLSearchParams();
    if (c.ip) params.set("ip_id", c.ip);
    if (showRemoved) params.set("include_removed", "true");
    if (avail) params.set("availability_status", avail);
    if (onlyUnbound) params.set("unbound_only", "true");
    const q = params.toString() ? `?${params.toString()}` : "";
    api<Row[]>(`/ops/accounts${q}`)
      .then(setAccounts)
      .catch(() => {});
    api<Row>("/ops/nodes").then(setNodesInfo).catch(() => {});
  };

  useEffect(() => {
    load(includeRemoved, filterAvailability, unboundOnly);
  }, [c.version, c.ip, includeRemoved, filterAvailability, unboundOnly]);

  const ipName = (id: string) => c.ips.find((x) => x.id === id)?.name || "未绑定IP";
  const myNode: Row | null = nodesInfo?.my_node || null;
  const allowHardDelete = Boolean(nodesInfo?.allow_account_hard_delete) && c.me.role === "admin";

  async function syncMyAccounts() {
    setBusy(true);
    await c.run(async () => {
      const res = await post("/ops/accounts/sync", {
        ...(myNode?.id ? { node_id: myNode.id } : {}),
      });
      setAccounts(res.accounts || []);
      load();
    }, "已从本机发布端同步业务账号");
    setBusy(false);
  }

  async function createIframeLogin(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const plat = reloginAccount ? reloginAccount.platform_name : String(f.get("platform") || selectedPlatform);
    const subTypeVal = Number(f.get("sub_type") || channelsSubType || 1);
    const isChannels = reloginAccount ? reloginAccount.platform === "Channels" : plat === "视频号";
    setBusy(true);
    await c.run(async () => {
      const ch = reloginAccount
        ? await post(`/ops/accounts/${reloginAccount.id}/login-link`, isChannels ? { sub_type: subTypeVal } : {})
        : await post("/ops/login-links", {
            platform: plat,
            ...(myNode?.id ? { node_id: myNode.id } : {}),
            ...(isChannels ? { sub_type: subTypeVal } : {}),
          });
      setChallenge(ch);
    }, "已获取登录助手链接，请扫码确认");
    setBusy(false);
  }

  async function bindIp(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!bindTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${bindTarget.id}/bind`, { ip_id: f.get("ip_id") });
      setBindTarget(null);
      load();
    }, "平台账号归属已绑定");
  }

  async function submitRemoveAccount(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!removeTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${removeTarget.id}/remove`, {
        confirm: true,
        confirm_nickname: String(f.get("confirm_nickname") || ""),
        cancel_pending: f.get("cancel_pending") === "on",
      });
      setRemoveTarget(null);
      load();
    }, "已从本机发布端移除该账号托管（历史记录已保留）");
  }

  async function submitRemark(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!remarkTarget) return;
    const f = new FormData(e.currentTarget);
    await c.run(async () => {
      await post(`/ops/accounts/${remarkTarget.id}/remark`, {
        remark: String(f.get("remark") || ""),
      });
      setRemarkTarget(null);
      load();
    }, "账号备注已更新");
  }

  const accountPage = usePagination(accounts, JSON.stringify([c.ip, includeRemoved, filterAvailability, unboundOnly]));

  return (
    <>
      <Notice>
        1:1 本机伴生模式：每位操作者在当前电脑运行本机执行端与桌面发布端，点击「同步业务账号」即可拉取已登录的抖音、小红书、视频号与 B 站业务账号，并绑定归属 IP。
      </Notice>

      <Card
        title="我的本机执行端"
        subtitle={
          myNode
            ? `${myNode.name} · 127.0.0.1:${myNode.local_port || 18899} · 状态：${myNode.status === "online" ? "在线就绪" : "当前离线"}`
            : "尚未配对本机执行端，请先安装并配对以启用同步账号、零上传选片与自动发布"
        }
        action={
          <div className="button-row">
            <button type="button" onClick={() => setDeployOpen(true)}>
              <Download size={15} />
              {myNode ? "重新配对 / 查看安装" : "配对本机执行端"}
            </button>
            <button
              type="button"
              className="primary"
              disabled={busy || !myNode || myNode.status !== "online"}
              onClick={syncMyAccounts}
            >
              <RefreshCw size={15} />
              同步业务账号
            </button>
          </div>
        }
      >
        <div className="button-row" style={{ alignItems: "center", flexWrap: "wrap" }}>
          <Badge value={myNode?.status || "offline"} />
          {myNode ? (
            <small className="muted">
              版本 {myNode.vcat_version || "—"} · 排队 {myNode.queued_commands ?? 0} · 执行中 {myNode.running_commands ?? 0}
            </small>
          ) : (
            <small className="muted">完成本机配对后即可在此一键同步业务账号。</small>
          )}
        </div>
      </Card>

      <Card
        title={`平台业务账号 · ${accounts.length}`}
        subtitle="绑定所属 IP 后，即可在「发布排期」与「发布日历」中选择对应账号发布"
        action={
          <div className="button-row">
            <button
              type="button"
              disabled={busy || !myNode || myNode.status !== "online"}
              onClick={() => {
                setReloginAccount(null);
                setSelectedPlatform("抖音");
                setChannelsSubType("1");
                setChallenge(null);
                setLoginModal(true);
              }}
            >
              <Plus size={15} />
              扫码新增账号
            </button>
            {c.me.role === "admin" && (
              <button
                type="button"
                onClick={() =>
                  c.run(async () => {
                    setDupData(await api("/ops/accounts/duplicates"));
                  })
                }
              >
                重复账号检查
              </button>
            )}
          </div>
        }
      >
        <div className="ops-filter-bar" style={{ marginBottom: 12 }}>
          <select
            aria-label="按可用态筛选"
            value={filterAvailability}
            onChange={(e) => setFilterAvailability(e.target.value)}
          >
            <option value="">全部可用态</option>
            <option value="ready">就绪可发</option>
            <option value="platform_expired">平台登录失效</option>
            <option value="node_offline">执行端离线</option>
            <option value="disabled">已下线禁用</option>
          </select>
          <label className="check-row">
            <input
              type="checkbox"
              checked={unboundOnly}
              onChange={(e) => setUnboundOnly(e.target.checked)}
            />
            仅看未绑定IP
          </label>
          <label className="check-row">
            <input
              type="checkbox"
              checked={includeRemoved}
              onChange={(e) => setIncludeRemoved(e.target.checked)}
            />
            显示已移除/逻辑删除
          </label>
          {(filterAvailability || unboundOnly || includeRemoved) && (
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setFilterAvailability("");
                setUnboundOnly(false);
                setIncludeRemoved(false);
              }}
            >
              重置筛选
            </button>
          )}
        </div>

        {accounts.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>账号昵称 / UID</th>
                  <th>平台</th>
                  <th>所属执行端</th>
                  <th>绑定IP</th>
                  <th>登录状态</th>
                  <th>综合可用态</th>
                  <th>诊断/验证</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {accountPage.items.map((a) => {
                  const avail = String(a.availability_status || "ready");
                  const isDimmed = avail === "node_offline" || avail === "disabled";
                  const liveDisabled = !["ready", "platform_expired"].includes(avail);
                  return (
                    <tr key={a.id} className={isDimmed ? "ops-row-dimmed" : undefined}>
                      <td>
                        <strong>{a.nickname}</strong>
                        <small style={{ display: "block" }}>{a.vendor_uid}</small>
                        {a.remark && <small className="muted">备注：{a.remark}</small>}
                      </td>
                      <td>{a.platform_name}</td>
                      <td>
                        <div>{a.node_name || "本机执行端"}</div>
                        <small className="muted">{a.node_status === "online" ? "在线" : a.node_status || "离线"}</small>
                      </td>
                      <td>{ipName(a.ip_id)}</td>
                      <td>
                        <Badge value={a.login_status} />
                      </td>
                      <td>
                        <div className="exec-status-cell">
                          <Badge value={avail} />
                          {a.availability_reason && (
                            <small className="muted">{a.availability_reason}</small>
                          )}
                        </div>
                      </td>
                      <td>
                        {a.platform === "Channels" ? (
                          <small>{a.is_verified ? "已诊断" : "未诊断"}</small>
                        ) : (
                          <small className="muted">—</small>
                        )}
                      </td>
                      <td>
                        {a.active ? (
                          <div className="button-row">
                            <button className="text-button" onClick={() => setBindTarget(a)}>
                              绑定IP
                            </button>
                            {a.ip_id && (
                              <button
                                className="text-button"
                                onClick={() =>
                                  c.run(async () => {
                                    await post(`/ops/accounts/${a.id}/unbind`, {});
                                    load();
                                  }, "已解除账号 IP 绑定")
                                }
                              >
                                <Unlink size={14} />
                                解绑IP
                              </button>
                            )}
                            <button className="text-button" onClick={() => setRemarkTarget(a)}>
                              <MessageSquarePlus size={14} />
                              备注
                            </button>
                            {a.platform !== "GongZhongHao" && (
                              <button
                                className="text-button"
                                disabled={busy || liveDisabled}
                                title={liveDisabled ? a.availability_reason || "当前不可实时执行" : undefined}
                                onClick={async () => {
                                  setBusy(true);
                                  setReloginAccount(a);
                                  setSelectedPlatform(a.platform_name || "视频号");
                                  setChannelsSubType("1");
                                  setChallenge(null);
                                  await c.run(async () => {
                                    const ch = await post(
                                      `/ops/accounts/${a.id}/login-link`,
                                      a.platform === "Channels" ? { sub_type: 1 } : {},
                                    );
                                    setChallenge(ch);
                                    setLoginModal(true);
                                  }, "已生成登录链接，请扫码完成登录");
                                  setBusy(false);
                                }}
                              >
                                <QrCode size={14} />
                                {avail === "platform_expired" || isLoginExpired(a.login_status) ? "扫码重登" : "获取登录链接"}
                              </button>
                            )}
                            {a.account_status === "disabled" ? (
                              <button
                                className="text-button primary-text"
                                onClick={() =>
                                  c.run(async () => {
                                    await post(`/ops/accounts/${a.id}/online`, {});
                                    load();
                                  }, `已恢复上线「${a.nickname}」`)
                                }
                              >
                                上线启用
                              </button>
                            ) : (
                              <button
                                className="text-button"
                                onClick={() => setOfflineAccountTarget(a)}
                              >
                                下线禁用
                              </button>
                            )}
                            {a.platform === "Channels" && (
                              <>
                                <button
                                  className="text-button"
                                  disabled={liveDisabled}
                                  onClick={() =>
                                    c.run(async () => {
                                      await post(`/ops/accounts/${a.id}/verify`, {});
                                      load();
                                    }, "已完成视频号账号诊断")
                                  }
                                >
                                  <ShieldCheck size={14} />
                                  诊断
                                </button>
                                <button
                                  className="text-button"
                                  disabled={liveDisabled || avail === "platform_expired" || isLoginExpired(a.login_status)}
                                  onClick={() =>
                                    c.run(async () => {
                                      await post(`/ops/accounts/${a.id}/verify-link`, {});
                                      c.go("ops-challenges");
                                    }, "已生成视频号验证二维码，请在授权中心扫码")
                                  }
                                >
                                  扫脸验证
                                </button>
                              </>
                            )}
                            <button
                              className="text-button"
                              disabled={liveDisabled}
                              onClick={() => setRemoveTarget(a)}
                            >
                              <Trash2 size={14} />
                              移除账号
                            </button>
                            <button
                              className="text-button danger-text"
                              onClick={() => setSoftDeleteTarget(a)}
                            >
                              逻辑删除
                            </button>
                            {allowHardDelete && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setHardDeleteTarget(a)}
                              >
                                物理删除(测试)
                              </button>
                            )}
                          </div>
                        ) : (
                          <div className="button-row">
                            <small className="muted">
                              {a.account_status === "deleted"
                                ? "已逻辑删除（保留历史发布）"
                                : "已移除（保留审计）"}
                            </small>
                            {allowHardDelete && (
                              <button
                                className="text-button danger-text"
                                onClick={() => setHardDeleteTarget(a)}
                              >
                                物理删除(测试)
                              </button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title="暂无已同步的平台账号"
            body="请先配对并启动本机执行端，然后点击上方「同步业务账号」或「扫码新增账号」。"
          />
        )}
        <Pagination label="平台账号与授权" state={accountPage} />
      </Card>

      <ExecutorNodesPanel ctx={c} nodesInfo={nodesInfo} onChanged={setNodesInfo} />

      {deployOpen && (
        <AgentDeployModal ctx={c} onClose={() => setDeployOpen(false)} onDone={() => load()} />
      )}

      {loginModal && (
        <Modal
          title={reloginAccount ? `扫码重登 · ${reloginAccount.nickname}` : "扫码新增平台业务账号"}
          onClose={() => {
            setLoginModal(false);
            setReloginAccount(null);
            setChallenge(null);
          }}
        >
          {!challenge ? (
            <form onSubmit={createIframeLogin}>
              {!reloginAccount && (
                <Field label="选择目标平台">
                  <select
                    name="platform"
                    value={selectedPlatform}
                    onChange={(e) => setSelectedPlatform(e.target.value)}
                  >
                    {PLATFORMS.map(([cn]) => (
                      <option key={cn} value={cn}>
                        {cn}
                      </option>
                    ))}
                  </select>
                </Field>
              )}
              {(reloginAccount ? reloginAccount.platform === "Channels" : selectedPlatform === "视频号") && (
                <Field label="视频号登录方式">
                  <select
                    name="sub_type"
                    value={channelsSubType}
                    onChange={(e) => setChannelsSubType(e.target.value)}
                  >
                    <option value="1">视频号助手</option>
                    <option value="2">带货助手</option>
                  </select>
                </Field>
              )}
              <button className="primary" disabled={busy}>
                生成登录链接 / 二维码
              </button>
            </form>
          ) : (
            <div>
              <Notice>请使用对应平台手机 App 扫描二维码或在下方官方登录页中完成登录授权。</Notice>
              {challenge.iframe_url && (
                <div style={{ margin: "12px 0" }}>
                  <a className="button-link" href={challenge.iframe_url} target="_blank" rel="noreferrer">
                    在新标签页打开官方登录页 ↗
                  </a>
                </div>
              )}
              <div style={{ textAlign: "center", margin: "12px 0" }}>
                <img
                  src={`/api/ops/auth-challenges/${challenge.id}/qr`}
                  alt="平台登录二维码"
                  style={{ maxWidth: 220, borderRadius: 8, border: "1px solid #e2e8f0" }}
                />
              </div>
              <div className="button-row">
                <button
                  className="primary"
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${challenge.id}/complete`, {});
                      const res = await post("/ops/accounts/sync", {
                        node_id: challenge.node_id,
                        ...(reloginAccount ? {} : { source: "web_iframe" }),
                      });
                      setAccounts(res.accounts || []);
                      setReloginAccount(null);
                      setLoginModal(false);
                      load();
                    }, "已同步最新入库账号")
                  }
                >
                  我已完成扫码 · 同步新账号
                </button>
                <button
                  onClick={() =>
                    c.run(async () => {
                      await post(`/ops/auth-challenges/${challenge.id}/cancel`, {});
                      setChallenge(null);
                      setReloginAccount(null);
                      setLoginModal(false);
                    }, "已取消待办并回收上号链接")
                  }
                >
                  取消并回收链接
                </button>
              </div>
            </div>
          )}
        </Modal>
      )}

      {bindTarget && (
        <Modal title={`绑定归属IP · ${bindTarget.nickname}`} onClose={() => setBindTarget(null)}>
          <form onSubmit={bindIp}>
            <Field label="目标授权IP">
              <select name="ip_id" defaultValue={bindTarget.ip_id || ""} required>
                <option value="">请选择IP</option>
                {c.ips.map((ip) => (
                  <option key={ip.id} value={ip.id}>
                    {ip.name}
                  </option>
                ))}
              </select>
            </Field>
            <button className="primary">保存绑定</button>
          </form>
        </Modal>
      )}

      {removeTarget && (
        <Modal title={`从本机发布端移除账号 · ${removeTarget.nickname}`} onClose={() => setRemoveTarget(null)}>
          <Notice>
            此操作仅从本机发布端软件中移除对该账号的托管，不会注销平台账号本身；获客空间历史作品与审计记录仍会保留。
          </Notice>
          <form onSubmit={submitRemoveAccount}>
            <Field label={`请输入账号昵称「${removeTarget.nickname}」以确认移除`}>
              <input name="confirm_nickname" required placeholder={removeTarget.nickname} />
            </Field>
            <label className="check-row">
              <input type="checkbox" name="cancel_pending" />
              若存在排队中的待发任务，同时取消后再移除
            </label>
            <button className="primary">确认移除</button>
          </form>
        </Modal>
      )}

      {remarkTarget && (
        <Modal title={`设置账号备注 · ${remarkTarget.nickname}`} onClose={() => setRemarkTarget(null)}>
          <form onSubmit={submitRemark}>
            <Field label="备注内容（留空清除）">
              <input name="remark" maxLength={200} placeholder="例如：核心主号-华东区" />
            </Field>
            <button className="primary">保存备注</button>
          </form>
        </Modal>
      )}

      {dupData && (
        <Modal title="重复账号检查与去重" onClose={() => setDupData(null)}>
          <pre>{JSON.stringify(dupData, null, 2)}</pre>
          <div className="button-row">
            <button
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post("/ops/accounts/dedupe", { confirm: true });
                  setDupData(null);
                  load();
                }, "已执行账号去重")
              }
            >
              确认执行去重
            </button>
          </div>
        </Modal>
      )}

      {offlineAccountTarget && (
        <Modal
          title={`下线禁用业务账号 · ${offlineAccountTarget.nickname}`}
          onClose={() => setOfflineAccountTarget(null)}
        >
          <Notice>
            仅在获客空间内下线禁用该业务账号：待执行队列任务将暂停、不可再派发新发布；不会影响本机发布端状态，可随时恢复「上线启用」。
          </Notice>
          <div className="button-row" style={{ justifyContent: "flex-end" }}>
            <button type="button" onClick={() => setOfflineAccountTarget(null)}>
              取消
            </button>
            <button
              type="button"
              className="primary"
              onClick={() =>
                c.run(async () => {
                  await post(`/ops/accounts/${offlineAccountTarget.id}/offline`, {});
                  setOfflineAccountTarget(null);
                  load();
                }, `已下线禁用业务账号「${offlineAccountTarget.nickname}」`)
              }
            >
              确认下线禁用
            </button>
          </div>
        </Modal>
      )}

      {softDeleteTarget && (
        <Modal
          title={`逻辑删除业务账号 · ${softDeleteTarget.nickname}`}
          onClose={() => setSoftDeleteTarget(null)}
        >
          <Notice>
            逻辑删除会停用该业务账号并解除 IP 归属，但完整保留所有历史发布任务、作品快照、指标与审计记录；后续常规同步不会静默恢复该账号。
          </Notice>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void c.run(async () => {
                await post(`/ops/accounts/${softDeleteTarget.id}/soft-delete`, {
                  confirm: true,
                  cancel_pending: f.get("cancel_pending") === "on",
                });
                setSoftDeleteTarget(null);
                load();
              }, `已逻辑删除业务账号「${softDeleteTarget.nickname}」（历史发布与数据已保留）`);
            }}
          >
            <label className="check-row" style={{ marginBottom: 14 }}>
              <input type="checkbox" name="cancel_pending" />
              若存在排队中的待发任务，同时取消后再逻辑删除
            </label>
            <div className="button-row" style={{ justifyContent: "flex-end" }}>
              <button type="button" onClick={() => setSoftDeleteTarget(null)}>
                取消
              </button>
              <button className="danger">确认逻辑删除</button>
            </div>
          </form>
        </Modal>
      )}

      {hardDeleteTarget && (
        <Modal
          title={`物理删除业务账号（测试期专用） · ${hardDeleteTarget.nickname}`}
          onClose={() => setHardDeleteTarget(null)}
        >
          <div className="ops-danger-box">
            <strong>高危操作警告：</strong>
            物理删除仅用于测试期间清理测试数据，将永久删除该业务账号及其关联的发布任务、作品快照、统计指标与验证记录，且不可恢复！
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void c.run(async () => {
                await post(`/ops/accounts/${hardDeleteTarget.id}/hard-delete`, {
                  confirm: true,
                  confirm_nickname: String(f.get("confirm_nickname") || ""),
                });
                setHardDeleteTarget(null);
                load();
              }, `已物理删除业务账号「${hardDeleteTarget.nickname}」及关联测试记录`);
            }}
          >
            <Field label={`请输入账号昵称「${hardDeleteTarget.nickname}」以确认物理删除`}>
              <input name="confirm_nickname" required placeholder={hardDeleteTarget.nickname} />
            </Field>
            <div className="button-row" style={{ justifyContent: "flex-end" }}>
              <button type="button" onClick={() => setHardDeleteTarget(null)}>
                取消
              </button>
              <button className="danger">确认永久物理删除</button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
