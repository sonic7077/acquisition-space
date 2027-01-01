import { PaginatedList } from "../components/Pagination";
import { useState, type FormEvent } from 'react';
import { Upload, FileAudio } from 'lucide-react';
import { api, post, saveText, type Row } from '../api';
import { type Ctx, useRows, verifiedKnowledge } from '../context';
import { Card, Field, Modal, Notice, getError } from '../components/ui';

const SOURCE_LABELS: Record<string, string> = {
  owner_manual: '默认首条 · 老板说明书',
  business: '知识库内容',
  oral_file: '老板口播解析',
  learned: '改稿学习',
  manual: '人工偏好',
};

function isCustomerArchiveDoc(doc: Row): boolean {
  const cid = String(doc?.category_id || '').trim();
  const cpath = String(doc?.category_path || '').trim();
  return (
    cid === 'customers' ||
    cid.startsWith('customers-') ||
    cid.startsWith('customer-') ||
    cpath === '客户档案' ||
    cpath.startsWith('客户档案/') ||
    cpath === '7-客户档案' ||
    cpath.startsWith('7-客户档案/') ||
    Boolean(doc?.crm_customer_id)
  );
}

export default function DefaultWriters(c: Ctx) {
  const [selected, setSelected] = useState('');
  const [proposal, setProposal] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [oralFile, setOralFile] = useState<File | null>(null);
  const [oralSpeaker, setOralSpeaker] = useState('');
  const [oralParsing, setOralParsing] = useState(false);
  const [oralError, setOralError] = useState('');
  const [oralHighlights, setOralHighlights] = useState<string[]>([]);

  const defaults = useRows('/default-writers', c.version);
  const docs = verifiedKnowledge(useRows('/knowledge', c.version)).filter(d => !isCustomerArchiveDoc(d));
  const current = defaults.find(w => w.id === selected);
  const manage = c.me.role !== 'member';

  async function action(fn: () => Promise<any>, message: string) {
    setBusy(true);
    try {
      return await c.run(fn, message);
    } finally {
      setBusy(false);
    }
  }

  function openProposalModal() {
    setOralFile(null);
    setOralSpeaker('');
    setOralError('');
    setOralHighlights([]);
    setProposal({
      title: '',
      before: '',
      after: '',
      source: 'business',
      knowledge_ids: [],
      oral_filename: '',
      oral_excerpt: '',
    });
  }

  async function parseOralBroadcast() {
    if (!current || !oralFile || oralParsing) return;
    setOralError('');
    setOralParsing(true);
    try {
      const form = new FormData();
      form.append('file', oralFile);
      if (oralSpeaker.trim()) form.append('speaker', oralSpeaker.trim());
      const res = await api<Row>(`/default-writers/${current.skill}/parse-oral-file`, {
        method: 'POST',
        body: form,
      });
      setOralHighlights(Array.isArray(res.highlights) ? res.highlights : []);
      setProposal((prev) =>
        prev
          ? {
              ...prev,
              title: prev.title?.trim() ? prev.title : String(res.suggested_title || ''),
              before: prev.before?.trim() ? prev.before : String(res.suggested_before || ''),
              after: String(res.suggested_after || prev.after || ''),
              oral_filename: String(res.filename || oralFile.name),
              oral_excerpt: String(res.excerpt || ''),
            }
          : prev,
      );
      c.notify(`已解析老板口播文件「${res.filename || oralFile.name}」，可核对后保存为改稿规则`);
    } catch (err) {
      setOralError(getError(err));
    } finally {
      setOralParsing(false);
    }
  }

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!current || !proposal) return;
    const payload = {
      title: proposal.title,
      before: proposal.before || '',
      after: proposal.after,
      source: proposal.source,
      knowledge_ids: proposal.source === 'business' ? proposal.knowledge_ids || [] : [],
      oral_filename: proposal.source === 'oral_file' ? proposal.oral_filename || '' : '',
      oral_excerpt: proposal.source === 'oral_file' ? proposal.oral_excerpt || '' : '',
      version: current.enhancement_version,
    };
    const r = await action(
      () => post(`/default-writers/${current.skill}/candidates`, payload),
      '已保存候选建议，等待管理员或团队长采纳',
    );
    if (r) setProposal(null);
  }

  // Sort verified knowledge so 老板说明书 appears first for convenience
  const sortedDocs = [...docs].sort((a, b) => {
    const ao = a.category_id === 'owner-manual' ? 0 : 1;
    const bo = b.category_id === 'owner-manual' ? 0 : 1;
    return ao - bo;
  });

  return (
    <Card
      title="默认8个写手SKILL"
      subtitle="5 个内容写手生成待审稿，3 个辅助写手生成分析结果；去 AI 味规则已内置融入全部 8 个写手。"
    >
      <div className="default-writer-grid">
        {defaults.map(w => (
          <article className="default-writer-card" key={w.id}>
            <div className="default-writer-title">
              <h3>{w.name}</h3>
              <span className="badge">{w.kind === 'content' ? '内容写作' : '辅助分析'}</span>
            </div>
            <small>{w.knowledge ? `有效知识 ${w.knowledge.count} 条` : '正在读取知识'}</small>
            <p className="muted">
              {w.rules.length} 条生效规则
              {w.inactive_rule_count ? ` · ${w.inactive_rule_count} 条因知识失效停用` : ''}
            </p>
            <div className="button-row">
              <button onClick={() => setSelected(w.id)}>规则与知识增强</button>
            </div>
          </article>
        ))}
      </div>

      {current && (
        <Modal title={current.name + ' · 规则与知识增强'} onClose={() => setSelected('')}>
          <Notice>
            {current.knowledge
              ? `当前有效知识 ${current.knowledge.count} 条。老板说明书保存后自动同步为首条生效规则，去 AI 味表达约束已内置在基础 SKILL 中。`
              : '正在读取知识。'}
          </Notice>

          <div className="section-head">
            <h3>生效规则 · {current.rules.length}</h3>
            <button disabled={busy} onClick={openProposalModal}>
              提交完善建议
            </button>
          </div>

          <PaginatedList<Row> items={current.rules} label="生效规则" compact>
            {items =>
              items.map((r: Row) => (
                <details
                  className={`default-rule default-rule-accordion ${r.is_owner_manual ? 'is-owner-manual' : ''}`}
                  key={r.id}
                >
                  <summary className="default-rule-summary">
                    <span className="default-rule-title-text">{r.title}</span>
                    <span className={`badge ${r.is_owner_manual ? 'good' : ''}`}>
                      {SOURCE_LABELS[r.source] || '自定义规则'}
                    </span>
                  </summary>
                  <div className="default-rule-body">
                    {r.is_owner_manual ? (
                      <>
                        <p className="muted" style={{ margin: '0 0 6px' }}>
                          {r.after}
                        </p>
                        {(r.sources || []).map((s: Row) => (
                          <p key={s.id} className="muted" style={{ margin: '0 0 6px' }}>
                            来源目录：{s.category_path || '1-老板说明书/老板说明书'} · 文档：{s.title}
                          </p>
                        ))}
                        {r.detail_text && (
                          <pre className="rule-ref-preview">{r.detail_text}</pre>
                        )}
                      </>
                    ) : (
                      <>
                        <p style={{ margin: '0 0 6px' }}>
                          <del>{r.before || '（原规则无）'}</del> → <ins>{r.after}</ins>
                        </p>
                        {(r.sources || []).map((s: Row) => (
                          <div key={s.id} className="rule-ref-block">
                            <p className="muted" style={{ margin: '0 0 4px' }}>
                              参考知识：{s.title}
                              {s.category_path ? `（${s.category_path}）` : ''}
                            </p>
                            {s.excerpt && <pre className="rule-ref-preview">{s.excerpt}</pre>}
                          </div>
                        ))}
                        {r.source === 'oral_file' && (
                          <div className="rule-ref-block">
                            {r.oral_filename && (
                              <p className="muted" style={{ margin: '0 0 4px' }}>
                                老板日常口播文件：{r.oral_filename}
                              </p>
                            )}
                            {r.oral_excerpt && (
                              <pre className="rule-ref-preview">{r.oral_excerpt}</pre>
                            )}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </details>
              ))
            }
          </PaginatedList>

          {current.inactive_rule_count > 0 && (
            <Notice>
              {current.inactive_rule_count} 条规则的知识依据已失效，当前不参与写作；恢复有效证据或重新提交建议。
            </Notice>
          )}

          <h3>候选建议</h3>
          <PaginatedList<Row>
            items={current.candidates.filter((r: Row) => r.status === 'candidate')}
            label="候选建议"
            compact
          >
            {items =>
              items.map((r: Row) => (
                <div className="default-rule" key={r.id}>
                  <strong>{r.title}</strong>
                  <p>
                    <del>{r.before || '（无）'}</del> → <ins>{r.after}</ins>
                  </p>
                  <small>
                    来源：{SOURCE_LABELS[r.source] || '自定义规则'}
                    {r.oral_filename ? ` · 文件：${r.oral_filename}` : ''}
                  </small>
                  {manage && (
                    <button
                      disabled={busy}
                      onClick={() =>
                        action(
                          () =>
                            post(`/default-writers/${current.skill}/candidates/${r.id}/adopt`, {
                              version: current.enhancement_version,
                            }),
                          '建议已采纳，生成新的写手增强版本',
                        )
                      }
                    >
                      采纳建议
                    </button>
                  )}
                </div>
              ))
            }
          </PaginatedList>

          <details>
            <summary>历史与回退 · {current.history.length} 个版本</summary>
            <PaginatedList<Row> items={current.history.slice().reverse()} label="写手增强历史" compact>
              {items =>
                items.map((h: Row) => (
                  <div className="default-rule" key={h.version}>
                    <p>
                      {h.rules.length} 条规则 · {new Date(h.changed_at).toLocaleString()}
                    </p>
                    {h.rules.map((r: Row) => (
                      <p key={r.id}>
                        {r.title}：{r.after}
                      </p>
                    ))}
                    {manage && (
                      <button
                        disabled={busy}
                        onClick={() =>
                          action(
                            () =>
                              post(`/default-writers/${current.skill}/rollback`, {
                                version: current.enhancement_version,
                                target_version: h.version,
                              }),
                            '已回退规则并生成新版本，仍使用当前有效知识',
                          )
                        }
                      >
                        恢复此记录
                      </button>
                    )}
                  </div>
                ))
              }
            </PaginatedList>
          </details>

          <details>
            <summary>查看基础SKILL全文（含内置去 AI 味规则）</summary>
            <textarea
              className="context-text"
              aria-label="默认写手SKILL全文"
              readOnly
              value={current.text}
            />
            <button onClick={() => saveText(current.name + '-SKILL.md', current.text)}>
              下载基础SKILL
            </button>
          </details>
        </Modal>
      )}

      {proposal && current && (
        <Modal title="提交完善建议" onClose={() => setProposal(null)}>
          <form onSubmit={save}>
            <Field label="规则来源">
              <select
                aria-label="规则来源"
                value={proposal.source}
                onChange={e => {
                  setOralError('');
                  setProposal({ ...proposal, source: e.target.value });
                }}
              >
                <option value="business">知识库内容</option>
                <option value="oral_file">上传老板日常口播文件解析</option>
              </select>
            </Field>

            {proposal.source === 'business' && (
              <fieldset>
                <legend>选择知识库内容（至少 1 条）</legend>
                {sortedDocs.map(d => (
                  <label className="check-row" key={d.id}>
                    <input
                      type="checkbox"
                      checked={proposal.knowledge_ids.includes(d.id)}
                      onChange={e =>
                        setProposal({
                          ...proposal,
                          knowledge_ids: e.target.checked
                            ? [...proposal.knowledge_ids, d.id]
                            : proposal.knowledge_ids.filter((id: string) => id !== d.id),
                        })
                      }
                    />
                    <span>
                      {d.title}
                      {d.category_path ? <small className="muted"> · {d.category_path}</small> : null}
                    </span>
                  </label>
                ))}
                {!sortedDocs.length && <p className="muted">请先在「知识库」上传并核验资料，或先在上方生成《老板说明书》。</p>}
              </fieldset>
            )}

            {proposal.source === 'oral_file' && (
              <div className="oral-upload-panel">
                <Field label="上传老板日常口播文件（支持音视频 MP3/WAV/M4A/MP4 或逐字稿 TXT/MD/DOCX/PDF）">
                  <input
                    aria-label="老板日常口播文件"
                    type="file"
                    accept=".txt,.md,.docx,.pdf,.csv,.json,.mp3,.wav,.m4a,.aac,.ogg,.flac,.mp4,.mov,.webm"
                    disabled={oralParsing}
                    onChange={e => {
                      setOralError('');
                      setOralFile(e.target.files?.[0] || null);
                    }}
                  />
                </Field>
                <Field label="发言人标识（多人录音可选）">
                  <input
                    aria-label="发言人标识"
                    maxLength={80}
                    placeholder="单人口播可留空，多人录音可填如：某某 / 说话人1"
                    disabled={oralParsing}
                    value={oralSpeaker}
                    onChange={e => setOralSpeaker(e.target.value)}
                  />
                </Field>
                <div className="button-row" style={{ marginBottom: 8 }}>
                  <button
                    type="button"
                    disabled={!oralFile || oralParsing}
                    onClick={parseOralBroadcast}
                  >
                    {oralParsing ? <FileAudio size={15} /> : <Upload size={15} />}
                    {oralParsing ? '正在解析口播文件…' : '上传并解析口播'}
                  </button>
                  {proposal.oral_filename && (
                    <span className="muted">已解析：{proposal.oral_filename}</span>
                  )}
                </div>
                {oralError && <p role="alert" className="error-text">{oralError}</p>}
                {oralHighlights.length > 0 && (
                  <div className="oral-parse-preview">
                    <strong>解析出的口播表达特征：</strong>
                    <ul>
                      {oralHighlights.map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {[
              ['title', '规则说明'],
              ['before', '改前规则（可选）'],
              ['after', '改后规则'],
            ].map(([key, label]) => (
              <Field key={key} label={label}>
                <textarea
                  aria-label={label}
                  required={key !== 'before'}
                  maxLength={key === 'title' ? 200 : 3000}
                  rows={key === 'after' ? 4 : 2}
                  value={proposal[key]}
                  onChange={e => setProposal({ ...proposal, [key]: e.target.value })}
                />
              </Field>
            ))}

            <div className="modal-actions">
              <button
                className="primary"
                disabled={
                  busy ||
                  oralParsing ||
                  (proposal.source === 'business' && !(proposal.knowledge_ids || []).length) ||
                  (proposal.source === 'oral_file' && !proposal.oral_excerpt)
                }
              >
                保存候选建议
              </button>
            </div>
          </form>
        </Modal>
      )}
    </Card>
  );
}
