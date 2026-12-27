import { Fragment, useState, type FormEvent } from "react";
import { post, type Row } from "../api";
import ImageLightbox, { type LightboxImage } from "../components/ImageLightbox";
import { Field, getError, safeHttpUrl } from "../components/ui";

type CommonsImage = {
  page_id: number;
  title: string;
  creator: string;
  license: string;
  license_url: string;
  source_url: string;
  preview_url: string;
};
type PlacedImage = Omit<CommonsImage, "preview_url"> & { id: string; after_paragraph: number };

function paragraphs(body: string) {
  return body.split(/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/).map(part => part.trim()).filter(Boolean);
}

function ImageCredit({ image }: { image: CommonsImage | PlacedImage }) {
  return <div className="review-image-credit">
    {image.creator && <span>{image.creator}</span>}
    {safeHttpUrl(image.source_url) && <a href={safeHttpUrl(image.source_url)} target="_blank" rel="noreferrer">图片来源</a>}
    {safeHttpUrl(image.license_url) && <a href={safeHttpUrl(image.license_url)} target="_blank" rel="noreferrer">{image.license}</a>}
  </div>;
}

export function IllustratedBody({ draft, onRemove, busy }: {
  draft: Row;
  onRemove?: (image: PlacedImage) => Promise<unknown>;
  busy?: boolean;
}) {
  const [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);
  const images: PlacedImage[] = draft.review_images || [];
  if (!images.length) return <article className="script-body pending-script">{draft.body}</article>;

  function renderImages(position: number) {
    return images.filter(image => image.after_paragraph === position).map(image => {
      const imgUrl = `/api/drafts/${draft.id}/images/${image.id}`;
      return (
        <figure key={image.id} className="review-placed-image">
          <img
            src={imgUrl}
            alt={image.title}
            loading="lazy"
            title="点击放大查看图片"
            style={{ cursor: "zoom-in" }}
            onClick={() => setZoomImg({ src: imgUrl, alt: image.title, subtitle: image.creator || "" })}
          />
          <figcaption>
            <ImageCredit image={image} />
            {onRemove && <button type="button" disabled={busy} aria-label={`移除 ${image.title}`}
              onClick={() => onRemove(image)}>移除图片</button>}
          </figcaption>
        </figure>
      );
    });
  }

  return <>
    <article className="script-body pending-script review-illustrated-body">
      {renderImages(0)}
      {paragraphs(draft.body).map((text, index) => <Fragment key={index}>
        <p>{text}</p>
        {renderImages(index + 1)}
      </Fragment>)}
    </article>
    <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
  </>;
}

export function ReviewImagePicker({ draft, busy, onInsert }: {
  draft: Row;
  busy: boolean;
  onInsert: (pageId: number, afterParagraph: number) => Promise<Row | undefined>;
}) {
  const matches = String(draft.extras ?? "").matchAll(/搜图词[：:]\s*([^\n\r；;。]+)/g);
  const suggestions = [...new Set(Array.from(matches, match => match[1].trim().slice(0, 120)).filter(Boolean))];
  const [query, setQuery] = useState(suggestions[0] || String(draft.title ?? "").slice(0, 120));
  const [images, setImages] = useState<CommonsImage[]>();
  const [selected, setSelected] = useState<CommonsImage>();
  const [position, setPosition] = useState(0);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [inserted, setInserted] = useState("");
  const [zoomImg, setZoomImg] = useState<LightboxImage | null>(null);
  const parts = paragraphs(draft.body);
  const placed: PlacedImage[] = draft.review_images || [];
  const selectedPlaced = placed.some(image => image.page_id === selected?.page_id);
  const limitReached = placed.length >= 9;

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (searching || busy || !query.trim()) return;
    setSearching(true);
    setSearchError("");
    setImages(undefined);
    setSelected(undefined);
    setInserted("");
    try {
      const result = await post(`/drafts/${draft.id}/image-search`, { query: query.trim() });
      setImages(result.images);
    } catch (error) {
      setSearchError(getError(error));
    } finally {
      setSearching(false);
    }
  }

  return <section className="review-image-picker" aria-label="搜索稿件配图">
    <div className="review-image-heading"><h3>搜索配图</h3><small>Wikimedia Commons</small></div>
    {draft.extras && <details className="draft-output-details"><summary>写手配图建议</summary><p>{draft.extras}</p></details>}
    {suggestions.length > 1 && <div className="button-row" aria-label="建议搜图词">
      {suggestions.map(term => <button key={term} type="button" disabled={searching || busy} onClick={() => setQuery(term)}>{term}</button>)}
    </div>}
    <form onSubmit={search} className="review-image-search">
      <Field label="配图搜索关键词"><input value={query} maxLength={120}
        onChange={event => setQuery(event.target.value)} placeholder="例如：insurance policy" /></Field>
      <button type="submit" disabled={searching || busy || !query.trim()}>{searching ? "搜索中…" : "搜索配图"}</button>
    </form>
    {searchError && <p className="error-text" role="alert">{searchError}</p>}
    {images?.length === 0 && <p className="muted" role="status">没有找到可用图片，试试更具体的词或英文关键词。</p>}
    {!!images?.length && <div className="review-image-results">
      {images.map(image => <button type="button" className="review-image-option" key={image.page_id}
        disabled={busy} aria-label={`预览 ${image.title}`} aria-pressed={selected?.page_id === image.page_id}
        onClick={() => { setSelected(image); setInserted(""); }}>
        <img src={image.preview_url} alt="" loading="lazy" referrerPolicy="no-referrer" />
        <span>{image.title}</span>
      </button>)}
    </div>}
    {selected && <div className="review-image-selection">
      <figure>
        <img
          src={selected.preview_url}
          alt={selected.title}
          referrerPolicy="no-referrer"
          title="点击放大查看图片"
          style={{ cursor: "zoom-in" }}
          onClick={() => setZoomImg({ src: selected.preview_url, alt: selected.title, subtitle: selected.creator })}
        />
        <figcaption><strong>{selected.title}</strong><ImageCredit image={selected} /></figcaption>
      </figure>
      <div className="review-image-placement">
        <Field label="插入位置"><select value={Math.min(position, parts.length)} disabled={busy}
          onChange={event => setPosition(Number(event.target.value))}>
          <option value={0}>首图（正文前）</option>
          {parts.map((text, index) => <option value={index + 1} key={index}>第 {index + 1} 段后 · {text.slice(0, 26)}</option>)}
        </select></Field>
        <button type="button" className="primary" disabled={busy || selectedPlaced || limitReached}
          onClick={async () => {
            const result = await onInsert(selected.page_id, Math.min(position, parts.length));
            if (result) {
              setInserted(`已插入「${selected.title}」，可在正文中查看。`);
              setSelected(undefined);
            }
          }}>{busy ? "保存中…" : selectedPlaced ? "已插入" : "插入稿件"}</button>
      </div>
      {limitReached && <p className="muted">已插入 9 张图片。移除一张后可继续添加。</p>}
    </div>}
    {inserted && <p role="status">{inserted}</p>}
    <ImageLightbox image={zoomImg} onClose={() => setZoomImg(null)} />
  </section>;
}
