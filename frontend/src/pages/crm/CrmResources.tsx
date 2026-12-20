import { useEffect, useState } from "react";
import { BookOpen, Copy, Pin, Plus, Trash2, Search } from "lucide-react";
import { api, del, post, type Row } from "../../api";
import { Badge, Card, Empty, Field, Modal, getError } from "../../components/ui";
import CartoonLoading from "../../components/CartoonLoading";
import type { Ctx } from "../../context";

export default function CrmResources(c: Ctx) {
  const [pinned, setPinned] = useState<Row[]>([]);
  const [availableKb, setAvailableKb] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [groupFilter, setGroupFilter] = useState("all");
  const [pinModal, setPinModal] = useState(false);
  const [selectedKbId, setSelectedKbId] = useState("");
  const [groupName, setGroupName] = useState("常用发客资料");
  const [quickNote, setQuickNote] = useState("");
  const [previewDoc, setPreviewDoc] = useState<Row | null>(null);

  function load() {
    setLoading(true);
    api<Row>("/crm/resources")
      .then((res) => {
        setPinned(res.pinned || []);
        setAvailableKb(res.available_kb || []);
      })
      .catch((e) => c.notify(getError(e)))
      .finally(() => setLoading(false));
  }

  useEffect(() => {
    load();
  }, [c.version]);

  const groups = Array.from(new Set(pinned.map((p) => p.group_name || "常用发客资料")));
  const filtered = pinned.filter((item) => {
    if (groupFilter !== "all" && item.group_name !== groupFilter) return false;
    if (!q.trim()) return true;
    const hay = `${item.title} ${item.group_name} ${item.quick_note} ${item.category_path} ${item.text}`.toLowerCase();
    return hay.includes(q.trim().toLowerCase());
  });

  async function submitPin() {
    if (!selectedKbId) return;
    await c.run(
      () => post("/crm/resources/pin", { kb_doc_id: selectedKbId, group_name: groupName.trim() || "常用发客资料", quick_note: quickNote.trim() }),
      "已收藏至客户常用资料库",
    );
    setPinModal(false);
    setSelectedKbId("");
    setQuickNote("");
    load();
  }

  async function removePin(id: string) {
    await c.run(() => del(`/crm/resources/pin/${encodeURIComponent(id)}`), "已取消收藏");
    load();
  }

  return (
    <>
      <Card
        title="客户常用资料库"
        subtitle="直接复用共享知识库（2-产品库 / 3-客户需求库 / 5-方法论库），一键复制发给客户，无需重复上传维护"
        action={
          <div style={{ display: "flex", gap: 8 }}>
            {c.can("knowledge") && (
              <button onClick={() => c.go("knowledge")}>
                <BookOpen size={14} /> 前往共享知识库
              </button>
            )}
            <button className="primary" onClick={() => setPinModal(true)}>
              <Plus size={14} /> 从知识库收藏常用资料
            </button>
          </div>
        }
      >
        <div className="crm-toolbar">
          <div className="crm-search-box">
            <Search size={15} />
            <input
              placeholder="搜索资料标题、分组或正文关键词…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button className={groupFilter === "all" ? "primary" : ""} onClick={() => setGroupFilter("all")}>
              全部分组（{pinned.length}）
            </button>
            {groups.map((g) => (
              <button key={g} className={groupFilter === g ? "primary" : ""} onClick={() => setGroupFilter(g)}>
                {g}
              </button>
            ))}
          </div>
        </div>

        {loading ? (
          <CartoonLoading compact text="正在加载常用资料…" />
        ) : !filtered.length ? (
          <Empty
            title="暂未收藏客户常用发客资料"
            body="点击右上角「从知识库收藏常用资料」，将高频给客户发送的产品讲解、核保问答、投保指引固定在这里，随时一键复制发送。"
          />
        ) : (
          <div className="crm-resource-grid">
            {filtered.map((item) => (
              <div className="crm-resource-card" key={item.id}>
                <div className="crm-resource-head">
                  <span className="crm-chip teal">
                    <Pin size={11} /> {item.group_name}
                  </span>
                  <Badge value={item.status} />
                </div>
                <h3>{item.title}</h3>
                <p className="crm-row-sub">
                  知识库位置：<code>{item.category_path || "共享知识库"}</code>
                </p>
                {item.quick_note && <p className="crm-resource-note">发客提示：{item.quick_note}</p>}
                <p className="crm-resource-preview">{String(item.text || "").slice(0, 180)}…</p>
                <div className="crm-resource-actions">
                  <button
                    className="primary"
                    onClick={() => {
                      void navigator.clipboard?.writeText(item.text || "");
                      c.notify(`已复制「${item.title}」正文，可直接粘贴发送给客户`);
                    }}
                  >
                    <Copy size={13} /> 一键复制发客
                  </button>
                  <button onClick={() => setPreviewDoc(item)}>查看全文</button>
                  <button onClick={() => void removePin(item.id)} title="移除收藏">
                    <Trash2 size={13} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      {pinModal && (
        <Modal title="从共享知识库收藏常用资料" onClose={() => setPinModal(false)}>
          <div style={{ display: "grid", gap: 12 }}>
            <Field label="选择共享知识库资料">
              <select value={selectedKbId} onChange={(e) => setSelectedKbId(e.target.value)}>
                <option value="">请选择知识库中的产品 / 问答 / 案例资料…</option>
                {availableKb.map((d) => (
                  <option key={d.id} value={d.id}>
                    [{d.category_path || "未分类"}] {d.title}（{d.characters}字）
                  </option>
                ))}
              </select>
            </Field>
            <Field label="自定义常用分组">
              <input
                value={groupName}
                onChange={(e) => setGroupName(e.target.value)}
                placeholder="如：医疗险讲解、理赔指引、核保常见问答"
              />
            </Field>
            <Field label="发客场景备注（可选）">
              <input
                value={quickNote}
                onChange={(e) => setQuickNote(e.target.value)}
                placeholder="如：客户首次加微信咨询百万医疗时发送"
              />
            </Field>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button onClick={() => setPinModal(false)}>取消</button>
              <button className="primary" disabled={!selectedKbId} onClick={() => void submitPin()}>
                确认收藏
              </button>
            </div>
          </div>
        </Modal>
      )}

      {previewDoc && (
        <Modal title={previewDoc.title} onClose={() => setPreviewDoc(null)}>
          <div style={{ display: "grid", gap: 12 }}>
            <div className="crm-row-sub">
              目录：<code>{previewDoc.category_path}</code>
            </div>
            <pre className="crm-code-pre">{previewDoc.text}</pre>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button
                className="primary"
                onClick={() => {
                  void navigator.clipboard?.writeText(previewDoc.text || "");
                  c.notify("已复制全文");
                }}
              >
                <Copy size={14} /> 复制全文
              </button>
              <button onClick={() => setPreviewDoc(null)}>关闭</button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
