import { useEffect, useState } from "react";
import { api } from "../api";
import { Field, getError } from "../components/ui";

type Person = { id: string; name: string; ready: boolean; status?: number; reason?: string };
type Binding = Pick<Person, "id" | "name">;
const endpoint = "/settings/framevideo/person";

export default function ChanjingPersonSettings({ revision }: { revision: number }) {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [people, setPeople] = useState<Person[]>();
  const [pageNumber, setPageNumber] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [selected, setSelected] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setBinding(null);
    setPeople(undefined);
    setSelected("");
    setConfirmed(false);
    setError("");
    api<{ person: Binding | null }>(endpoint, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setBinding(result.person); })
      .catch(failure => { if (!controller.signal.aborted) setError(getError(failure)); });
    return () => controller.abort();
  }, [revision]);

  async function loadPeople(page: number) {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ people: Person[]; has_more: boolean }>(`${endpoint}/catalog?page=${page}`);
      setPeople(result.people);
      setSelected("");
      setConfirmed(false);
      setPageNumber(page);
      setHasMore(result.has_more);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function saveBinding(method: "PUT" | "DELETE") {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ person: Binding | null }>(endpoint, {
        method, ...(method === "PUT" ? { body: JSON.stringify({ person_id: selected, confirmed }) } : {}),
      });
      setBinding(result.person);
      setConfirmed(false);
    } catch (failure) {
      setError(getError(failure));
    } finally {
      setBusy(false);
    }
  }

  return <section className="schema-preview">
    <h3>本人数字人</h3>
    <p>在与开放平台应用关联的数字人平台账号中，上传本人形象素材并完成官方授权认证。认证和制作完成后，回到此处查询并绑定。</p>
    <div className="button-row">
      <a href="https://www.chanjing.cc/" target="_blank" rel="noreferrer">前往数字人平台办理</a>
      <a href="https://doc.chanjing.cc/help-center/digital-human-video/select-and-customize-avatar.html" target="_blank" rel="noreferrer">查阅授权认证说明</a>
    </div>
    <p role="status">{binding ? `已绑定本人形象：${binding.name}` : "尚未绑定本人形象"}</p>
    <div className="button-row">
      <button type="button" disabled={busy} onClick={() => void loadPeople(1)}>查询认证状态</button>
      {binding && <button type="button" className="danger" disabled={busy} onClick={() => void saveBinding("DELETE")}>解除绑定</button>}
    </div>
    {people && <>
      {people.length ? <Field label="定制数字人形象">
        <select value={selected} disabled={busy} onChange={event => {
          setSelected(event.target.value);
          setConfirmed(false);
        }}>
          <option value="">请选择审核通过的本人形象</option>
          {people.map(person => <option key={person.id} value={person.id} disabled={!person.ready}>
            {person.name} · {person.ready ? "可用" : person.reason || (person.status === 1 ? "制作中" : "暂不可用")}
          </option>)}
        </select>
      </Field> : <p>当前数字人账号未返回定制形象。</p>}
      {(pageNumber > 1 || hasMore) && <div className="button-row">
        <button type="button" disabled={busy || pageNumber === 1} onClick={() => void loadPeople(pageNumber - 1)}>上一页</button>
        <button type="button" disabled={busy || !hasMore} onClick={() => void loadPeople(pageNumber + 1)}>下一页</button>
      </div>}
      {selected && <div className="settings-form">
        <label className="check-row"><input type="checkbox" checked={confirmed} disabled={busy}
          onChange={event => setConfirmed(event.target.checked)} />我确认这是本人已完成授权的数字人形象</label>
        <div className="form-actions start"><button className="primary" type="button" disabled={busy || !confirmed}
          onClick={() => void saveBinding("PUT")}>绑定本人形象</button></div>
      </div>}
    </>}
    {error && <p role="alert" className="error-text">{error}</p>}
  </section>;
}
